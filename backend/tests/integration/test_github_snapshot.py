from dataclasses import replace
from datetime import date

from app.services.calculations import CalculationService
from app.services.github_import import import_snapshot
from app.services.snapshots import SnapshotService
from tests.fixtures.github import REPO, SELECTION, TOKEN, client


def test_import_and_recalculate_without_http(database, caplog):
    with client(token=TOKEN) as github:
        history = import_snapshot(database, github, REPO, SELECTION)
    sid = history.snapshot.id
    stored = SnapshotService(database).get(sid)
    assert stored.snapshot.status == "ready" and stored.snapshot.origin == "github"
    assert stored.prs[9].card.scope == "queue_history"
    pr = stored.prs[10]
    assert len(pr.assignments) == 4 and len(pr.events) == 9
    assert pr.sources["issue_comments"].collected_count == 3
    assert pr.sources["commits"].source_details["shas"] == ["a" * 40, "b" * 40]
    events = {(e.source_kind, e.source_key): e for e in pr.events}
    assert events["timeline", "5"].related_event_id == events["reviews", "42"].id
    assert (
        events["review_comments", "41"].related_event_id == events["reviews", "41"].id
    )
    assert TOKEN not in str([vars(e) for e in pr.events]) + caplog.text

    service = CalculationService(database)
    profile = service.default_profile_version_id()
    first, second = (service.get(service.run_all(sid, profile)) for _ in range(2))
    assert first.run.id != second.run.id
    assert first.metric.raw_value == 1200
    assert events["issue_comments", "52"].id in [
        e.event.id for e in first.prs[10].events
    ]
    assert first.metrics["RB"].raw_value == 1
    assert first.metrics["RR"].raw_value == 100
    assert first.metrics["AR"].raw_value == 1
    assert all(first.metrics[k].raw_reason for k in ("DDR", "BER", "RC", "TCI"))
    assert len(first.metrics) == len(second.metrics) == 12
    for code, row in first.metrics.items():
        for key in (
            "raw_value",
            "raw_status",
            "raw_reason",
            "coverage_status",
            "coverage_reason",
            "coverage_used",
            "coverage_total",
            "score",
        ):
            assert getattr(row, key) == getattr(second.metrics[code], key)
    assert first.maturity == second.maturity


def test_limited_history_does_not_publish_branch_backlog(database):
    with client() as github:
        history = import_snapshot(
            database, github, REPO, replace(SELECTION, queue_since=date(2026, 1, 1))
        )
    service = CalculationService(database)
    result = service.get(
        service.run_all(history.snapshot.id, service.default_profile_version_id())
    )
    assert result.metrics["RB"].raw_value is None
    assert result.metrics["RB"].raw_reason == "incomplete_queue"
    assert result.metric.raw_value == 1200
