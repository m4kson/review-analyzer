"""Offline demonstration of metric evidence, pagination and queue history."""

from datetime import timedelta

from app.cli.seed_demo import CUTOFF, START, _pr, demo_data
from app.db.connection import get_engine
from app.services.calculations import CalculationService
from app.services.snapshot_data import (
    AssignmentData,
    EventData,
    SnapshotData,
    SourceData,
)
from app.services.snapshots import SnapshotService


def history_data() -> SnapshotData:
    data = demo_data()
    data.selector_version = "review-analyzer-history-v1"
    first, second = data.prs
    first.assignments = (
        AssignmentData(
            source_key="request",
            event_kind="requested",
            requester_key="alex",
            reviewer_key="maria",
            occurred_at=START + timedelta(minutes=2),
            observed_at=CUTOFF,
        ),
    )
    first.sources["assignments"] = SourceData(status="complete", collected_count=1)
    first.events += tuple(
        EventData(
            source_kind="reviews",
            source_key=state,
            event_kind="review_submitted",
            review_state=state,
            actor_key="maria",
            occurred_at=START + timedelta(minutes=minute),
            time_basis="published",
            observed_at=CUTOFF,
            commit_sha=revision * 40,
            raw_payload={},
        )
        for state, minute, revision in (
            ("changes_requested", 30, "a"),
            ("approved", 50, "b"),
        )
    )
    merged = START + timedelta(hours=1)
    first.events += (
        EventData(
            source_kind="timeline",
            source_key="merge",
            event_kind="merged",
            actor_key="alex",
            occurred_at=merged,
            time_basis="lifecycle",
            observed_at=CUTOFF,
            raw_payload={},
            base_ref_after="main",
        ),
    )
    first.sources["reviews"].collected_count = 2
    first.sources["timeline"].collected_count = 2
    first.cutoff_state = "merged"
    first.observed_merged_at = merged
    missing = _pr(103, "Обработка ответа сервиса", START, ())
    missing.sources["review_comments"] = SourceData(
        status="unavailable", reason_code="denied"
    )
    draft = _pr(104, "Подготовка маршрутов", START, ())
    draft.cutoff_draft = True
    closed = _pr(105, "Удаление старого адаптера", START, ())
    closed.cutoff_state = "closed"
    closed.observed_closed_at = merged
    old = _pr(90, "Обработка очереди", START - timedelta(days=14), ())
    old.scope = "queue_history"
    repeated = tuple(
        _pr(n, f"Проверка маршрута /v1/{n}", START - timedelta(days=1), ())
        for n in range(106, 122)
    )
    data.prs = first, second, missing, draft, closed, *repeated, old
    data.sources["pr_listing"].collected_count = len(data.prs) - 1
    data.sources["queue_history"] = SourceData(
        status="partial", collected_count=1, reason_code="bounded_queue"
    )
    return data


if __name__ == "__main__":
    engine = get_engine()
    snapshots = SnapshotService(engine)
    service = CalculationService(engine)
    data = history_data()
    sid = next(
        (
            s.snapshot.id
            for s in snapshots.list_ready()
            if s.repository_github_id == data.repository.github_id
            and s.snapshot.origin == data.origin
            and s.snapshot.selector_version == data.selector_version
        ),
        None,
    )
    run_id = service.run_all(
        sid or snapshots.save(data), service.default_profile_version_id()
    )
    print(f"История PR · /calculations/{run_id}#index · /calculations/{run_id}/history")
