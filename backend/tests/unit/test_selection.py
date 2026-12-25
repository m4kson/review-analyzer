from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from app.integrations.github import PR_ENDPOINTS, Pages
from app.integrations.github_mapping import Actors, map_pull
from app.services.github_import import collect
from app.services.selection import instant
from tests.fixtures.github import (
    CUTOFF,
    NOW,
    REPO,
    SELECTION,
    card,
    client,
    respond,
    stamp,
)

AFTER = "2026-01-04T06:00:00Z"


def mapped(*events, **detail):
    pages = {key: Pages([], 1) for key in PR_ENDPOINTS}
    pages["timeline"].items.extend({"id": i, **row} for i, row in enumerate(events, 1))
    return map_pull(card() | detail, pages, Actors(), NOW, CUTOFF)


def test_period_utc_boundaries_and_separate_inclusive_cutoff():
    assert SELECTION.start == datetime(2026, 1, 1, tzinfo=UTC)
    assert SELECTION.end == CUTOFF
    assert SELECTION.candidate({"created_at": "2026-01-01T00:00:00Z"})
    assert SELECTION.candidate({"created_at": "2026-01-04T02:59:59.999999+03:00"})
    assert not SELECTION.candidate({"created_at": "2026-01-04T00:00:00Z"})
    early = replace(SELECTION, cutoff_at=instant(stamp(0)))
    assert early.rule()["truncated"] and not SELECTION.rule()["truncated"]
    assert early.candidate(card()) and not early.candidate(
        card() | {"created_at": stamp(1)}
    )
    assert early.scope(mapped()) == "cohort"
    assert early.scope(mapped(created_at=stamp(1))) is None


@pytest.mark.parametrize(
    "changes",
    [
        {"period_from": date(2026, 1, 10)},
        {"cutoff_at": datetime(2026, 1, 1)},
        {"cutoff_at": CUTOFF - timedelta(days=5)},
        {"branch": ""},
        {"queue_since": date(2026, 1, 2)},
    ],
)
def test_bad_parameters(changes):
    with pytest.raises(ValueError):
        replace(SELECTION, **changes)


def test_open_close_merge_and_reopen():
    assert mapped().cutoff_state == "open"
    closed = mapped(state="closed", closed_at=stamp(40))
    assert closed.cutoff_state == "closed" and closed.events[-1].event_kind == "closed"
    merged = mapped(
        {"event": "merged", "created_at": stamp(40)},
        state="closed",
        merged_at=stamp(40),
        closed_at=stamp(40),
        merge_commit_sha="c" * 40,
    )
    assert merged.cutoff_state == "merged" and merged.observed_merge_sha == "c" * 40
    assert len([e for e in merged.events if e.event_kind == "merged"]) == 1
    future = mapped(state="closed", merged_at=AFTER, closed_at=AFTER)
    assert future.observed_state == "merged" and future.cutoff_state == "open"
    closed_event = {"event": "closed", "created_at": stamp(30)}
    assert (
        mapped(closed_event, {"event": "reopened", "created_at": AFTER}).cutoff_state
        == "closed"
    )
    assert (
        mapped(
            closed_event, {"event": "reopened", "created_at": stamp(40)}
        ).cutoff_state
        == "open"
    )
    unknown = mapped({"event": "reopened", "created_at": AFTER})
    assert (
        unknown.cutoff_state == "unknown"
        and "unknown_lifecycle" in unknown.cutoff_state_basis
    )


def test_retarget_at_cutoff_and_at_merge():
    change = {
        "event": "base_ref_changed",
        "base_ref_before": "main",
        "base_ref_after": "release",
    }
    release = {"ref": "release"}
    moved = mapped(change | {"created_at": stamp(40)}, base=release)
    assert SELECTION.scope(moved) is None
    assert replace(SELECTION, branch="release").scope(moved) == "cohort"
    future = mapped(change | {"created_at": AFTER}, base=release)
    assert future.observed_base_ref == "release" and future.cutoff_base_ref == "main"
    merged = mapped(
        change | {"created_at": stamp(40)},
        base=release,
        state="closed",
        merged_at=stamp(30),
        closed_at=stamp(30),
    )
    assert merged.cutoff_base_ref == "main" and SELECTION.scope(merged) == "cohort"
    unknown = mapped({"event": "base_ref_changed", "created_at": AFTER}, base=release)
    assert (
        SELECTION.scope(unknown) == "unclassified"
        and "unknown_base" in unknown.cutoff_state_basis
    )


def test_draft_state_and_original_start():
    ready = {"event": "ready_for_review", "created_at": stamp(20)}
    pr = mapped(ready)
    assert pr.cutoff_draft is False and pr.pr_created_at == instant(stamp(0))
    assert mapped(ready | {"created_at": AFTER}).cutoff_draft is True
    assert (
        mapped(
            {"event": "convert_to_draft", "created_at": AFTER}, draft=True
        ).cutoff_draft
        is False
    )
    assert mapped({"event": "ready_for_review"}).cutoff_draft is None


def test_timeline_failure_preserves_uncertainty():
    def handler(request):
        if request.url.path.endswith("/issues/10/timeline"):
            return httpx.Response(403)
        return respond(request)

    with client(handler) as github:
        data = collect(github, REPO, SELECTION)
    pr = data.prs[0]
    assert pr.observed_state == "open" and pr.cutoff_state == "unknown"
    assert pr.cutoff_draft is None and pr.cutoff_base_ref is None
    assert pr.scope == "unclassified" and pr.scope_reason == "unknown_base"
    assert "incomplete_timeline" in pr.cutoff_state_basis
    assert (
        data.sources["pr_listing"].status
        == data.sources["queue_history"].status
        == "partial"
    )


def test_old_pr_closed_after_cutoff_can_be_in_queue():
    old = card(9) | {"state": "closed", "closed_at": AFTER}
    assert SELECTION.candidate(old)
    assert SELECTION.scope(mapped(**old)) == "queue_history"
    assert not SELECTION.candidate(old | {"closed_at": stamp(15)})


def test_gap_after_period_cannot_prove_backlog():
    with client() as github:
        data = collect(github, REPO, replace(SELECTION, period_to=date(2026, 1, 1)))
    assert data.sources["queue_history"].reason_code == "after_period_gap"
    assert data.sources["pr_listing"].status == "complete"
