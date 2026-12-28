"""Opt-in public API check, scoped to one explicitly requested PR."""

import os
from datetime import UTC, date, datetime
from uuid import uuid4

import pytest

from app.integrations.codecov import CodecovClient
from app.integrations.github import GitHubClient, Pages
from app.integrations.github_errors import GitHubError
from app.services.calculations import CalculationService
from app.services.coverage_pairs import Integration, compare, resolve
from app.services.imports import Imports, owned
from app.services.selection import Selection
from app.views import tci_context

BEFORE = "4933d9223ffb3e9c1f11a4a2623be5d32672e071"
AFTER = "ec87085035996b718af8dc680caa461f0e49b854"


@pytest.mark.skipif(os.getenv("RUN_CODECOV_LIVE") != "1", reason="Public API check")
def test_pytest_13263():
    repo = "pytest-dev/pytest"
    cutoff = datetime(2025, 4, 1, tzinfo=UTC)
    with GitHubClient(token="") as git:
        p = git.pull(repo, 13263)
        commits = git.history(repo, 13263, "commits")
        assert not commits.error and len(commits.items) == p["commits"]
        merged = [
            e
            for e in git.history(repo, 13263, "timeline").items
            if e.get("event") == "merged"
        ]
        assert len(merged) == 1 and merged[0]["created_at"] == p["merged_at"]
        request = Integration(
            13263,
            p.get("merge_commit_sha") or merged[0]["commit_id"],
            p["base"]["sha"],
            p["head"]["sha"],
            tuple(c["sha"] for c in commits.items),
            merged[0].get("commit_id"),
            p["merged_at"],
            merged[0]["id"],
        )
        before, proof = resolve(git, repo, request)
    print("LIVE", repo, 13263, proof)
    assert (before, request.after) == (BEFORE, AFTER)
    with CodecovClient(token="") as cc:
        reports = [cc.report(repo, commit) for commit in (before, request.after)]
        for row in reports:
            print(
                row.sha,
                row.report_status,
                row.coverage_percent,
                row.report_at,
                row.observed_at,
                row.reason_code,
                row.raw_payload,
            )
    assert not compare(*reports, cutoff, repo)
    assert reports[1].coverage_percent == reports[0].coverage_percent
    print("TCI", reports[1].coverage_percent - reports[0].coverage_percent)


@pytest.mark.skipif(os.getenv("RUN_CODECOV_LIVE") != "1", reason="Public API check")
def test_live_worker_on_one_selected_pr(database):
    """Pin only the listing to #13263. Do not claim a complete period."""
    repo = "pytest-dev/pytest"

    class Pilot(GitHubClient):
        def page(self, repo, source, number=None, page=1):
            if source == "pr_listing":
                return Pages(
                    [self.pull(repo, 13263)], 1, GitHubError("pilot_selection", source)
                )
            return super().page(repo, source, number, page)

    def github(_token, *, clock, **kwargs):
        return Pilot(clock=clock, token="")

    def codecov(*, clock, **kwargs):
        return CodecovClient(clock=clock, token="")

    with Pilot(token="") as git:
        project = git.repository(repo)
    service = CalculationService(database)
    jobs = Imports(database, client_factory=github, coverage_factory=codecov)
    date_created = date(2025, 3, 2)
    selection = Selection(
        branch="main",
        period_from=date_created,
        period_to=date_created,
        cutoff_at=datetime(2025, 4, 1, tzinfo=UTC),
        queue_since=date_created,
    )
    key = uuid4()
    jobs.start(
        key,
        "pilot",
        project,
        selection,
        service.default_profile_version_id(),
        "anonymous",
        codecov=True,
    )
    claim = jobs.claim()
    while jobs.step(claim):
        pass
    with jobs.sessions() as session:
        job = owned(session, key, "pilot")
    assert job.status == "succeeded", job.last_error_code
    result = service.get(job.run_id)
    row = result.metrics["TCI"]
    print(
        "LIVE PostgreSQL",
        result.snapshot.repository_full_name,
        13263,
        row.raw_value,
        row.coverage_used,
        row.raw_reason,
    )
    assert row.coverage_used == 1 and row.raw_value == 0
    pair = tci_context(result)["pairs"][0]
    assert pair["obs"].pr_number == 13263
    assert [side["commit"] for side in pair["sides"]] == [BEFORE, AFTER]
    assert all(side["report_link"] and side["commit_link"] for side in pair["sides"])
