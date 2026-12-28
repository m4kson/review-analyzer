"""Small histories with explicit answers, independent of PostgreSQL and the network."""

from datetime import timedelta
from decimal import Decimal

import pytest

from app.db.models import (
    CoverageReport,
    DefectPRLink,
    PRCoveragePair,
    PRDiffLine,
    PRDiffManifest,
    PRSource,
    ReviewerAssignmentEvent,
    SnapshotActor,
    SnapshotDefect,
    SnapshotSource,
    SnapshotTeamMember,
)
from app.services.metrics.common import Context
from app.services.metrics.registry import calculate_all
from tests.fixtures.metrics import CUTOFF, RULES, START, action, history, pr

A, B = "a" * 40, "b" * 40


def calculate(data, population="observed_active", rules=RULES):
    return calculate_all(Context.build(data, rules), population)


def review(seconds, state="approved", sha=A, actor=2):
    event = action(seconds, actor, "review_submitted", state)
    event.commit_sha = sha
    return event


def merged(*events, at=600):
    merge = action(at, kind="merged")
    merge.commit_sha = B
    merge.time_basis = "lifecycle"
    item = pr(*events, merge)
    item.sources["timeline"] = PRSource(status="complete")
    item.card.cutoff_state = "merged"
    return item


def test_timing_medians_branch_and_cutoff():
    other = merged(review(100))
    other.card.cutoff_base_ref = "release"
    later = pr(review(3601), action(3700, kind="merged"))
    data = history(merged(review(60)), merged(review(60), at=601), other, later)
    metrics = calculate(data)
    assert metrics["RCT"].value == Decimal("600.5")
    assert metrics["TTM"].value == Decimal("540.5")
    assert metrics["RCT"].total == metrics["TTM"].used == 2
    assert metrics["RCT"].rows[2].reason == "different_merge_branch"
    assert metrics["FRT"].value == 60 and metrics["FRT"].used == 3
    assert metrics["CAR"].value == 75
    assert metrics["AR"].value == Decimal("0.75")


def test_merge_must_be_confirmed_and_consistent():
    item = merged(review(1))
    item.card.cutoff_base_ref = None
    item.card.observed_base_ref = "main"
    metrics = calculate(history(item))
    assert metrics["RCT"].reason == "unknown_merge_branch"
    assert metrics["TTM"].value is None
    item.card.observed_merged_at = START + timedelta(seconds=650)
    assert calculate(history(item))["RCT"].status == "invalid_data"


def test_dismissal_leaves_only_the_previous_approval():
    dismissal = action(400, kind="review_dismissed")
    dismissal.related_event_id = 2
    item = merged(review(100), review(300), dismissal)
    ttm = calculate(history(item))["TTM"]
    assert ttm.value == 500
    assert {
        (link.event_id, link.role, link.reason_code) for link in ttm.rows[0].links
    } >= {
        (1, "last_approval", None),
        (2, "review", "approval_dismissed"),
        (3, "dismissal", None),
    }
    item.events[0].review_state = "commented"
    assert calculate(history(item))["TTM"].reason == "no_active_approval"
    dismissal.related_event_id = None
    assert calculate(history(item))["TTM"].reason == "ambiguous_dismissal"
    item.sources["timeline"].status = "partial"
    assert calculate(history(item))["TTM"].reason == "incomplete_dismissals"


def test_late_dismissal_author_bot_and_pending_do_not_replace_approval():
    item = merged(
        review(10), review(20, actor=1), review(30, actor=3), review(40, "pending")
    )
    late = action(700, kind="review_dismissed")
    late.id, late.related_event_id = 6, 1
    item.events.append(late)
    result = calculate(history(item))
    assert result["TTM"].value == 590
    assert result["CAR"].value == 100
    assert result["AR"].value == 1


