from datetime import UTC, datetime

import pytest

from app.services.snapshot_data import CoveragePairData, SourceData, validate_snapshot
from tests.fixtures.snapshots import pytest_excerpt, sample


@pytest.mark.parametrize("numbers", [(0,), (7, 7), (), (7, 8)])
def test_invalid_or_incomplete_explicit_selection(numbers):
    data = sample(7)
    data.selection_kind = "explicit_prs"
    data.requested_pr_numbers = numbers
    with pytest.raises(ValueError):
        validate_snapshot(data)


def test_partial_selection_may_include_uncollected_numbers():
    data = pytest_excerpt()
    data.requested_pr_numbers += (13266,)
    data.sources["pr_listing"] = SourceData(
        status="partial", reason_code="missing_card", collected_count=2
    )
    validate_snapshot(data)


def test_source_errors_require_an_explanation():
    data = sample(7)
    data.prs[0].sources["reviews"] = SourceData(status="unavailable")
    with pytest.raises(ValueError, match="Missing reason"):
        validate_snapshot(data)


def test_unknown_snapshot_source_is_not_silently_discarded():
    data = sample()
    data.sources["typo"] = SourceData(status="complete")
    with pytest.raises(ValueError, match="Unknown snapshot sources"):
        validate_snapshot(data)


def test_old_pr_can_be_queue_history_only():
    data = sample(7)
    data.prs[0].pr_created_at = datetime(2025, 2, 28, 23, 59, tzinfo=UTC)
    with pytest.raises(ValueError, match="outside the period"):
        validate_snapshot(data)
    data.prs[0].scope = "queue_history"
    validate_snapshot(data)


def test_naive_event_time_is_not_interpreted_in_local_timezone():
    data = sample(7)
    data.prs[0].events[1].occurred_at = datetime(2025, 3, 10, 9)
    with pytest.raises(ValueError, match="occurred_at"):
        validate_snapshot(data)


def test_unresolved_diff_and_coverage_references():
    data = sample(7)
    item = data.prs[0]
    event = item.events[0]
    event.diff_line = ("file", "new", 1)
    with pytest.raises(ValueError, match="Unknown diff line"):
        validate_snapshot(data)
    event.diff_line = None
    item.coverage_pair = CoveragePairData(
        pair_status="verified", before_report="missing"
    )
    with pytest.raises(ValueError, match="Unknown report"):
        validate_snapshot(data)
    item.coverage_pair = CoveragePairData(
        pair_status="verified", merge_event=(event.source_kind, event.source_key)
    )
    with pytest.raises(ValueError, match="Missing merge event"):
        validate_snapshot(data)
