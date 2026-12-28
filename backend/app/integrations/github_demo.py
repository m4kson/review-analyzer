"""Isolated GitHub simulator for the quota demo. Never sends requests to a network."""

import os
from datetime import timedelta

import httpx

from app.integrations.github import GitHubClient, utc_now

REPO = "demo/review"
COVERAGE_REPO = "demo/coverage"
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

    def card(n, coverage):
        item = {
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

        if coverage:
            merged = f"2026-01-{n:02d}T12:00:00Z"
            item.update(
                state="closed",
                closed_at=merged,
                merged_at=merged,
                base={"ref": "main", "sha": f"{n * 2 - 1:040x}"},
                commits=1,
            )
        return item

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
        coverage = path.startswith("/repos/" + COVERAGE_REPO)
        repo = COVERAGE_REPO if coverage else REPO
        if not path.startswith("/repos/" + repo):
            return httpx.Response(404)
        path = path.removeprefix("/repos/" + repo)
        if path == "":
            data = {
                "id": 9223372036854775700 + int(coverage),
                "owner": {"login": "demo"},
                "name": repo.split("/")[1],
                "private": False,
                "default_branch": "main",
                "created_at": "2025-01-01T00:00:00Z",
            }
        elif path == "/branches":
            data = [{"name": "main"}, {"name": "release"}]
        elif path == "/pulls":
            data = [card(i, coverage) for i in range(4 if coverage else 10, 0, -1)]
        elif coverage and path.startswith("/commits/"):
            commit = path.split("/")[-1]
            data = {
                "sha": commit,
                "parents": [{"sha": f"{int(commit, 16) - 1:040x}"}, {"sha": "b" * 40}],
            }
        else:
            parts = path.strip("/").split("/")
            n = int(parts[1])
            data = []
            if len(parts) == 2:
                data = card(n, coverage)
            elif coverage and parts[2] == "timeline":
                data = [
                    {
                        "id": 400 + n,
                        "event": "merged",
                        "created_at": card(n, coverage)["merged_at"],
                        "commit_id": f"{2 * n:040x}",
                        "actor": reviewer,
                    }
                ]
            elif parts[2] == "requested_reviewers":
                data = {"users": [], "teams": []}
            elif parts[2] == "commits":
                data = [{"sha": "b" * 40}]
            elif path == f"/issues/{n}/comments":
                first = n == 4 and request.url.params["page"] == "1"
                if first:
                    headers["Link"] = (
                        f'<https://api.github.com/repos/{repo}/issues/4/comments?page=2>; rel="next"'
                    )
                elif n == 4 and not coverage and not auth and clock() < reset:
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


def coverage_transport():
    """Three measured pairs and one absent report. Never forward a real token."""

    def respond(request):
        root = "/api/v2/github/demo/repos/coverage/"
        if "authorization" in request.headers or not request.url.path.startswith(root):
            return httpx.Response(404)
        path = request.url.path.removeprefix(root)
        commit = request.url.params["sha"] if path == "totals/" else path.split("/")[1]
        index = int(commit, 16)
        if not 1 <= index <= 7:
            return httpx.Response(404)
        n = (index + 1) // 2
        totals = {
            "coverage": [80, 82, 75, 74, 90, 90, 84][index - 1],
            "sessions": 1,
            "files": 1,
        }
        if path == "totals/":
            data = {"totals": totals, "files": [{"name": "module.py"}]}
        elif path.endswith("/uploads/"):
            hour = 9 if index % 2 else 13
            data = {
                "next": None,
                "results": [
                    {
                        "state": "processed",
                        "upload_type": "uploaded",
                        "flags": [],
                        "updated_at": f"2026-01-{n:02d}T{hour:02d}:00:00Z",
                    }
                ],
            }
        else:
            data = {"commitid": commit, "state": "complete", "totals": totals}
        return httpx.Response(200, json=data)

    return httpx.MockTransport(respond)