@pytest.mark.parametrize(
    ("sha", "expected", "reason"),
    [
        (B, 100, "reviewed_new_revision"),
        (A, 0, "no_revision_change"),
        (None, None, "unknown_revision"),
    ],
)
def test_reviewed_revision(sha, expected, reason):
    data = history(pr(review(10, "changes_requested"), review(50, sha=sha)))
    result = calculate(data)
    assert result["RR"].value == expected
    assert result["RR"].rows[0].reason == reason
    assert result["CAR"].value == 0
    for code in ("RR", "CAR"):
        assert result[code].details["approximation"] == "Приближение по событиям"


def test_reviews_use_the_original_cohort_even_with_partial_history():
    data = history(pr(review(15)), pr())
    assert calculate(data)["CAR"].value == 50
    data.prs[2].sources["reviews"].status = "partial"
    metrics = calculate(data)
    for code in ("RR", "CAR", "AR"):
        metric = metrics[code]
        assert metric.value is None and metric.reason == "incomplete_history"
        assert (metric.used, metric.total, metric.denominator) == (1, 2, 2)
    assert metrics["RU"].value is None


def test_roster_negative_ru_zero_mean_and_distinct_participants():
    empty = pr()
    empty.assignments.append(ReviewerAssignmentEvent(reviewer_id=4))
    data = history(pr(action(10), action(20), review(30), action(40, actor=1)), empty)
    data.actors.update({i: SnapshotActor(actor_kind="human") for i in (4, 5)})
    data.team_members = {i: SnapshotTeamMember(actor_id=i) for i in (1, 2, 4, 5)}
    data.sources["team_roster"] = SnapshotSource(status="complete", collected_count=4)
    metrics = calculate(data)
    assert metrics["RU"].value == 1 and metrics["RU"].used == 1
    assert metrics["AR"].value == Decimal("0.5")
    assert metrics["AR"].rows[0].links[1].reason_code == "repeat_participant"
    assert metrics["AR"].rows[1].value == 0
    ru = calculate(data, "full_roster")["RU"]
    assert ru.details["population"] == "full_roster"
    assert ru.value == 1 - Decimal(3).sqrt()
    assert [row.value for row in ru.rows] == [0, 1, 0, 0]
    data.prs[1].events.clear()
    ru = calculate(data, "full_roster")["RU"]
    assert ru.value is None and ru.reason == "zero_mean"
    data.sources["team_roster"].status = "partial"
    assert calculate(data, "full_roster")["RU"].reason == "unknown_roster"


def test_backlog_includes_old_pr_but_excludes_drafts_and_answered_prs():
    old = pr(action(3601))
    old.card.scope = "queue_history"
    old.card.pr_created_at = START - timedelta(days=1)
    draft = pr()
    draft.card.cutoff_draft = True
    data = history(old, draft, pr(action(20)), pr(action(10, actor=1)))
    data.sources["queue_history"] = SnapshotSource(status="complete")
    result = calculate(data)
    assert result["RB"].value == 2 and result["RB"].total == 4
    assert result["AR"].denominator == result["FRT"].total == 3
    data.sources["queue_history"].status = "partial"
    rb = calculate(data)["RB"]
    assert rb.value is None and rb.total is None and rb.reason == "incomplete_queue"
    assert rb.details["visible_backlog"] == 2


def observed(*items):
    data = history(*items)
    data.sources["defects"] = SnapshotSource(status="complete")
    for item in items:
        item.sources["defects"] = PRSource(
            status="complete", observation_from=START, observation_through=CUTOFF
        )
    return data


def defect(data, key, phase, *numbers):
    data.defects[key] = SnapshotDefect(
        id=key,
        confirmation_status="confirmed",
        detection_phase=phase,
        detected_at=START,
        confirmed_at=CUTOFF,
    )
    data.defect_links.extend(
        DefectPRLink(
            defect_id=key,
            pr_number=n,
            attribution_status="confirmed",
            established_at=CUTOFF,
        )
        for n in numbers
    )


