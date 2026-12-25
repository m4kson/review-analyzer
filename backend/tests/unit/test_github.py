import logging
from dataclasses import replace
from datetime import timedelta

import httpx
import pytest

from app.integrations.github import API_VERSION, parse_repository
from app.integrations.github_errors import GitHubError
from app.services.github_import import collect, import_snapshot
from tests.fixtures.github import NOW, REPO, SELECTION, TOKEN, client, respond


def test_public_repository_and_branch_pages(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "")

    def handler(request):
        assert request.url.host == "api.github.com"
        assert request.headers["x-github-api-version"] == API_VERSION
        assert "authorization" not in request.headers
        return respond(request)

    with client(handler, token=None) as github:
        assert parse_repository("https://github.com/org/demo/") == REPO
        assert github.repository(REPO) == github.repository(
            "https://github.com/org/demo"
        )
        assert github.branches(REPO) == ["release", "main"]
        with pytest.raises(GitHubError, match="branch_not_found"):
            collect(github, REPO, replace(SELECTION, branch="other"))


@pytest.mark.parametrize(
    "bad",
    [
        "org/..",
        "https://github.com@other.org/org/demo",
        "http://github.com/org/demo",
        "org/demo/issues",
        "org/demo?token=t",
        "org%2fdemo",
        "//other.org/x/y",
    ],
)
def test_invalid_before_http(bad):
    with (
        client(lambda _: pytest.fail("unexpected request")) as github,
        pytest.raises(ValueError),
    ):
        github.repository(bad)


def test_secrets_and_untrusted_pagination(monkeypatch, caplog):
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    caplog.set_level(logging.DEBUG)

    def handler(request):
        assert request.url.host == "api.github.com"
        assert request.headers["authorization"] == "Bearer " + TOKEN
        if request.url.path.endswith("/pulls"):
            return httpx.Response(
                200,
                json=[{"number": 4}],
                headers={
                    "link": f'<https://other.org/pulls?token={TOKEN}&page=2>; rel="next"'
                },
            )
        if request.url.path.endswith("/branches"):
            return httpx.Response(302, headers={"location": "https://other.org/"})
        return respond(request)

    with client(handler, token=None) as github:
        listing = github.pulls(REPO)
        assert listing.error.code == "incomplete_pagination"
        assert listing.items == [{"number": 4}]
        with pytest.raises(GitHubError, match="http_error"):
            github.branches(REPO)
        rows = github.history(REPO, 10, "issue_comments").items
    assert "hidden" not in repr(rows) and "Authorization" not in repr(rows)
    assert TOKEN not in repr(rows) + repr(vars(listing.error)) + caplog.text


@pytest.mark.parametrize(
    "status,headers,reason,delay",
    [
        (401, {}, "unauthorized", None),
        (404, {}, "not_found", None),
        (403, {}, "forbidden", None),
        (
            403,
            {
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(int(NOW.timestamp()) + 120),
                "Retry-After": "30",
            },
            "primary_limit",
            120,
        ),
        (403, {"Retry-After": "80"}, "secondary_limit", 80),
        (429, {"Retry-After": "Mon, 05 Jan 2026 00:01:30 GMT"}, "secondary_limit", 90),
        (429, {}, "secondary_limit", 60),
        (
            429,
            {
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(int(NOW.timestamp()) + 120),
            },
            "primary_limit",
            120,
        ),
    ],
)
def test_access_and_limits(status, headers, reason, delay):
    def handler(request):
        return httpx.Response(status, headers=headers, json={"message": TOKEN})

    with (
        client(
            handler, token=TOKEN, sleep=lambda _: pytest.fail("unexpected wait")
        ) as github,
        pytest.raises(GitHubError) as caught,
    ):
        github.repository(REPO)
    err = caught.value
    assert err.code == reason and err.status == status
    assert err.retry_at == (NOW + timedelta(seconds=delay) if delay else None)
    assert TOKEN not in str(err) + repr(vars(err))


def test_short_wait_and_bounded_retries(caplog):
    delays = []

    def handler(request):
        if not delays:
            return httpx.Response(429, headers={"Retry-After": "3"})
        if len(delays) == 1:
            return httpx.Response(503)
        return respond(request)

    with client(handler, sleep=delays.append) as github:
        assert github.repository(REPO)["id"] == 123
    assert delays == [3, 2]
    delays.clear()

    def timeout(request):
        raise httpx.ReadTimeout(TOKEN)

    with (
        client(timeout, sleep=delays.append) as github,
        pytest.raises(GitHubError, match="timeout") as caught,
    ):
        github.repository(REPO)
    assert delays == [1, 2]
    assert TOKEN not in str(caught.value) + caplog.text
    assert caught.value.__context__ is None


def test_checkpoint_for_interrupt_during_comments():
    def handler(request):
        if (
            request.url.path.endswith("/issues/10/comments")
            and request.url.params["page"] == "2"
        ):
            return httpx.Response(
                403, json={"message": "You have exceeded a secondary rate limit."}
            )
        return respond(request)

    with client(handler) as github, pytest.raises(GitHubError) as caught:
        collect(github, REPO, SELECTION)
    assert caught.value.checkpoint == {
        "source": "issue_comments",
        "page": 2,
        "pr_number": 10,
        "retry_at": (NOW + timedelta(minutes=1)).isoformat(),
        "http_status": 403,
    }


def test_empty_listing_and_listing_failure():
    def listing(response):
        def handler(request):
            return response if request.url.path.endswith("/pulls") else respond(request)

        return client(handler, retries=0)

    with listing(httpx.Response(200, json=[])) as github:
        data = collect(github, REPO, SELECTION)
        assert data.prs == () and data.sources["pr_listing"].status == "complete"
    with listing(httpx.Response(503)) as github:
        data = collect(github, REPO, SELECTION)
        assert data.prs == () and data.sources["pr_listing"].status == "error"
        with pytest.raises(GitHubError, match="server_error"):
            import_snapshot(None, github, REPO, SELECTION)


def test_private_repository_refused():
    with (
        client(
            lambda _: httpx.Response(200, json={"owner": {}, "private": True})
        ) as github,
        pytest.raises(GitHubError, match="not_public"),
    ):
        github.repository(REPO)


def test_sanitized_strings_and_error_details():
    def handler(request):
        return httpx.Response(
            200,
            json=[
                {
                    "url": "https://login:password@example.org/private",
                    "auth": "Authorization: Basic otherCredential",
                    "payload": {
                        "secret": "hidden",
                        "text": "https://example.org/a?x=1&token=differentValue",
                    },
                    "title": "Basic example",
                }
            ],
        )

    with client(handler) as github:
        item = github.history(REPO, 1, "reviews").items[0]
    assert item["title"] == "Basic example"
    assert item["payload"] == {"text": "[redacted]"}
    assert item["url"] == item["auth"] == "[redacted]"


def test_invalid_link_on_second_page_retains_both_pages():
    def handler(request):
        if request.url.params["page"] == "1":
            return respond(request)
        return httpx.Response(
            200,
            json=[{"number": 9}],
            headers={
                "Link": '<https://api.github.com/repos/org/demo/pulls?page=2>; rel="next"'
            },
        )

    with client(handler) as github:
        listing = github.pulls(REPO)
    assert listing.error.code == "incomplete_pagination"
    assert listing.pages == 2 and [p["number"] for p in listing.items] == [10, 9]
