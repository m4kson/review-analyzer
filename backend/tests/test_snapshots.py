from datetime import UTC, datetime

import pytest
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import (
    Base,
    PREvent,
    PRSource,
    Repository,
    Snapshot,
    SnapshotActor,
    SnapshotPR,
    SnapshotSource,
)

OBSERVED = datetime(2026, 1, 15, 12, tzinfo=UTC)


def test_migration(database, alembic):
    assert set(inspect(database).get_table_names()) == set(Base.metadata.tables) | {
        "alembic_version"
    }
    alembic("check")


@pytest.fixture(scope="module")
def history(database):
    with Session(database) as session, session.begin():
        repo = Repository(
            github_id=1,
            owner_login="example",
            name="project",
            html_url="https://github.com/example/project",
            last_observed_at=OBSERVED,
        )
        session.add(repo)
        session.flush()
        snapshots = [
            Snapshot(
                repository_id=repo.id,
                repository_full_name="example/project",
                target_branch="main",
                origin="fixture",
                selection_kind="period",
                selector_version="v1",
                period_from=OBSERVED.date(),
                period_to=OBSERVED.date(),
                cutoff_at=OBSERVED,
            )
            for _ in range(2)
        ]
        session.add_all(snapshots)
        session.flush()
        first, second = snapshots
        actor = SnapshotActor(
            snapshot_id=first.id,
            external_key="github:user:10",
            actor_kind="human",
            classification_basis="fixture",
            observed_at=OBSERVED,
        )
        other = SnapshotActor(
            snapshot_id=second.id,
            external_key="github:user:20",
            actor_kind="human",
            classification_basis="fixture",
            observed_at=OBSERVED,
        )
        session.add_all([actor, other])
        session.flush()
        session.add_all(
            [
                SnapshotSource(
                    snapshot_id=first.id,
                    source_kind="pr_listing",
                    status="complete",
                    collected_count=1,
                ),
                SnapshotPR(
                    snapshot_id=first.id,
                    pr_number=7,
                    scope="cohort",
                    author_id=actor.id,
                    observed_at=OBSERVED,
                    cutoff_state="open",
                ),
                SnapshotPR(
                    snapshot_id=second.id,
                    pr_number=7,
                    scope="cohort",
                    observed_at=OBSERVED,
                    cutoff_state="open",
                ),
            ]
        )
        session.flush()
        session.add(
            PRSource(
                snapshot_id=first.id,
                pr_number=7,
                source_kind="timeline",
                status="complete",
                collected_count=1,
            )
        )
        event = PREvent(
            snapshot_id=first.id,
            pr_number=7,
            source_kind="timeline",
            source_key="event:1",
            event_kind="created",
            actor_id=actor.id,
            occurred_at=OBSERVED,
            observed_at=OBSERVED,
            time_basis="lifecycle",
            raw_payload={"id": 1},
        )
        session.add(event)
        session.flush()
        return first.id, other.id, actor.id, event.id


def test_snapshot_round_trip(database, history):
    first, _, actor, event = history
    with Session(database) as session:
        assert session.get(Snapshot, first).status == "building"
        assert session.get(SnapshotSource, (first, "pr_listing")).collected_count == 1
        assert session.get(SnapshotPR, (first, 7)).author_id == actor
        assert session.get(PRSource, (first, 7, "timeline")).status == "complete"
        saved = session.get(PREvent, (first, 7, event))
        assert saved.actor_id == actor
        assert saved.raw_payload == {"id": 1}


@pytest.mark.parametrize(
    ("model", "column", "constraint"),
    [
        (SnapshotPR, "author_id", "snapshot_prs_author_id_fk"),
        (PREvent, "actor_id", "pr_events_actor_id_fk"),
    ],
)
def test_reject_cross_snapshot_actor(database, history, model, column, constraint):
    first, other_actor, _, _ = history
    with Session(database) as session:
        row = session.scalar(select(model).where(model.snapshot_id == first))
        setattr(row, column, other_actor)
        with pytest.raises(IntegrityError) as error:
            session.flush()
        assert error.value.orig.sqlstate == "23503"
        assert error.value.orig.diag.constraint_name == constraint
