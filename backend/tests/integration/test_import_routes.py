"""Imports are isolated by a random browser cookie, including before the first PR."""

import os
import re
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.db.connection import get_engine
from app.db.models import ImportJob, ImportSecret
from app.integrations.github import GitHubClient, utc_now
from app.integrations.github_demo import DEMO_TOKEN
from app.integrations.github_errors import GitHubError
from app.main import app
from app.routes import imports
from app.services import github_credentials as vault
from app.services.calculations import CalculationService
from app.services.imports import Imports
from app.services.snapshots import SnapshotService


@pytest.fixture
def web(database, monkeypatch, tmp_path):
    monkeypatch.setenv("REVIEW_GITHUB_DEMO", "1")
    monkeypatch.setenv("REVIEW_SECRET_DIR", str(tmp_path / "vault"))
    app.dependency_overrides[get_engine] = lambda: database
    try:
        with TestClient(app) as client:
            yield client
    finally:
        del app.dependency_overrides[get_engine]


def form(web, db):
    page = web.get("/calculations/new?source=github")
    assert page.status_code == 200
    key = re.search(r'name="draft_id" value="([^"]+)"', page.text)[1]
    return {
        "draft_id": key,
        "repository": "demo/review",
        "branch": "main",
        "period_from": "2026-01-01",
        "period_to": "2026-01-10",
        "cutoff": "2026-01-11T00:00",
        "profile_version_id": str(CalculationService(db).default_profile_version_id()),
    }


def launch(web, fields):
    response = web.post("/imports", data=fields, follow_redirects=False)
    assert response.status_code == 303, response.text[:300]
    return response.headers["location"]


def test_browser_resume_replay_and_privacy(database, web, caplog, monkeypatch):
    fields = form(web, database)
    job_id = UUID(fields["draft_id"])
    info = web.post("/imports", data=fields | {"action": "verify", "branch": ""})
    assert "Подключено" in info.text and 'value="main"' in info.text
    invalid = web.post("/imports", data=fields | {"branch": "missing"})
    assert "Ветка недоступна" in invalid.text and fields["period_from"] in invalid.text
    url = launch(web, fields)
    assert url == launch(web, fields)
    assert 'hx-trigger="every 1s"' in web.get(url).text
    jobs = Imports(database)
    assert jobs.work_once()
    page = web.get(url)
    assert "3 из 10 PR" in page.text and "Страница 2" in page.text
    assert "hx-trigger" not in page.text and DEMO_TOKEN not in page.text
    endpoint = url + "/token"
    with TestClient(app) as other:
        assert other.get(url).status_code == 404
        other.get("/calculations/new?source=github")
        assert (
            other.post(
                endpoint, json={"action": "save", "token": DEMO_TOKEN}
            ).status_code
            == 403
        )
        assert other.post(url + "/resume").status_code == 404
    bad = web.post(endpoint, json={"action": "check", "token": "fakeExpiredKey"})
    assert (
        bad.status_code == 400
        and "недействителен" in bad.text
        and "fakeExpiredKey" not in bad.text
    )
    checked = web.post(endpoint, json={"action": "check", "token": DEMO_TOKEN})
    assert "5000" in checked.text and DEMO_TOKEN not in checked.text
    assert web.post(endpoint, json={"action": "save"}).json()["saved"]
    assert DEMO_TOKEN not in url + web.get(url).text + caplog.text
    with jobs.sessions() as s:
        job = s.scalar(select(ImportJob).where(ImportJob.public_id == job_id))
        sid = job.snapshot_id
        encrypted = s.get(ImportSecret, (job_id, False))
        assert encrypted and DEMO_TOKEN.encode() not in encrypted.ciphertext
        assert s.get(ImportSecret, (job_id, True)) is None
        with pytest.raises(GitHubError):
            vault.read(s, job_id, "other", utc_now())
        with pytest.raises(GitHubError):
            vault.read(s, uuid4(), job.owner_hash, utc_now())
        for table in (
            "import_jobs",
            "snapshot_sources",
            "pr_sources",
            "snapshot_prs",
            "pr_events",
            "snapshot_actors",
            "snapshots",
        ):
            assert DEMO_TOKEN not in str(
                s.execute(text(f"SELECT to_jsonb(t) FROM {table} AS t")).all()
            )
    for _ in range(2):
        assert web.post(url + "/resume", follow_redirects=False).status_code == 303
    requests = []
    original = GitHubClient.page

    def track(self, repo, source, number, page):
        requests.append((source, number, page))
        return original(self, repo, source, number, page)

    monkeypatch.setattr(GitHubClient, "page", track)
    jobs.work_once()
    assert requests[0] == ("issue_comments", 4, 2) and all(
        n >= 4 for _, n, _ in requests
    )
    result = web.get(url, headers={"HX-Request": "true"}).headers["HX-Redirect"]
    assert web.get(url, follow_redirects=False).headers["location"] == result
    original_run = web.get(result)
    assert (
        "Индекс зрелости" in original_run.text and DEMO_TOKEN not in original_run.text
    )
    assert not jobs.work_once()
    with jobs.sessions() as s:
        assert s.get(ImportSecret, (job_id, False)) is None
        assert DEMO_TOKEN not in str(
            s.execute(text("SELECT to_jsonb(t) FROM pr_events AS t")).all()
        )
    service = CalculationService(database)
    run = service.get(int(result.rsplit("/", 1)[1]))
    assert len(run.metrics) == 12 and run.metric.raw_value == 1200
    policy = run.maturity["policy"]
    again = {
        "snapshot_id": sid,
        "profile_version_id": run.profile.id,
        "edit_profile": run.profile.id,
    }
    again.update({"w_" + g: v for g, v in policy["groups"].items()})
    for code, rule in policy["metrics"].items():
        again.update({f"{code}_{k}": v for k, v in rule.items()})
        again[code + "_partial"] = "yes" if rule["partial"] else "no"
    again["FRT_T"] = "0"
    monkeypatch.setattr(
        GitHubClient, "_get", lambda *a, **kw: pytest.fail("Unexpected network request")
    )
    second = web.post("/calculations", data=again, follow_redirects=False)
    later = service.get(int(second.headers["location"].rsplit("/", 1)[1]))
    assert later.run.id != run.run.id and later.profile.id != run.profile.id
    assert (
        later.snapshot.id == run.snapshot.id == sid and later.metric.raw_value == 1200
    )
    assert service.get(run.run.id).maturity == run.maturity


