"""PostgreSQL job ownership, fenced transitions and recoverable publication."""

from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import Text, null, select
from sqlalchemy.orm import sessionmaker

from app.db.models import ImportJob, ProfileVersion, PRSource, Snapshot, SnapshotSource
from app.integrations.github import utc_now
from app.integrations.github_demo import github_client
from app.integrations.github_errors import GitHubError
from app.services import coverage_import
from app.services import github_credentials as vault
from app.services import import_steps as steps
from app.services.calculations import CalculationService
from app.services.metrics.frt import Rules
from app.services.profiles import edited, publish, validate
from app.services.snapshots import SnapshotService

LEASE = timedelta(seconds=120)
PAUSABLE = {
    "primary_limit",
    "secondary_limit",
    "unauthorized",
    "forbidden",
    "missing_token",
    "network_error",
    "server_error",
    "timeout",
}


class LostLease(Exception):
    pass


@dataclass(frozen=True)
class Claim:
    job_id: int
    token: UUID


def owned(session, public_id, owner, *, lock=False):
    query = select(ImportJob).where(ImportJob.public_id == public_id)
    row = session.scalar(query.with_for_update() if lock else query)
    if row and row.owner_hash != owner:
        raise PermissionError
    return row


def issues(session, sid):
    out = []
    for model in (SnapshotSource, PRSource):
        number = PRSource.pr_number if model is PRSource else null()
        # Poll only the summary, never the temporary payload of an unfinished PR.
        statement = (
            select(number, model.source_kind, model.reason_code)
            .where(
                model.snapshot_id == sid,
                model.status.cast(Text).in_(
                    ("partial", "unavailable", "error", "unknown")
                ),
            )
            .order_by(model.source_kind)
        )
        if model is PRSource:
            statement = statement.order_by(PRSource.pr_number)
        out.extend(session.execute(statement).all())
    return out