def test_confirmed_defects_count_once_across_prs():
    data = observed(pr(), pr())
    defect(data, 1, "review", 1)
    defect(data, 2, "production", 1, 2)
    defect(data, 3, "production", 2)
    data.defects[3].confirmation_status = "unconfirmed"
    defect(data, 4, "production", 1)
    data.defects[4].confirmed_at = CUTOFF + timedelta(days=1)
    result = calculate(data)
    assert result["DDR"].value == result["BER"].value == 50
    assert result["DDR"].denominator == 2
    assert result["BER"].numerator == 1
    del data.prs[2].sources["defects"]
    result = calculate(data)
    assert result["DDR"].value is None
    assert (result["BER"].value, result["BER"].used, result["BER"].total) == (100, 1, 2)


def test_unknown_attribution_is_not_a_known_zero():
    data = observed(pr())
    defect(data, 1, "production", 1)
    data.defect_links[0].attribution_status = "possible"
    result = calculate(data)
    for code in ("DDR", "BER"):
        assert (
            result[code].value is None
            and result[code].reason == "unknown_defect_attribution"
        )


def test_missing_register_empty_register_and_no_observed_prs():
    result = calculate(history(pr()))
    for code in ("DDR", "BER", "RC"):
        assert result[code].status == "source_missing" and result[code].value is None
    result = calculate(observed(pr()))
    assert result["BER"].value == 0
    assert result["DDR"].status == "zero_denominator"
    result = calculate(observed())
    for code in ("DDR", "BER", "RR", "CAR", "AR"):
        assert (
            result[code].status == "zero_denominator" and result[code].denominator == 0
        )


def with_diff(size, *viewed):
    events = []
    for i, line in enumerate(viewed, 1):
        e = action(i, kind="line_viewed")
        e.time_basis, e.diff_line_id = "verified", line
        events.append(e)
    item = pr(*events)
    item.sources["line_log"] = PRSource(status="complete")
    item.diff = PRDiffManifest(expected_lines=size, base_sha=A, head_sha=B)
    item.lines = {i: PRDiffLine(id=i) for i in range(1, size + 1)}
    return item


def test_line_coverage_is_weighted_by_lines_and_deduplicated_per_pr():
    data = history(with_diff(1, 1, 1), with_diff(3, 1))
    data.sources["line_log"] = SnapshotSource(status="complete")
    rc = calculate(data)["RC"]
    assert (rc.value, rc.numerator, rc.denominator) == (50, 2, 4)
    assert rc.rows[0].links[1].reason_code == "repeat_view"
    data.prs[2].diff.expected_lines = None
    rc = calculate(data)["RC"]
    assert rc.value is None and rc.used == 1 and rc.rows[1].reason == "unverified_diff"
    data.prs[2].diff = None
    assert calculate(data)["RC"].rows[1].reason == "missing_diff"


def test_empty_diff_zero_views_and_unavailable_journal_are_distinct():
    data = history(with_diff(0))
    data.sources["line_log"] = SnapshotSource(status="complete")
    assert calculate(data)["RC"].status == "zero_denominator"
    data.prs[1] = with_diff(5)
    assert calculate(data)["RC"].value == 0
    data.prs[1].sources["line_log"].status = "unavailable"
    assert calculate(data)["RC"].value is None


def reports(*values):
    data = history(*(merged() for _ in values))
    for n, after in enumerate(values, 1):
        item = data.prs[n]
        item.coverage_pair = PRCoveragePair(
            pair_status="verified",
            merge_event_id=item.events[-1].id,
            before_report_id=n * 2,
            after_report_id=n * 2 + 1,
            before_sha=A,
            after_sha=B,
            verified_at=CUTOFF,
        )
        for key, sha, percent in [(2 * n, A, "80"), (2 * n + 1, B, after)]:
            data.reports[key] = CoverageReport(
                id=key,
                sha=sha,
                scope_key="overall",
                coverage_percent=Decimal(percent),
                report_status="valid",
                report_at=CUTOFF,
            )
    return data


@pytest.mark.parametrize(
    ("after", "delta"), [("80.5", "0.5"), ("79", "-1"), ("80", "0")]
)
def test_signed_tci_in_percentage_points(after, delta):
    tci = calculate(reports(after))["TCI"]
    assert tci.status == "measured" and tci.value == Decimal(delta)