def test_exhausted_replacement_and_revocation(web, database, monkeypatch):
    fields = form(web, database)
    url = launch(web, fields)

    class Clock:
        now = utc_now()

        def __call__(self):
            return self.now

    clock = Clock()
    jobs = Imports(database, clock=clock)
    monkeypatch.setattr(imports, "Imports", lambda engine: jobs)
    assert jobs.work_once()
    limit = clock() + timedelta(minutes=30)
    with monkeypatch.context() as patch:
        patch.setattr(GitHubClient, "quota", lambda _: (0, limit))
        assert web.post(
            url + "/token", json={"action": "save", "token": DEMO_TOKEN}
        ).json()["waiting"]
    assert "3 из 10 PR" in web.post(url + "/resume").text
    assert jobs.claim() is None
    clock.now = limit
    web.post(url + "/resume")
    with monkeypatch.context() as patch:

        def expired(*args, **kwargs):
            raise GitHubError(
                "unauthorized", "issue_comments", status=401, number=4, page=2
            )

        patch.setattr(GitHubClient, "page", expired)
        assert jobs.work_once()
    page = web.get(url)
    assert "отозван" in page.text and "Страница 2" in page.text
    assert web.post(
        url + "/token", json={"action": "save", "token": DEMO_TOKEN}
    ).json()["saved"]
    web.post(url + "/resume")
    jobs.work_once()
    assert "Индекс зрелости" in web.get(url).text


def test_personal_start_empty_selection_and_calculation_retry(
    web, database, monkeypatch
):
    fields = form(web, database)
    id = fields["draft_id"]
    assert (
        web.post(
            f"/imports/{id}/token", json={"action": "save", "token": DEMO_TOKEN}
        ).status_code
        == 200
    )
    url = launch(web, fields | {"mode": "personal", "branch": "release"})
    jobs = Imports(database)
    with monkeypatch.context() as patch:

        def fail(*args, **kwargs):
            raise ValueError("private diagnostic")

        patch.setattr(CalculationService, "run_all", fail)
        assert jobs.work_once()
    failed = web.get(url)
    assert "Повторить расчёт" in failed.text and "private diagnostic" not in failed.text
    with jobs.sessions() as s:
        job = s.scalar(select(ImportJob).where(ImportJob.public_id == UUID(id)))
        assert SnapshotService(database).get(job.snapshot_id).prs == {}
    monkeypatch.setattr(
        GitHubClient, "_get", lambda *a, **kw: pytest.fail("Unexpected network request")
    )
    web.post(url + "/resume")
    jobs.work_once()
    assert "В выборке нет PR" in web.get(url).text


