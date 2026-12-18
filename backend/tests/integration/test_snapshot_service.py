from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Base, Repository, Snapshot
from app.services.snapshot_data import SourceData
from app.services.snapshots import SnapshotService
from tests.fixtures.snapshots import CREATED, RESPONSE, event, pytest_excerpt, sample


@pytest.fixture
def service(database):
    return SnapshotService(database)


@pytest.mark.parametrize("numbers", [(7,), (18, 5, 37, 2)])
def test_round_trip(service, numbers):
    data = sample(*numbers)
    snapshot_id = service.save(data)
    summary = service.list_ready()[0]
    assert summary.snapshot.id == snapshot_id
    assert summary.snapshot.repository_full_name == "example/project"
    assert summary.repository_github_id == 42
    assert summary.pr_count == len(numbers)
    assert summary.listing.collected_count == len(numbers)
    loaded = service.get(snapshot_id)
    context = loaded.snapshot
    assert context.status == "ready" and context.finalized_at >= context.created_at
    assert context.target_branch == "main"
    assert context.period_from == data.period_from
    assert context.period_to == data.period_to
    assert context.cutoff_at == data.cutoff_at
    assert context.selection_kind == "period"
    assert context.selection_rule == {"base": "main"}
    assert len(loaded.sources) == 6
    assert loaded.sources["codecov"].status == "unknown"
    assert loaded.sources["queue_history"].reason_code == "limited_history"
    assert loaded.sources["queue_history"].checkpoint == {"page": 2}
    assert list(loaded.prs) == sorted(numbers)
    assert len(loaded.actors) == 2
    reread = service.get(snapshot_id)
    for number, pr in loaded.prs.items():
        assert pr.card.raw_payload == {"number": number}
        assert pr.card.observed_state == "merged" and pr.card.cutoff_state == "open"
        assert pr.card.pr_created_at == CREATED
        assert loaded.actors[pr.card.author_id].external_key == "author"
        assert pr.sources["issue_comments"].collected_count == 4
        assert [e.source_key for e in pr.events] == ["early", "b", "a", "unknown"]
        assert pr.events[1].id < pr.events[2].id
        assert pr.events[1].occurred_at == RESPONSE
        assert loaded.actors[pr.events[1].actor_id].external_key == "reviewer"
        assert pr.events[1].raw_payload == {"key": "b"}
        assert pr.events[-1].occurred_at is None and pr.events[-1].actor_id is None
        assert [e.id for e in reread.prs[number].events] == [e.id for e in pr.events]


def test_empty_unavailable_and_failed_sources(service):
    data = sample(10, 11, 12)
    cases = [("complete", None), ("unavailable", "access_denied"), ("error", "timeout")]
    for pr, (status, reason) in zip(data.prs, cases, strict=True):
        pr.events = ()
        pr.sources = {"reviews": SourceData(status=status, reason_code=reason)}
    result = service.get(service.save(data))
    for pr, (status, reason) in zip(result.prs.values(), cases, strict=True):
        assert pr.events == []
        source = pr.sources["reviews"]
        assert (source.status, source.reason_code, source.collected_count) == (
            status,
            reason,
            0,
        )


def test_same_pr_retains_its_original_history_on_rename(service):
    data = sample(7)
    first_id = service.save(data)
    data.repository.name = "renamed"
    data.actors[0].login = "new-login"
    data.prs[0].title = "Renamed"
    data.prs[0].events += (event("extra", RESPONSE, "author"),)
    data.prs[0].sources["issue_comments"].collected_count = 5
    second = service.get(service.save(data))
    first = service.get(first_id)
    assert first.snapshot.repository_id == second.snapshot.repository_id
    assert first.snapshot.repository_full_name == "example/project"
    assert second.snapshot.repository_full_name == "example/renamed"
    assert first.prs[7].card.title == "Change 7"
    assert first.actors[first.prs[7].card.author_id].login == "author"
    assert set(first.actors).isdisjoint(second.actors)
    assert [e.source_key for e in first.prs[7].events] == ["early", "b", "a", "unknown"]
    assert len(second.prs[7].events) == 5


def counts(database):
    with Session(database) as session:
        return {
            t.name: session.scalar(select(func.count()).select_from(t))
            for t in Base.metadata.sorted_tables
        }


def test_missing_link_rolls_back_after_event_inserts(database, service):
    before = counts(database)
    visible = [s.snapshot.id for s in service.list_ready()]
    data = sample(7, 8)
    data.repository.github_id = 90002
    data.prs[1].events[0].related_event = ("issue_comments", "missing")
    with pytest.raises(ValueError, match="Missing related event"):
        service.save(data)
    assert counts(database) == before
    assert [s.snapshot.id for s in service.list_ready()] == visible


def test_database_failure_also_reverts_registry_update(database, service):
    data = sample(8)
    service.save(data)
    before = counts(database)
    data.repository.name = "must-rollback"
    data.prs[0].events += (event("b", RESPONSE, "reviewer"),)
    with pytest.raises(IntegrityError) as err:
        service.save(data)
    assert err.value.orig.sqlstate == "23505"
    assert counts(database) == before
    with Session(database) as session:
        assert (
            session.scalar(select(Repository.name).where(Repository.github_id == 42))
            == "project"
        )


@pytest.mark.parametrize(
    "status,reason", [("complete", None), ("error", "listing_failed")]
)
def test_empty_period_preserves_listing_status(service, status, reason):
    data = sample()
    data.sources["pr_listing"] = SourceData(status=status, reason_code=reason)
    saved = service.get(service.save(data))
    assert saved.prs == {} and saved.actors == {}
    summary = service.list_ready()[0]
    assert summary.pr_count == 0
    assert (summary.listing.status, summary.listing.reason_code) == (status, reason)
    assert saved.sources["pr_listing"].status == status


@pytest.mark.parametrize("status", ["building", "failed"])
def test_not_ready_is_hidden(database, service, status):
    with Session(database) as session, session.begin():
        row = Snapshot(
            origin="educational",
            educational_source="example",
            selection_kind="educational",
            selector_version="v1",
            status=status,
        )
        session.add(row)
        session.flush()
        hidden_id = row.id
    assert hidden_id not in {s.snapshot.id for s in service.list_ready()}
    assert service.get(hidden_id) is None
    assert service.get(-1) is None


def test_forward_event_link_is_local_to_pr(service):
    data = sample(1, 2)
    for pr in data.prs:
        pr.events[0].related_event = ("issue_comments", "a")
    loaded = service.get(service.save(data))
    for pr in loaded.prs.values():
        assert pr.events[-1].related_event_id == pr.events[2].id


def test_documented_pytest_excerpt(service):
    loaded = service.get(service.save(pytest_excerpt()))
    assert loaded.snapshot.requested_pr_numbers == [13263, 13265]
    first = loaded.prs[13263]
    assert first.card.pr_created_at == datetime(2025, 3, 2, 12, 38, 49, tzinfo=UTC)
    assert first.events[0].occurred_at == datetime(2025, 3, 10, 9, 11, 45, tzinfo=UTC)
    assert first.events[0].actor_id != first.card.author_id
    assert loaded.prs[13265].card.pr_created_at is None
