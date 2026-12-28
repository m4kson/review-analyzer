"""One real PostgreSQL database per module, no external traffic."""

from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
from uuid import UUID

import httpx
from sqlalchemy import select

from app.db.models import CoverageReport, ImportJob
from app.integrations.codecov import CodecovClient
from app.integrations.github import GitHubClient, utc_now
from app.integrations.github_demo import COVERAGE_REPO
from app.services.calculations import CalculationService
from app.services.imports import LEASE, Imports
from app.services.snapshots import SnapshotService
from tests.fixtures.imports import form, launch


def read_job(jobs, fields):
    with jobs.sessions() as session:
        return session.scalar(
            select(ImportJob).where(ImportJob.public_id == UUID(fields["draft_id"]))
        )


def test_resume_pair_offline_recalculation_and_panel(database, web, monkeypatch):
    now = utc_now()
    fields = form(web, database) | {"repository": COVERAGE_REPO, "codecov": "1"}
    verified = web.post("/imports", data=fields | {"action": "verify"})
    assert 'name="codecov" value="1" checked' in verified.text
    url = launch(web, fields)
    jobs = Imports(database, clock=lambda: now)
    job = read_job(jobs, fields)
    sid = job.snapshot_id
    claim = jobs.claim()
    for _ in range(90):
        assert jobs.step(claim)
        with jobs.sessions() as s:
            saved = s.scalar(
                select(CoverageReport).where(CoverageReport.snapshot_id == sid)
            )
            if saved:
                break
    assert saved and saved.coverage_percent == 80
    assert "Пар обработано 0 из 4" in web.get(url).text
    assert not jobs.claim()
    now += LEASE + timedelta(seconds=1)
    assert Imports(database, clock=lambda: now).work_once()
    job = read_job(jobs, fields)
    assert job.status == "succeeded", job.last_error_code
    history = SnapshotService(database).get(sid)
    assert (
        history.snapshot.codecov_requested
        and history.snapshot.selection_rule["codecov_requested"]
    )
    source = history.sources["codecov"]
    assert (source.status, source.collected_count, source.expected_count) == (
        "partial",
        3,
        4,
    )
    assert source.source_details["valid_reports"] == 7
    assert len(history.reports) == len({r.sha for r in history.reports.values()}) == 8
    assert history.prs[1].coverage_pair.before_report_id == saved.id
    assert history.prs[4].coverage_pair.reason_code == "codecov_missing"
    for item in history.prs.values():
        pair = item.coverage_pair
        assert history.reports[pair.after_report_id].sha == pair.after_sha
        assert any(
            e.id == pair.merge_event_id and e.event_kind == "merged"
            for e in item.events
        )
    service = CalculationService(database)
    run = service.get(job.run_id)
    metric = run.metrics["TCI"]
    assert (metric.coverage_used, metric.coverage_total, metric.raw_value) == (
        3,
        4,
        Decimal(1) / 3,
    )
    assert metric.admitted and metric.score == 1
    assert run.maturity["groups"]["C"]["status"] == "insufficient"
    assert Fraction(run.maturity["groups"]["C"]["k"]) == Fraction(1, 2)
    assert [i.observation.observed_value for i in run.observations["TCI"]] == [
        2,
        -1,
        0,
        None,
    ]

    def offline(*args, **kwargs):
        raise AssertionError("Unexpected network access")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", offline)
    monkeypatch.setattr(CodecovClient, "report", offline)
    monkeypatch.setattr(GitHubClient, "_get", offline)
    again = service.get(service.run_all(sid, job.profile_version_id))
    assert again.run.id != run.run.id
    assert again.metrics["TCI"].raw_value == metric.raw_value
    assert again.maturity == run.maturity
    assert [i.observation.reason_code for i in again.observations["TCI"]] == [
        i.observation.reason_code for i in run.observations["TCI"]
    ]
    result = web.get(url)
    assert "3 из 4 пар отчётов" in result.text
    prefix = f"/calculations/{job.run_id}"
    panel = web.get(prefix + "/metrics/tci", headers={"HX-Request": "true"})
    assert (
        "косвенное подтверждение" in panel.text
        and "Отчёт Codecov отсутствует" in panel.text
    )
    assert "+2 п. п." in panel.text and "0 п. п." in panel.text
    assert "https://app.codecov.io" not in panel.text
    link = f"{prefix}/snapshots/{sid}/prs/1?metric=tci"
    assert link in panel.text and saved.sha in panel.text
    pr = web.get(link, headers={"HX-Request": "true"})
    assert "Назад к TCI" in pr.text and "основание TCI" in pr.text
    assert (
        web.get(
            link.replace(f"/snapshots/{sid}/", f"/snapshots/{sid + 1}/")
        ).status_code
        == 404
    )