@pytest.mark.skipif(
    os.getenv("RUN_GITHUB_LIVE") != "1", reason="Opt-in public API check"
)
def test_live_public_project(web, database, monkeypatch):
    monkeypatch.delenv("REVIEW_GITHUB_DEMO")
    fields = form(web, database)
    url = launch(
        web,
        fields
        | {
            "repository": "pallets/itsdangerous",
            "period_from": "2026-07-02",
            "period_to": "2026-07-04",
            "cutoff": "2026-07-07T23:59:59",
            "mode": "anonymous",
        },
    )
    jobs = Imports(database)
    assert jobs.work_once()
    with jobs.sessions() as s:
        job = s.scalar(
            select(ImportJob).where(ImportJob.public_id == UUID(fields["draft_id"]))
        )
        assert job.status == "succeeded", (job.status, job.stage, job.last_error_code)
    history = SnapshotService(database).get(job.snapshot_id)
    metrics = CalculationService(database).get(job.run_id).metrics
    print(
        "LIVE pallets/itsdangerous main",
        job.snapshot_id,
        job.run_id,
        sorted(history.prs),
        sum(len(p.events) for p in history.prs.values()),
        "events",
        len(metrics),
        "metrics",
        {k: v.status for k, v in history.sources.items()},
    )
    assert len(metrics) == 12 and "Индекс зрелости" in web.get(url).text


def test_retry_delay_and_skipped_source(web, database, monkeypatch):
    fields = form(web, database)
    # A single PR keeps the simulation independent of the demo quota on PR 4.
    url = launch(web, fields | {"period_to": "2026-01-01"})
    now = utc_now()
    jobs = Imports(database, clock=lambda: now)
    monkeypatch.setattr(imports, "Imports", lambda engine: jobs)
    original = GitHubClient.page
    blocked = ["timeout", "secondary_limit", "forbidden"]

    def read(self, repo, source, number, page):
        if source == "issue_comments":
            code = blocked.pop(0)
            raise GitHubError(
                code,
                source,
                number=number,
                page=page,
                retry_at=now + timedelta(seconds=40)
                if code == "secondary_limit"
                else None,
            )
        return original(self, repo, source, number, page)

    monkeypatch.setattr(GitHubClient, "page", read)
    assert jobs.work_once()
    assert "не ответил вовремя" in web.post(url + "/resume").text
    assert jobs.claim() is None
    now += timedelta(seconds=15)
    web.post(url + "/resume")
    assert jobs.work_once()
    saved = web.post(url + "/token", json={"action": "save", "token": DEMO_TOKEN})
    assert saved.json()["waiting"]
    assert "ограничил частоту" in web.post(url + "/resume").text
    assert jobs.claim() is None
    now += timedelta(seconds=40)
    web.post(url + "/resume")
    assert jobs.work_once()
    denied = web.get(url)
    assert "отказал в доступе" in denied.text and "Пропустить источник" in denied.text
    web.post(url + "/resume", data={"action": "skip"})
    assert jobs.work_once()
    result = web.get(url)
    assert "Индекс зрелости" in result.text and "отказал в доступе" in result.text
    with jobs.sessions() as session:
        job = session.scalar(
            select(ImportJob).where(ImportJob.public_id == UUID(fields["draft_id"]))
        )
        history = SnapshotService(database).get(job.snapshot_id)
        comments = history.prs[1].sources["issue_comments"]
        assert (comments.status, comments.reason_code) == ("unavailable", "forbidden")


def test_invalid_profile_keeps_selection_before_job_creation(web, database):
    fields = form(web, database)
    response = web.post(
        "/imports",
        data=fields
        | {
            "edit_profile": fields["profile_version_id"],
            "w_S": "-1",
        },
    )
    assert response.status_code == 422
    assert 'value="-1"' in response.text and fields["period_from"] in response.text
    assert "Исправьте отмеченные поля" in response.text
    with Imports(database).sessions() as session:
        assert (
            session.scalar(
                select(ImportJob.id).where(
                    ImportJob.public_id == UUID(fields["draft_id"])
                )
            )
            is None
        )