def test_mean_only_uses_verified_pairs_available_at_cutoff():
    data = reports("81", "78", "0", "0", "0")
    data.prs[3].coverage_pair.pair_status = "ambiguous"
    data.reports[9].scope_key = "patch"
    data.reports[11].report_at = CUTOFF + timedelta(seconds=1)
    tci = calculate(data)["TCI"]
    assert (tci.value, tci.used, tci.total) == (Decimal("-0.5"), 2, 5)
    assert [row.reason for row in tci.rows[2:]] == [
        "ambiguous",
        "incomparable_reports",
        "report_not_available_at_cutoff",
    ]
    data.prs[1].events[-1].commit_sha = A
    data.prs[2].coverage_pair = None
    tci = calculate(data)["TCI"]
    assert tci.value is None and tci.reason == "merge_sha_mismatch"


def test_defect_outside_cohort_and_observation_horizon():
    old = pr()
    old.card.scope = "queue_history"
    old.card.pr_created_at = START - timedelta(days=1)
    data = observed(pr(), old)
    defect(data, 1, "review", 1)
    defect(data, 2, "production", 2)
    defect(data, 3, "production", 1)
    data.prs[1].sources["defects"].observation_from = START + timedelta(seconds=1)
    data.prs[1].sources["defects"].observation_through = CUTOFF + timedelta(days=1)
    result = calculate(data)
    assert result["DDR"].value == 100
    assert {row.reason for row in result["DDR"].rows} == {
        "review",
        "outside_cohort",
        "outside_production_window",
    }
    assert result["BER"].value == 0 and result["BER"].denominator == 1


def test_unknown_horizon_and_incomplete_listing_are_not_empty_samples():
    data = observed(pr())
    data.prs[1].sources["defects"].observation_through = None
    assert calculate(data)["BER"].status == "source_missing"
    data = history()
    data.sources["pr_listing"].status = "partial"
    data.sources["queue_history"] = SnapshotSource(status="complete")
    result = calculate(data)
    for code in ("RR", "CAR", "AR", "RB", "TCI"):
        assert result[code].total is None and result[code].status == "incomplete_source"


def test_unconfirmed_queue_state_and_explicit_selection():
    data = history(pr())
    data.sources["queue_history"] = SnapshotSource(status="complete")
    data.prs[1].card.cutoff_base_ref = None
    assert calculate(data)["RB"].reason == "unknown_readiness"
    data.prs[1].card.cutoff_base_ref = "main"
    data.snapshot.selection_kind = "explicit_prs"
    assert calculate(data)["RB"].reason == "incomplete_queue"


def test_same_second_does_not_prove_a_later_revision():
    data = history(pr(review(10, "changes_requested"), review(10, sha=B)))
    result = calculate(data)
    assert result["RR"].rows[0].reason == "unknown_review_order"
    assert result["RR"].value is None and result["CAR"].value == 0


def test_partial_history_cannot_undo_an_already_observed_request_and_new_review():
    item = pr(review(10, "changes_requested"), review(20, sha=B))
    item.sources["reviews"].status = "partial"
    result = calculate(history(item))
    assert result["RR"].value == 100
    assert result["CAR"].value == 0
    assert result["AR"].value is None


def test_new_action_after_cutoff_does_not_change_any_metric():
    data = history(pr(action(10)))
    expected = calculate(data)
    future = review(3601, "changes_requested")
    future.id = 2
    data.prs[1].events.append(future)
    assert calculate(data) == expected


def test_tci_with_a_missing_fourth_pair():
    data = reports("82", "74", "90", "1")
    for number, percent in enumerate((80, 75, 90, 84), 1):
        data.reports[number * 2].coverage_percent = Decimal(percent)
    data.prs[4].coverage_pair.pair_status = "missing"
    data.prs[4].coverage_pair.reason_code = "codecov_missing"
    del data.reports[9]
    tci = calculate(data)["TCI"]
    assert [row.value for row in tci.rows] == [2, -1, 0, None]
    assert (tci.value, tci.used, tci.total) == (Decimal(1) / 3, 3, 4)
    assert tci.rows[3].reason == "codecov_missing"