def test_zero_and_not_requested(database, web, monkeypatch):
    service = CalculationService(database)
    jobs = Imports(database)

    def single(enabled):
        fields = form(web, database) | {
            "repository": COVERAGE_REPO,
            "period_from": "2026-01-03",
            "period_to": "2026-01-03",
        }
        if enabled:
            fields["codecov"] = "1"
        launch(web, fields)
        assert jobs.work_once()
        job = read_job(jobs, fields)
        assert job.status == "succeeded"
        return service.get(job.run_id)

    zero = single(True)
    assert zero.metrics["TCI"].raw_value == 0 and zero.metrics["TCI"].score == 1

    def forbidden(*args, **kwargs):
        raise AssertionError("Codecov disabled")

    monkeypatch.setattr(CodecovClient, "report", forbidden)
    missing = single(False)
    assert missing.metrics["TCI"].raw_value is None
    assert missing.metrics["TCI"].raw_reason == "codecov_not_requested"
    assert missing.maturity["groups"]["C"]["status"] == "empty"
    weight = Fraction(zero.maturity["rows"]["TCI"]["mi_weight"])
    a, b = zero.maturity["model"], missing.maturity["model"]
    assert (
        Fraction(a["k"]) - Fraction(b["k"])
        == weight
        == Fraction(b["width"]) - Fraction(a["width"])
    )
    history = SnapshotService(database).get(missing.snapshot.id)
    assert not history.reports and history.sources["codecov"].status == "not_requested"
    assert (
        "Источник не запрашивался"
        in web.get(f"/calculations/{missing.run.id}/metrics/tci").text
    )


def test_quota_only_delays_codecov(database, web):
    now = utc_now()
    calls = []

    def limited(request):
        calls.append(request.url)
        return httpx.Response(429, headers={"Retry-After": "10"})

    def factory(*, demo, clock):
        return CodecovClient(
            token="", clock=clock, transport=httpx.MockTransport(limited)
        )

    jobs = Imports(database, clock=lambda: now, coverage_factory=factory)
    fields = form(web, database) | {
        "repository": COVERAGE_REPO,
        "codecov": "1",
        "period_to": "2026-01-01",
    }
    url = launch(web, fields)
    for _ in range(2):
        assert jobs.work_once()
        job = read_job(jobs, fields)
        assert job.retry_after_at == now + timedelta(seconds=10)
        assert not jobs.claim()
        assert "Исчерпана квота Codecov" in web.get(url).text
        now += timedelta(seconds=11)
    assert jobs.work_once()
    job = read_job(jobs, fields)
    assert job.status == "succeeded" and len(calls) == 3
    run = CalculationService(database).get(job.run_id)
    assert run.metrics["TCI"].raw_reason == "codecov_quota"
    assert run.metrics["RCT"].raw_value == 7200


def test_same_sha_reuses_report(database, web, monkeypatch):
    original = GitHubClient.commit_parents

    def parents(self, repo, commit):
        if commit == f"{4:040x}":
            return [f"{2:040x}", "b" * 40]
        return original(self, repo, commit)

    monkeypatch.setattr(GitHubClient, "commit_parents", parents)
    fields = form(web, database) | {
        "repository": COVERAGE_REPO,
        "codecov": "1",
        "period_to": "2026-01-02",
    }
    launch(web, fields)
    jobs = Imports(database)
    assert jobs.work_once()
    history = SnapshotService(database).get(read_job(jobs, fields).snapshot_id)
    assert len(history.reports) == 3
    assert (
        history.prs[1].coverage_pair.after_report_id
        == history.prs[2].coverage_pair.before_report_id
    )
