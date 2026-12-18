from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.db.models import (
    PREvent,
    ProfileVersion,
    PRSource,
    Snapshot,
    SnapshotActor,
    SnapshotPR,
    SnapshotSource,
)
from app.services.metrics.frt import Rules, calculate_frt
from app.services.snapshots import PRHistory, SnapshotHistory

START = datetime(2025, 3, 10, 10, tzinfo=UTC)
CUTOFF = START + timedelta(hours=1)
RULES = Rules(
    ("issue_comment", "review_comment", "review_submitted"),
    True,
    True,
    "unknown",
    "include",
)


def action(seconds, actor=2, kind="issue_comment", state=None):
    return PREvent(
        event_kind=kind,
        actor_id=actor,
        review_state=state,
        occurred_at=START + timedelta(seconds=seconds) if seconds is not None else None,
        time_basis="published" if seconds is not None else "unknown",
    )


def pr(*events):
    for i, event in enumerate(events, 1):
        event.id = i
    return PRHistory(
        SnapshotPR(
            scope="cohort", pr_created_at=START, author_id=1, cutoff_state="open"
        ),
        {
            k: PRSource(status="complete")
            for k in ("reviews", "issue_comments", "review_comments")
        },
        list(events),
    )


def history(*prs):
    return SnapshotHistory(
        Snapshot(period_from=START.date(), period_to=START.date(), cutoff_at=CUTOFF),
        42,
        {"pr_listing": SnapshotSource(status="complete")},
        {
            1: SnapshotActor(actor_kind="human"),
            2: SnapshotActor(actor_kind="human"),
            3: SnapshotActor(actor_kind="bot"),
        },
        dict(enumerate(prs, 1)),
    )


def test_response_and_no_response():
    result = calculate_frt(history(pr(action(300, 1), action(1200)), pr()), RULES)
    assert (result.seconds, result.used, result.total) == (1200, 1, 2)
    first, second = result.observations.values()
    assert first.links[0].reason_code == "author_excluded"
    assert first.links[-1].event_id == 2 and first.links[-1].role == "first_response"
    assert second.seconds is None and second.status == "no_observation"


def test_even_median_and_fractional_seconds():
    result = calculate_frt(history(pr(action(1200)), pr(action(1201))), RULES)
    assert result.seconds == Decimal("1200.5")
    assert calculate_frt(history(pr(action(0.000001))), RULES).seconds == Decimal(
        "0.000001"
    )


@pytest.mark.parametrize("delay", [0, 3600])
def test_inclusive_creation_and_cutoff(delay):
    result = calculate_frt(history(pr(action(delay))), RULES)
    assert result.status == "measured" and result.seconds == delay


def test_cutoff_and_queue_are_not_responses():
    old = pr(action(10))
    old.card.scope = "queue_history"
    old.card.pr_created_at = START - timedelta(days=1)
    result = calculate_frt(history(old, pr(action(-1), action(3601))), RULES)
    assert (result.seconds, result.used, result.total) == (None, 0, 1)
    assert result.status == "no_observation"
    assert result.observations[1].cohort == "outside_period"


def test_missing_start_is_invalid():
    item = pr(action(5))
    item.card.pr_created_at = None
    result = calculate_frt(history(item), RULES)
    assert result.seconds is None and result.status == "invalid_data"
    assert result.observations[1].reason == "missing_created_at"


@pytest.mark.parametrize(
    "source_status", ["partial", "error", "unavailable", "unknown", "not_requested"]
)
def test_missing_earlier_history(source_status):
    item = pr(action(1200))
    item.sources["reviews"].status = source_status
    result = calculate_frt(history(item), RULES)
    assert result.seconds is None and result.status == "incomplete_source"
    assert result.observations[1].missing_sources == ["reviews"]
    assert result.observations[1].links[0].disposition == "context"


def test_only_the_enabled_prefix_is_required():
    item = pr(action(1200))
    del item.sources["reviews"]
    assert calculate_frt(history(item), RULES).seconds is None
    rules = replace(RULES, event_kinds=("issue_comment",))
    source = item.sources["issue_comments"]
    source.observation_through = START + timedelta(seconds=1200)
    assert calculate_frt(history(item), rules).seconds == 1200
    source.observation_through -= timedelta(microseconds=1)
    assert calculate_frt(history(item), rules).status == "incomplete_source"
    item.events = [action(0)]
    assert calculate_frt(history(item), RULES).seconds == 0


def test_profile_controls_public_actions():
    item = pr(
        action(1, 1),
        action(2, 3),
        action(3, kind="review_submitted", state="pending"),
        action(4),
        action(5, kind="review_comment"),
        action(6, kind="review_submitted", state="approved"),
    )
    assert calculate_frt(history(item), RULES).seconds == 4
    assert (
        calculate_frt(history(item), replace(RULES, exclude_author=False)).seconds == 1
    )
    assert calculate_frt(history(item), replace(RULES, exclude_bots=False)).seconds == 2
    version = ProfileVersion(
        methodology_version="frt-v1",
        rules={"frt_event_kinds": list(RULES.event_kinds)},
        general_comment_policy="exclude",
        unknown_actor_policy="unknown",
        exclude_author=True,
        exclude_bots=True,
        draft_policy="include",
    )
    assert calculate_frt(history(item), Rules.from_profile(version)).seconds == 5
    version.rules = {"frt_event_kinds": ["review_submitted"]}
    assert calculate_frt(history(item), Rules.from_profile(version)).seconds == 6
    version.rules = {"frt_event_kinds": ["other"]}
    with pytest.raises(ValueError):
        Rules.from_profile(version)


def test_unknown_actor_or_publication_may_hide_an_earlier_response():
    assert calculate_frt(history(pr(action(1, None), action(2))), RULES).seconds is None
    assert calculate_frt(history(pr(action(1), action(2, None))), RULES).seconds == 1
    assert calculate_frt(history(pr(action(1), action(None))), RULES).seconds is None
    assert calculate_frt(history(pr(action(1), action(None, 1))), RULES).seconds == 1
    rules = replace(RULES, unknown_actor_policy="exclude")
    assert calculate_frt(history(pr(action(1, None), action(2))), rules).seconds == 2


def test_closed_reopened_and_merged():
    item = pr(
        action(1, kind="closed"), action(2), action(3, kind="reopened"), action(5)
    )
    assert calculate_frt(history(item), RULES).seconds == 5
    item.card.observed_closed_at = START + timedelta(seconds=4)
    assert calculate_frt(history(item), RULES).status == "no_observation"
    item.card.observed_closed_at = None
    item.card.observed_merged_at = START + timedelta(seconds=4)
    assert calculate_frt(history(item), RULES).seconds is None
    item.card.observed_merged_at = CUTOFF + timedelta(days=1)
    assert calculate_frt(history(item), RULES).seconds == 5


def test_empty_and_unknown_listing_differ():
    data = history()
    result = calculate_frt(data, RULES)
    assert (
        result.seconds is None and result.total == 0 and result.reason == "empty_cohort"
    )
    data.sources["pr_listing"].status = "error"
    result = calculate_frt(data, RULES)
    assert result.total is None and result.status == "incomplete_source"
