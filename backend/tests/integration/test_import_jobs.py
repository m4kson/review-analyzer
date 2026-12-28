from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from app.db.models import AnalysisRun, ImportSecret, PRSource
from app.integrations.github import utc_now
from app.integrations.github_demo import DEMO_TOKEN, REPO, github_client
from app.services import github_credentials as vault
from app.services.calculations import CalculationService
from app.services.imports import LEASE, Imports, LostLease, owned
from app.services.selection import Selection
from app.services.snapshots import SnapshotService

SELECTION = Selection(
    branch="main",
    period_from=date(2026, 1, 1),
    period_to=date(2026, 1, 10),
    cutoff_at=datetime(2026, 1, 11, tzinfo=UTC),
)


@pytest.fixture
def clock():
    class Clock:
        now = utc_now() - timedelta(days=1)

        def __call__(self):
            return self.now

    return Clock()


@pytest.fixture
def jobs(database, clock, tmp_path, monkeypatch):
    monkeypatch.setenv("REVIEW_SECRET_DIR", str(tmp_path / "vault"))
    return Imports(database, clock=clock)


def start(jobs, *, personal=False, selection=SELECTION):
    key = uuid4()
    with github_client("", demo=True, clock=jobs.clock) as client:
        project = client.repository(REPO)
    if personal:
        with jobs.sessions.begin() as s:
            vault.store(s, key, "owner", DEMO_TOKEN, jobs.clock())
    pid = CalculationService(jobs.engine).default_profile_version_id()
    jobs.start(
        key,
        "owner",
        project,
        selection,
        pid,
        "personal" if personal else "anonymous",
        demo=True,
    )
    return key


def get(jobs, key):
    with jobs.sessions() as s:
        return owned(s, key, "owner")


def fingerprint(snapshot):
    return [
        (n, e.source_kind, e.source_key, e.event_kind, e.occurred_at, e.body)
        for n, p in snapshot.prs.items()
        for e in p.events
    ]


def test_checkpoint_and_double_resume(jobs, clock):
    key = start(jobs)
    snapshots = SnapshotService(jobs.engine)
    assert snapshots.get(get(jobs, key).snapshot_id) is None
    claim = jobs.claim()
    assert jobs.claim() is None
    while get(jobs, key).processed_prs < 3:
        jobs.step(claim)
    jobs.execute(claim)
    job = get(jobs, key)
    assert (job.status, job.stage, job.processed_prs, job.total_prs) == (
        "paused",
        "issue_comments",
        3,
        10,
    )
    assert job.last_error_code == "primary_limit" and job.retry_after_at > clock()
    assert snapshots.get(job.snapshot_id) is None
    with jobs.sessions() as s:
        row = s.get(PRSource, (job.snapshot_id, 4, "issue_comments"))
        assert row.checkpoint["next_page"] == 2 and row.collected_count == 1
    assert not jobs.resume(key, "owner")
    clock.now += timedelta(minutes=11)
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: jobs.resume(key, "owner"), range(2))) == [
            False,
            True,
        ]
    assert jobs.work_once()
    job = get(jobs, key)
    assert job.status == "succeeded", (job.stage, job.last_error_code)
    history = snapshots.get(job.snapshot_id)
    assert len(history.prs) == 10 and len(history.prs[4].events) == 3
    assert CalculationService(jobs.engine).get(job.run_id).metric.raw_value == 1200
    assert not jobs.work_once()
    other = start(jobs, personal=True)
    assert jobs.work_once()
    assert fingerprint(history) == fingerprint(
        snapshots.get(get(jobs, other).snapshot_id)
    )
    with jobs.sessions() as s:
        assert s.get(ImportSecret, (other, False)) is None


def test_reclaim_and_recover_committed_calculation(jobs, clock):
    key = start(jobs, personal=True)
    old = jobs.claim()
    while get(jobs, key).processed_prs < 1:
        jobs.step(old)
    clock.now += LEASE + timedelta(seconds=1)
    new = jobs.claim()
    assert new.token != old.token and get(jobs, key).processed_prs == 1
    with pytest.raises(LostLease):
        jobs.step(old)
    while get(jobs, key).stage != "calculate":
        jobs.step(new)
    job = get(jobs, key)
    service = CalculationService(jobs.engine)
    run_id = service.run_all(job.snapshot_id, job.profile_version_id, request_key=key)
    clock.now += LEASE + timedelta(seconds=1)
    assert jobs.work_once() and get(jobs, key).run_id == run_id
    with jobs.sessions() as s:
        assert (
            s.scalar(
                select(func.count())
                .select_from(AnalysisRun)
                .where(AnalysisRun.snapshot_id == job.snapshot_id)
            )
            == 1
        )


def test_missing_secret_keeps_progress(jobs, clock):
    key = start(jobs, personal=True)
    claim = jobs.claim()
    while get(jobs, key).processed_prs < 1:
        jobs.step(claim)
    clock.now += vault.TTL + timedelta(seconds=1)
    assert jobs.work_once()
    job = get(jobs, key)
    assert (job.status, job.processed_prs, job.last_error_code) == (
        "paused",
        1,
        "missing_token",
    )
    assert not jobs.resume(key, "owner")
    assert SnapshotService(jobs.engine).get(job.snapshot_id) is None


def test_listing_changes_during_restart(jobs, clock):
    from app.integrations.github import Pages
    from app.services.import_steps import operation, record
    from tests.fixtures.github import card

    def demo_card(n):
        return card(n) | {"id": 100 + n, "created_at": f"2026-01-{n:02d}T10:00:00Z"}

    key = start(jobs, personal=True)
    first = jobs.claim()
    with jobs.sessions.begin() as s:
        job, snapshot = jobs._lock(s, first)
        record(
            s,
            job,
            snapshot,
            operation(s, job),
            Pages([demo_card(10)], 1, bounded=True),
            False,
            clock(),
        )
    clock.now += LEASE + timedelta(seconds=2)
    new = jobs.claim()
    request = []
    original = jobs.client_factory

    def changed(*args, **kwargs):
        client = original(*args, **kwargs)
        page = client.page

        def read(repo, source, number, index):
            if source == "pr_listing":
                request.append(index)
                return Pages(
                    [demo_card(9)] if index == 1 else [demo_card(10), demo_card(9)],
                    1,
                    bounded=index == 1,
                )
            return page(repo, source, number, index)

        client.page = read
        return client

    jobs.client_factory = changed
    jobs.execute(new)
    assert request == [1, 2]
    snapshot = SnapshotService(jobs.engine).get(get(jobs, key).snapshot_id)
    assert list(snapshot.prs) == [9, 10]
    assert snapshot.sources["pr_listing"].reason_code == "pagination_changed"
    assert snapshot.sources["queue_history"].status == "partial"
