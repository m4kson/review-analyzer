"""Small public history, assembled locally. No token, network or live clock needed."""

from datetime import UTC, date, datetime

import httpx

from app.integrations.github import GitHubClient
from app.services.selection import Selection

NOW = datetime(2026, 1, 5, tzinfo=UTC)
CUTOFF = datetime(2026, 1, 4, tzinfo=UTC)
SELECTION = Selection(
    branch="main",
    period_from=date(2026, 1, 1),
    period_to=date(2026, 1, 3),
    cutoff_at=CUTOFF,
)
REPO = "org/demo"
TOKEN = "ghp_fixtureSecret123"
AUTHOR = {"id": 1, "type": "User", "login": "author"}
BOT = {"id": 2, "type": "Bot", "login": "tool[bot]"}
HUMAN = {"id": 3, "type": "User", "login": "reader"}
TEAM = {"id": 3, "slug": "docs"}
NEXT = {"Link": '<https://api.github.com/repositories/123/resource?page=2>; rel="next"'}


def stamp(minute):
    return f"2026-01-02T10:{minute:02d}:00Z"


def card(n=10):
    return {
        "id": 8000 + n,
        "number": n,
        "user": AUTHOR,
        "title": f"Fix {n}",
        "html_url": f"https://github.com/{REPO}/pull/{n}",
        "state": "open",
        "draft": False,
        "created_at": stamp(0) if n == 10 else "2025-12-31T23:59:59Z",
        "base": {"ref": "main", "sha": "c" * 40},
        "head": {"ref": "fix", "sha": "b" * 40},
    }


def history():
    reviews = [
        {
            "id": 41,
            "user": HUMAN,
            "state": "CHANGES_REQUESTED",
            "submitted_at": stamp(25),
            "commit_id": "a" * 40,
        },
        {
            "id": 42,
            "user": HUMAN,
            "state": "DISMISSED",
            "submitted_at": stamp(30),
            "commit_id": "b" * 40,
        },
    ]
    comments = [
        {"id": 41, "user": AUTHOR, "created_at": stamp(5), "body": "Hello"},
        {"id": 51, "user": BOT, "created_at": stamp(10)},
        {
            "id": 52,
            "user": HUMAN,
            "created_at": stamp(20),
            "body": f"{TOKEN} https://example.org/a?access_token=hidden",
            "headers": {"Authorization": TOKEN},
        },
    ]
    return {
        "/issues/10/timeline": [
            {
                "id": 1,
                "event": "review_requested",
                "actor": AUTHOR,
                "requested_team": TEAM,
                "created_at": stamp(1),
            },
            {
                "id": 2,
                "event": "review_request_removed",
                "actor": AUTHOR,
                "requested_team": TEAM,
                "created_at": stamp(2),
            },
            {
                "id": 3,
                "event": "assigned",
                "actor": AUTHOR,
                "assignee": AUTHOR,
                "created_at": stamp(3),
            },
            {
                "id": 4,
                "event": "ready_for_review",
                "actor": AUTHOR,
                "created_at": stamp(4),
            },
            {"event": "commented", **comments[0]},
            {"event": "reviewed", **reviews[0]},
            {
                "id": 5,
                "event": "review_dismissed",
                "actor": AUTHOR,
                "created_at": stamp(32),
                "dismissed_review": {"state": "approved", "review_id": 42},
            },
        ],
        "/pulls/10/reviews": reviews,
        "/issues/10/comments": comments,
        "/pulls/10/comments": [
            {
                "id": 41,
                "user": HUMAN,
                "created_at": stamp(12),
                "pull_request_review_id": 41,
                "body": "Please clarify",
                "commit_id": "a" * 40,
            }
        ],
        "/pulls/10/commits": [{"sha": "a" * 40}, {"sha": "b" * 40}],
        "/pulls/10/requested_reviewers": {"teams": [], "users": [HUMAN]},
    }


def respond(request):
    path = request.url.path.removeprefix("/repos/org/demo")
    page = int(request.url.params.get("page", 1))
    if path == "":
        return httpx.Response(
            200,
            json={
                "id": 123,
                "owner": {"login": "org"},
                "name": "demo",
                "private": False,
                "default_branch": "main",
                "created_at": "2020-01-01T00:00:00Z",
            },
        )
    if path == "/branches":
        return httpx.Response(
            200,
            json=[{"name": "release" if page == 1 else "main"}],
            headers=NEXT if page == 1 else {},
        )
    if path == "/pulls":
        assert request.url.params["state"] == "all" and "base" not in request.url.params
        return httpx.Response(
            200,
            json=[card()] if page == 1 else [card(), card(9)],
            headers=NEXT if page == 1 else {},
        )
    if path in ("/pulls/10", "/pulls/9"):
        return httpx.Response(200, json=card(int(path.split("/")[-1])))
    if path.startswith(("/pulls/9/", "/issues/9/")):
        return httpx.Response(
            200,
            json={"teams": [], "users": []}
            if path.endswith("requested_reviewers")
            else [],
        )
    data = history()[path]
    if path == "/issues/10/comments":
        return httpx.Response(
            200,
            json=data[:2] if page == 1 else data[1:],
            headers=NEXT if page == 1 else {},
        )
    return httpx.Response(200, json=data)


def client(handler=respond, *, token="", **kwargs):
    return GitHubClient(
        token=token, transport=httpx.MockTransport(handler), clock=lambda: NOW, **kwargs
    )
