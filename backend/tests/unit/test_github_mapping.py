from dataclasses import replace
from datetime import date

import httpx
import pytest

from app.integrations.github import PR_ENDPOINTS, Pages
from app.integrations.github_mapping import Actors, map_pull
from app.services.github_import import collect
from app.services.selection import instant
from tests.fixtures.github import (
    CUTOFF,
    HUMAN,
    NOW,
    REPO,
    SELECTION,
    TEAM,
    TOKEN,
    card,
    client,
    respond,
    stamp,
)


def test_collect_paged_history_distinct_actions_and_assignments():
    with client(token=TOKEN) as github:
        data = collect(github, "https://github.com/" + REPO, SELECTION)
    assert data.repository.github_id == 123 and data.repository.default_branch == "main"
    assert data.sources["pr_listing"].source_details["pages"] == 2
    assert data.selection_rule["scopes"] == {
        "cohort": [10],
        "queue_history": [9],
        "unclassified": [],
    }
    assert data.sources["queue_history"].status == "complete"
    assert TOKEN not in repr(data) and "hidden" not in repr(data)
    pr, old = data.prs
    assert (
        old.pr_number == 9 and old.cutoff_state == "open" and old.cutoff_draft is False
    )
    assert pr.author_key == "user:1"
    assert {a.external_key: a.actor_kind for a in data.actors} == {
        "user:1": "human",
        "user:2": "bot",
        "user:3": "human",
        "team:3": "team",
    }
    assert pr.sources["issue_comments"].source_details["pages"] == 2
    assert pr.sources["issue_comments"].collected_count == 3
    assert [e.actor_key for e in pr.events if e.event_kind == "issue_comment"] == [
        "user:1",
        "user:2",
        "user:3",
    ]
    events = {(e.source_kind, e.source_key): e for e in pr.events}
    assert len(events) == len(pr.events) == 9
    assert set(events["issue_comments", "41"].raw_payload) == {
        "issue_comments",
        "timeline",
    }
    assert events["review_comments", "41"].occurred_at == instant(stamp(25))
    assert events["review_comments", "41"].related_event == ("reviews", "41")
    assert events["reviews", "41"].review_state == "changes_requested"
    assert events["reviews", "41"].commit_sha == "a" * 40
    assert events["reviews", "42"].review_state == "approved"
    assert events["reviews", "42"].commit_sha == "b" * 40
    assert events["timeline", "5"].related_event == ("reviews", "42")
    assert [(a.event_kind, a.reviewer_key) for a in pr.assignments] == [
        ("requested", "team:3"),
        ("removed", "team:3"),
        ("requested", "user:1"),
        ("observed_requested", "user:3"),
    ]
    assert pr.assignments[-1].occurred_at is None
    assert pr.assignments[2].raw_payload["role"] == "assignee"


@pytest.mark.parametrize(
    "failure,expected,reason,count",
    [
        ("empty", "complete", None, 0),
        ("forbidden", "unavailable", "forbidden", 0),
        ("failed_second", "partial", "server_error", 2),
        ("timeout", "error", "timeout", 0),
    ],
)
def test_comments_failure_preserves_card_and_other_sources(
    failure, expected, reason, count
):
    def handler(request):
        path = request.url.path
        if path.endswith("/issues/10/timeline"):
            return httpx.Response(200, json=[])
        if path.endswith("/issues/10/comments"):
            if failure == "empty":
                return httpx.Response(200, json=[])
            if failure == "forbidden":
                return httpx.Response(403)
            if failure == "timeout":
                raise httpx.ReadTimeout("timeout")
            if request.url.params["page"] == "2":
                return httpx.Response(502)
        return respond(request)

    with client(handler, retries=0) as github:
        pr = collect(github, REPO, SELECTION).prs[0]
    assert pr.sources["detail"].status == pr.sources["reviews"].status == "complete"
    data = pr.sources["issue_comments"]
    assert (data.status, data.reason_code, data.collected_count) == (
        expected,
        reason,
        count,
    )
    assert len([e for e in pr.events if e.source_kind == "issue_comments"]) == count
    if failure == "failed_second":
        assert data.checkpoint == {
            "source": "issue_comments",
            "page": 2,
            "pr_number": 10,
            "http_status": 502,
        }


def test_missing_detail_and_fallback_timeline_are_marked():
    def handler(request):
        if request.url.path.endswith(("/pulls/10", "/issues/10/comments")):
            return httpx.Response(404)
        return respond(request)

    with client(handler) as github:
        pr = collect(github, REPO, SELECTION).prs[0]
    assert pr.title == "Fix 10" and pr.sources["detail"].status == "unavailable"
    assert pr.sources["issue_comments"].status == "partial"
    assert [e.source_key for e in pr.events if e.source_kind == "issue_comments"] == [
        "41"
    ]


def test_no_fabricated_author_time_or_revision():
    pages = {key: Pages([], 1) for key in PR_ENDPOINTS}
    pages["reviews"].items.append(
        {"id": 8, "user": HUMAN, "state": "PENDING", "body": "private draft"}
    )
    pages["review_comments"].items.extend(
        [
            {"id": 9, "pull_request_review_id": 8, "body": "private note"},
            {
                "id": 10,
                "pull_request_review_id": 99,
                "user": None,
                "created_at": stamp(5),
            },
        ]
    )
    pages["commits"].items.append({"sha": "unverified"})
    detail = card() | {
        "user": None,
        "commits": 300,
        "assignees": [HUMAN],
        "requested_teams": [TEAM],
    }
    pr = map_pull(detail, pages, Actors(), NOW, CUTOFF)
    assert pr.author_key is None and "private" not in repr(pr.events)
    assert len(pr.events) == 2
    assert pr.events[-1].time_basis == "unknown" and pr.events[-1].occurred_at is None
    assert pr.sources["review_comments"].status == "partial"
    assert pr.sources["commits"].collected_count == 0
    assert "commit_cap" in pr.sources["commits"].source_details["limitations"]
    assert [a.raw_payload["role"] for a in pr.assignments] == ["assignee", "reviewer"]


def test_old_pr_outside_requested_history_limits_only_queue():
    with client() as github:
        data = collect(github, REPO, replace(SELECTION, queue_since=date(2026, 1, 1)))
    assert data.sources["pr_listing"].status == "complete"
    assert data.sources["queue_history"].reason_code == "bounded_queue"
    assert [p.pr_number for p in data.prs] == [10]


def test_incomplete_listing_retains_known_pr_and_checkpoint():
    def handler(request):
        if request.url.path.endswith("/pulls") and request.url.params["page"] == "2":
            return httpx.Response(503)
        return respond(request)

    with client(handler, retries=0) as github:
        data = collect(github, REPO, SELECTION)
    assert [p.pr_number for p in data.prs] == [10]
    for name in ("queue_history", "pr_listing"):
        assert data.sources[name].status == "partial"
        assert data.sources[name].checkpoint["page"] == 2
    listing = data.sources["pr_listing"]
    assert listing.observation_from is None and listing.observation_through is None
    assert listing.source_details["oldest_listed"] == instant(stamp(0)).isoformat()
