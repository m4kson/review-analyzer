"""Small public-response shapes. Only synthetic identifiers and dummy credentials."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from app.integrations.codecov import CodecovClient
from app.services.coverage_pairs import Integration, compare, resolve

REPO = "owner/project"
BEFORE, AFTER, BASE, HEAD, MIDDLE, OLD = [c * 40 for c in "abcdef"]
CUTOFF = datetime(2026, 1, 1, tzinfo=UTC)
NOW = CUTOFF + timedelta(days=30)
TOKEN = "fake-secret-codecov"


def report(commit=BEFORE, *, value=0, metadata=None, files=None, load=None, count=1):
    totals = {"coverage": value, "files": 1, "sessions": count, "diff": [10, 100]}

    def route(request):
        assert request.url.host == "api.codecov.io"
        assert request.headers["authorization"] == "Bearer " + TOKEN
        if request.url.path.endswith("/uploads/"):
            row = {
                "state": "processed",
                "flags": [],
                "upload_type": "uploaded",
                "updated_at": CUTOFF.isoformat(),
            }
            return httpx.Response(200, json={"results": [row | (load or {})]})
        if request.url.path.endswith("/totals/"):
            assert request.url.params["sha"] == commit
            return httpx.Response(
                200, json={"totals": totals, "files": files or [{"name": "a.py"}]}
            )
        assert request.url.path.endswith("/commits/" + commit + "/")
        return httpx.Response(
            200,
            json={
                "commitid": commit,
                "totals": totals,
                "state": "complete",
                "timestamp": "2020-04-04T00:00:00Z",
            }
            | (metadata or {}),
        )

    with CodecovClient(
        transport=httpx.MockTransport(route), clock=lambda: NOW, token=TOKEN
    ) as client:
        return client.report(REPO, commit)


def test_overall_zero_and_cutoff_proxy():
    before, after = report(), report(AFTER)
    assert before.report_status == "valid" and before.coverage_percent == 0
    assert before.observed_at == NOW and before.report_at == CUTOFF
    assert before.raw_payload["time_basis"] == "processed_uploads"
    assert compare(before, after, CUTOFF, REPO) is None
    assert (
        compare(before, after, CUTOFF - timedelta(microseconds=1), REPO)
        == "report_not_available_at_cutoff"
    )
    assert compare(before, after, CUTOFF, "other/project") == "codecov_repo_mismatch"
    no_time = report(AFTER, load={"updated_at": None})
    assert compare(before, no_time, CUTOFF, REPO) == "unknown_report_time"
    direct = report(AFTER, metadata={"published_at": NOW.isoformat()})
    assert direct.raw_payload["time_basis"] == "publication"
    assert compare(before, direct, CUTOFF, REPO) == "report_not_available_at_cutoff"


@pytest.mark.parametrize(
    ("params", "reason"),
    [
        ({"metadata": {"commitid": BEFORE}}, "codecov_sha_mismatch"),
        ({"metadata": {"repository": "other/project"}}, "codecov_repo_mismatch"),
        ({"metadata": {"state": "pending"}}, "codecov_pending"),
        ({"metadata": {"state": "error"}}, "codecov_failed"),
        ({"metadata": {"totals": None}}, "codecov_missing"),
        ({"load": {"state": "processing"}}, "codecov_pending"),
        ({"load": {"flags": None}}, "codecov_scope"),
        ({"count": 2}, "codecov_scope"),
        ({"value": True}, "codecov_invalid"),
        ({"value": 101}, "codecov_invalid"),
        ({"value": -1}, "codecov_invalid"),
        ({"metadata": {"config_sha": "new"}}, "incomparable_reports"),
        ({"files": ["b.py"]}, "incomparable_reports"),
        ({"load": {"flags": ["unit"]}}, "incomparable_reports"),
    ],
)
def test_exclude_unconfirmed_pair(params, reason):
    after = report(AFTER, **params)
    assert compare(report(), after, CUTOFF, REPO) == reason
    if reason != "incomparable_reports":
        assert after.coverage_percent is None


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (200, "codecov_invalid"),
        (202, "codecov_pending"),
        (302, "codecov_invalid"),
        (401, "codecov_access"),
        (403, "codecov_access"),
        (404, "codecov_missing"),
        (429, "codecov_quota"),
        (503, "codecov_temporary"),
        (None, "codecov_temporary"),
    ],
)
def test_http_error_is_bounded_and_sanitized(status, code, caplog, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "github-only")
    monkeypatch.setenv("CODECOV_TOKEN", TOKEN)

    def handler(request):
        assert request.headers.get("authorization") == "Bearer " + TOKEN
        assert request.url.host == "api.codecov.io" and TOKEN not in str(request.url)
        if not status:
            raise httpx.ReadTimeout(TOKEN)
        headers = {"Location": "https://other.invalid/" + TOKEN}
        if status == 429:
            headers["Retry-After"] = "27"
        return httpx.Response(status, headers=headers, text=TOKEN)

    with CodecovClient(
        transport=httpx.MockTransport(handler), clock=lambda: NOW
    ) as client:
        row = client.report(REPO, AFTER)
        with pytest.raises(ValueError):
            client.report("https://other.invalid/project", AFTER)
        with pytest.raises(ValueError):
            client.report(REPO, "../invalid")
    assert row.reason_code == code and row.coverage_percent is None
    assert TOKEN not in repr(row) + caplog.text
    if status == 429:
        assert row.raw_payload["retry_at"] == (NOW + timedelta(seconds=27)).isoformat()


class Commits:
    def __init__(self, parents, associated=True):
        self.parents = parents
        self.associated = associated

    def commit_parents(self, repo, commit):
        return self.parents[commit]

    def introduced_by(self, repo, commit, number, after):
        assert (repo, commit, number, after) == (REPO, MIDDLE, 17, AFTER)
        return self.associated


ITEM = Integration(17, AFTER, BASE, HEAD, (OLD, HEAD), AFTER, CUTOFF.isoformat(), 1)


@pytest.mark.parametrize(
    ("item", "graph", "expected", "method"),
    [
        (ITEM, {AFTER: [BEFORE, HEAD]}, BEFORE, "merge"),
        (ITEM, {AFTER: [BASE]}, BASE, "squash"),
        (replace(ITEM, commits=(HEAD,)), {AFTER: [BEFORE]}, BEFORE, "single"),
        (ITEM, {AFTER: [MIDDLE], MIDDLE: [BASE]}, BASE, "rebase"),
        (ITEM, {AFTER: [MIDDLE], MIDDLE: [BEFORE]}, None, "unknown"),
        (ITEM, {AFTER: [BASE, OLD]}, None, "unknown"),
        (replace(ITEM, after=None, event_id=None), {}, None, "unknown"),
        (replace(ITEM, event_sha=OLD), {}, None, "unknown"),
        (replace(ITEM, commits=()), {AFTER: [BASE]}, None, "unknown"),
    ],
)
def test_integration_boundaries(item, graph, expected, method):
    before, proof = resolve(Commits(graph), REPO, item)
    assert (before, proof["method"]) == (expected, method)
    if method == "rebase":
        assert proof["chain"] == [AFTER, MIDDLE]


def test_rebase_with_no_pr_association():
    assert resolve(Commits({AFTER: [MIDDLE]}, False), REPO, ITEM)[0] is None


def test_resume_multi_commit_rebase_at_last_verified_parent():
    # The first hop is already durable. The second worker needs only OLD.
    item = replace(ITEM, commits=(OLD, MIDDLE, HEAD))
    cursors = []
    graph = {AFTER: [MIDDLE], MIDDLE: [OLD], OLD: [BASE]}
    assert resolve(Commits(graph), REPO, item, save_cursor=cursors.append)[0] == BASE
    assert len(cursors) == 2 and cursors[-1]["next"] == OLD
    before, proof = resolve(Commits({OLD: [BASE]}), REPO, item, cursor=cursors[-1])
    assert before == BASE and proof["chain"] == [AFTER, MIDDLE, OLD]


def test_paginated_uploads_only_call_the_trusted_source():
    visited = []

    def handler(request):
        assert request.url.host == "api.codecov.io"
        assert request.headers["authorization"] == "Bearer " + TOKEN
        if request.url.path.endswith("/uploads/"):
            page = int(request.url.params["page"])
            visited.append(page)
            row = {
                "state": "processed",
                "flags": [],
                "upload_type": "uploaded",
                "updated_at": (CUTOFF + timedelta(seconds=page)).isoformat(),
            }
            return httpx.Response(
                200,
                json={
                    "results": [row],
                    "next": "https://other.invalid/" if page == 1 else None,
                },
            )
        totals = {"coverage": 96.95, "files": 1, "sessions": 2}
        return httpx.Response(
            200,
            json={
                "commitid": AFTER,
                "totals": totals,
                "state": "complete",
                "files": ["a.py"],
            },
        )

    with CodecovClient(
        token=TOKEN, clock=lambda: NOW, transport=httpx.MockTransport(handler)
    ) as client:
        result = client.report(REPO, AFTER)
    assert result.report_at == CUTOFF + timedelta(seconds=2)
    assert visited == [1, 2]
