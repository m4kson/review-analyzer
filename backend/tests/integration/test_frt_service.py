"""Run from a saved snapshot, then read the result in a new session."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import event as sql_event
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import AnalysisRun, ObservationEventLink, ProfileVersion
from app.services.calculations import ENGINE_VERSION, CalculationService
from app.services.snapshot_data import SourceData
from app.services.snapshots import SnapshotService
from tests.fixtures.snapshots import event, sample

START = datetime(2025, 3, 10, 10, tzinfo=UTC)


def prepared(*seconds):
    data = sample(*range(1, len(seconds) + 1))
    for pr, delay in zip(data.prs, seconds, strict=True):
        pr.pr_created_at = START
        pr.events = ()
        if delay is not None:
            pr.events = (
                event("reply", START + timedelta(seconds=delay), "reviewer"),
                event("self", START + timedelta(minutes=5), "author"),
            )
        pr.sources = {
            "issue_comments": SourceData(
                status="complete", collected_count=len(pr.events)
            ),
            "reviews": SourceData(status="complete"),
            "review_comments": SourceData(status="complete"),
        }
    return data


def run(database, data):
    snapshot_id = SnapshotService(database).save(data)
    service = CalculationService(database)
    run_id = service.run_frt(snapshot_id, service.default_profile_version_id())
    return CalculationService(database).get(run_id)


def test_persisted_evidence_and_coverage(database):
    data = prepared(1200, None)
    created = event("open", START, "author")
    created.source_kind, created.event_kind, created.time_basis = (
        "timeline",
        "created",
        "lifecycle",
    )
    data.prs[0].events += (created,)
    data.prs[0].sources["timeline"] = SourceData(status="complete", collected_count=1)
    result = run(database, data)
    assert result.run.status == "succeeded"
    assert result.run.engine_version == ENGINE_VERSION
    assert result.run.profile_version_id == result.metric.profile_version_id
    assert result.metric.calculation_details["unit"] == "seconds"
    assert result.metric.raw_value == 1200
    assert (result.metric.coverage_used, result.metric.coverage_total) == (1, 2)
    assert result.metric.coverage_status == "partial"
    first, second = result.prs.values()
    assert first.observation.observed_value == 1200
    assert [
        (e.event.source_key, e.link.role, e.link.disposition, e.link.reason_code)
        for e in first.events
    ] == [
        ("open", "start", "used", None),
        ("self", "response", "excluded", "author_excluded"),
        ("reply", "first_response", "used", None),
    ]
    assert first.events[-1].event.occurred_at == START + timedelta(minutes=20)
    assert second.observation.observed_value is None
    assert second.observation.reason_code == "no_response"
    assert second.observation.details["raw_status"] == "no_observation"


def test_exact_median_and_event_ownership(database):
    result = run(database, prepared(1200, 1201))
    assert result.metric.raw_value == Decimal("1200.5")
    assert result.metric.coverage_status == "complete"
    first, second = result.prs.values()
    assert first.observation.details["start_basis"] == "snapshot_prs.pr_created_at"
    assert datetime.fromisoformat(first.observation.details["start_at"]) == START
    # A real event from the other PR cannot be attached to this observation.
    with Session(database) as session, pytest.raises(IntegrityError) as error:
        session.add(
            ObservationEventLink(
                run_id=result.run.id,
                snapshot_id=result.run.snapshot_id,
                observation_id=first.observation.id,
                pr_number=1,
                event_id=second.events[-1].event.id,
                role="response",
                disposition="context",
            )
        )
        session.flush()
    assert error.value.orig.sqlstate == "23503"


def test_unavailable_values_and_queue_history(database):
    data = prepared(1200, None, 1)
    data.prs[0].sources["reviews"] = SourceData(
        status="partial", reason_code="page_missing"
    )
    data.prs[1].pr_created_at = None
    data.prs[2].scope = "queue_history"
    data.prs[2].pr_created_at = datetime(2025, 2, 1, tzinfo=UTC)
    result = run(database, data)
    assert result.metric.raw_value is None
    assert result.metric.raw_status == "incomplete_source"
    assert result.metric.raw_reason == "incomplete_history"
    assert (result.metric.coverage_used, result.metric.coverage_total) == (0, 2)
    first, second, old = result.prs.values()
    assert first.observation.details["missing_sources"] == ["reviews"]
    assert first.observation.observed_value is None
    assert first.events[-1].link.disposition == "context"
    assert second.observation.details["raw_status"] == "invalid_data"
    assert second.observation.reason_code == "missing_created_at"
    assert old.selection.cohort_status == "outside_period"


def test_recalculation_uses_a_specific_published_version(database):
    service = CalculationService(database)
    snapshot_id = SnapshotService(database).save(prepared(1200))
    profile_id = service.default_profile_version_id()
    first = service.run_frt(snapshot_id, profile_id)
    with Session(database) as session, session.begin():
        base = session.get(ProfileVersion, profile_id)
        version = ProfileVersion(
            profile_id=base.profile_id,
            version_number=2,
            display_name="Reviews",
            methodology_version=base.methodology_version,
            origin=base.origin,
            origin_details=base.origin_details,
            status="draft",
            draft_policy="include",
            exclude_author=True,
            exclude_bots=True,
            general_comment_policy="exclude",
            unknown_actor_policy="unknown",
            ru_population=base.ru_population,
            rules=base.rules,
        )
        session.add(version)
        session.flush()
        version_id = version.id
    with pytest.raises(ValueError, match="published"):
        service.run_frt(snapshot_id, version_id)
    with Session(database) as session, session.begin():
        version = session.get(ProfileVersion, version_id)
        version.status, version.published_at = "published", datetime.now(UTC)
    second = service.run_frt(snapshot_id, version_id)
    assert service.get(second).metric.raw_value is None
    assert service.get(second).metric.raw_status == "no_observation"
    assert service.get(first).metric.raw_value == 1200
    assert service.get(-1) is None
    with pytest.raises(ValueError, match="ready"):
        service.run_frt(-1, profile_id)


def test_failure_at_link_insert_rolls_back_run(database):
    snapshot_id = SnapshotService(database).save(prepared(1200))
    service = CalculationService(database)

    def fail_link_insert(connection, cursor, statement, parameters, context, many):
        if statement.startswith("INSERT INTO observation_event_links"):
            raise RuntimeError("link insert failed")

    sql_event.listen(database, "before_cursor_execute", fail_link_insert)
    try:
        with pytest.raises(RuntimeError, match="link insert failed"):
            service.run_frt(snapshot_id, service.default_profile_version_id())
    finally:
        sql_event.remove(database, "before_cursor_execute", fail_link_insert)
    with Session(database) as session:
        assert (
            session.scalar(
                select(AnalysisRun.id).where(AnalysisRun.snapshot_id == snapshot_id)
            )
            is None
        )
    assert SnapshotService(database).get(snapshot_id) is not None