class Imports:
    def __init__(
        self,
        engine,
        *,
        clock=utc_now,
        client_factory=github_client,
        coverage_factory=coverage_import.coverage_client,
    ):
        self.engine = engine
        self.sessions = sessionmaker(engine, expire_on_commit=False)
        self.clock = clock
        self.client_factory = client_factory
        self.coverage_factory = coverage_factory

    def start(
        self,
        public_id,
        owner,
        project,
        selection,
        profile_id,
        mode,
        *,
        fields=None,
        demo=False,
        codecov=False,
    ):
        now = self.clock()
        if selection.cutoff_at > now:
            raise ValueError("Срез не может находиться в будущем.")
        with self.sessions.begin() as s:
            if previous := owned(s, public_id, owner, lock=True):
                return previous.public_id
            if mode == "personal":
                vault.read(s, public_id, owner, now)
            profile = s.get(ProfileVersion, profile_id)
            if (
                not profile
                or profile.status != "published"
                or profile.origin == "educational"
                or "scoring" not in profile.rules
            ):
                raise ValueError("Выберите опубликованный профиль.")
            Rules.from_profile(profile)
            config = profile.rules["scoring"]
            validate(config)
            if fields is not None:
                profile = publish(s, profile, edited(config, fields))
            snapshot = SnapshotService.begin(
                s, steps.initial(project, selection, now, demo, codecov=codecov)
            )
            s.add(
                SnapshotSource(
                    snapshot_id=snapshot.id,
                    source_kind="pr_listing",
                    status="pending",
                    checkpoint={"next_page": 1},
                    source_details={},
                )
            )
            s.add(
                ImportJob(
                    public_id=public_id,
                    owner_hash=owner,
                    profile_version_id=profile.id,
                    snapshot_id=snapshot.id,
                    status="queued",
                    stage="pr_listing",
                    connection_mode=mode,
                )
            )
        return public_id

    def claim(self):
        now = self.clock()
        with self.sessions.begin() as s:
            vault.purge(s, now)
            job = s.scalar(
                select(ImportJob)
                .where(
                    (
                        (ImportJob.status == "queued")
                        & (
                            ImportJob.retry_after_at.is_(None)
                            | (ImportJob.retry_after_at <= now)
                        )
                    )
                    | ((ImportJob.status == "running") & (ImportJob.lease_until <= now))
                )
                .order_by(ImportJob.created_at, ImportJob.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if job is None:
                return None
            job.processed_prs = steps.progress(s, job)
            if job.retry_after_at is not None:
                job.retry_after_at = job.last_error_code = None
            job.status = "running"
            job.attempt_count += 1
            job.lease_token = uuid4()
            job.lease_until = now + LEASE
            return Claim(job.id, job.lease_token)

    def _lock(self, s, claim):
        job = s.get(ImportJob, claim.job_id, with_for_update=True)
        if (
            not job
            or job.status != "running"
            or job.lease_token != claim.token
            or job.lease_until <= self.clock()
        ):
            raise LostLease
        snapshot = s.get(Snapshot, job.snapshot_id, with_for_update=True)
        if snapshot.status != ("ready" if job.stage == "calculate" else "building"):
            raise LostLease
        job.lease_until = self.clock() + LEASE
        return job, snapshot

    def resume(self, public_id, owner, *, skip=False):
        with self.sessions.begin() as s:
            job = owned(s, public_id, owner, lock=True)
            if not job:
                raise PermissionError
            if job.status != "paused" and not (
                job.status == "failed" and job.stage == "calculate"
            ):
                return False
            if job.retry_after_at and self.clock() < job.retry_after_at:
                return False
            if job.last_error_code in ("missing_token", "unauthorized"):
                return False
            if skip and (
                job.last_error_code != "forbidden" or job.stage not in steps.SOURCES
            ):
                return False
            job.status = "queued"
            job.retry_after_at = job.finished_at = None
            job.last_error_code = "skip_forbidden" if skip else None
            return True

    def _finish(self, s, job, status, code=None):
        job.status = status
        job.lease_until = job.lease_token = None
        job.last_error_code = code
        if status != "paused":
            job.finished_at = self.clock()
            vault.clear(s, job.public_id)

    def _stop(self, claim, exc):
        with self.sessions.begin() as s:
            job, snapshot = self._lock(s, claim)
            code = "calculation_failed" if job.stage == "calculate" else "import_failed"
            if isinstance(exc, GitHubError):
                code = exc.code
                if code in PAUSABLE:
                    job.retry_after_at = exc.retry_at
                    if (
                        code in ("timeout", "network_error", "server_error")
                        and not exc.retry_at
                    ):
                        job.retry_after_at = self.clock() + timedelta(seconds=15)
                    if code in ("unauthorized", "missing_token"):
                        vault.clear(s, job.public_id)
                    self._finish(s, job, "paused", code)
                    return
            self._finish(s, job, "failed", code)
            if snapshot.status == "building":
                snapshot.status = "failed"

    def step(self, claim):
        """One network page, one PR publication, or one terminal operation."""
        with self.sessions.begin() as s:
            job, snapshot = self._lock(s, claim)
            if job.stage == "publish":
                if snapshot.codecov_requested and not s.get(
                    SnapshotSource, (snapshot.id, "codecov")
                ):
                    coverage_import.begin(s, job, snapshot)
                    return True
                steps.finalize(s, job, snapshot, self.clock())
                vault.clear(s, job.public_id)
                return True
            if job.stage not in ("calculate", "codecov"):
                op = steps.operation(s, job)
                if job.stage == "save_pr":
                    steps.save_pr(s, job, snapshot, op.number, self.clock())
                    return True
                token = vault.credential(
                    s, job.public_id, job.owner_hash, job.connection_mode, self.clock()
                )
                skip = job.last_error_code == "skip_forbidden"
                resumed = op.attempt != job.attempt_count
        if job.stage == "codecov":
            return coverage_import.step(self, claim)
        if job.stage == "calculate":
            # The unique key also covers a crash between these two commits.
            run_id = CalculationService(self.engine).run_all(
                job.snapshot_id, job.profile_version_id, request_key=job.public_id
            )
            with self.sessions.begin() as s:
                job, _ = self._lock(s, claim)
                job.run_id = run_id
                job.stage = "done"
                self._finish(s, job, "succeeded")
            return False
        with self.client_factory(
            token,
            demo=snapshot.selection_rule["demo"],
            clock=self.clock,
            started=snapshot.collection_started_at,
        ) as client:
            batch, changed = steps.fetch(
                client, snapshot.repository_full_name, op, resuming=resumed, skip=skip
            )
        with self.sessions.begin() as s:
            job, snapshot = self._lock(s, claim)
            if steps.operation(s, job) != op:
                raise LostLease
            steps.record(s, job, snapshot, op, batch, changed, self.clock())
            job.last_error_code = None
        return True

    def execute(self, claim):
        try:
            try:
                while self.step(claim):
                    pass
            except LostLease:
                raise
            except Exception as exc:  # noqa: BLE001 - isolate failures at the worker boundary
                # Do not log transport exceptions, payloads, or SQL parameters.
                self._stop(claim, exc)
        except LostLease:
            return

    def work_once(self):
        claim = self.claim()
        if not claim:
            return False
        self.execute(claim)
        return True
