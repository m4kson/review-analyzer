"""Isolated GitHub simulator for the quota demo. Never sends requests to a network."""

import os
from datetime import timedelta

import httpx

from app.integrations.github import GitHubClient, utc_now

REPO = "demo/review"
DEMO_TOKEN = "demo-review"


def demo_enabled():
    return os.environ.get("REVIEW_GITHUB_DEMO") == "1"


def github_client(token, *, demo=False, clock=utc_now, started=None):
    if demo:
        return GitHubClient(
            token=token, clock=clock, transport=demo_transport(clock, started)
        )
    return GitHubClient(token=token, clock=clock)


def demo_transport(clock, started=None):
    reset = (started or clock()) + timedelta(minutes=10)
    author = {"id": 1, "login": "author", "type": "User"}
    reviewer = {"id": 2, "login": "reviewer", "type": "User"}

    def card(n):
        return {
            "id": 100 + n,
            "number": n,
            "title": f"Обновление модуля {n}",
            "user": author,
            "created_at": f"2026-01-{n:02d}T10:00:00Z",
            "state": "open",
            "draft": False,
            "base": {"ref": "main", "sha": "a" * 40},
            "head": {"ref": f"change-{n}", "sha": "b" * 40},
        }

    def respond(request):
        auth = request.headers.get("authorization")
        if auth and auth != "Bearer " + DEMO_TOKEN:
            return httpx.Response(401)
        remaining = 5000 if auth else 60
        headers = {
            "X-RateLimit-Remaining": str(remaining),
            "X-RateLimit-Reset": str(int(reset.timestamp())),
        }
        path = request.url.path
        if path == "/rate_limit":
            return httpx.Response(
                200,
                json={
                    "resources": {
                        "core": {
                            "remaining": remaining,
                            "reset": int(reset.timestamp()),
                        }
                    }
                },
            )
        if not path.startswith("/repos/" + REPO):
            return httpx.Response(404)
        path = path.removeprefix("/repos/" + REPO)
        if path == "":
            data = {
                "id": 9223372036854775700,
                "owner": {"login": "demo"},
                "name": "review",
                "private": False,
                "default_branch": "main",
                "created_at": "2025-01-01T00:00:00Z",
            }
        elif path == "/branches":
            data = [{"name": "main"}, {"name": "release"}]
        elif path == "/pulls":
            data = [card(i) for i in range(10, 0, -1)]
        else:
            parts = path.strip("/").split("/")
            n = int(parts[1])
            data = []
            if len(parts) == 2:
                data = card(n)
            elif parts[2] == "requested_reviewers":
                data = {"users": [], "teams": []}
            elif parts[2] == "commits":
                data = [{"sha": "b" * 40}]
            elif path == f"/issues/{n}/comments":
                first = n == 4 and request.url.params["page"] == "1"
                if first:
                    headers["Link"] = (
                        '<https://api.github.com/repos/demo/review/issues/4/comments?page=2>; rel="next"'
                    )
                elif n == 4 and not auth and clock() < reset:
                    headers["X-RateLimit-Remaining"] = "0"
                    return httpx.Response(403, headers=headers)
                data = [
                    {
                        "id": n * 100 + int(first),
                        "user": author if first else reviewer,
                        "created_at": f"2026-01-{n:02d}T10:{'05' if first else '20'}:00Z",
                        "body": "Пояснение автора" if first else "Проверено",
                    }
                ]
        return httpx.Response(200, json=data, headers=headers)

    return httpx.MockTransport(respond)
