"""Resumable coverage phase. A parent proof or one report is the unit of work."""

from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select

from app.db.models import (
    CoverageReport,
    PRCoveragePair,
    PREvent,
    PRSource,
    SnapshotPR,
    SnapshotSource,
)
from app.integrations.codecov import RETRYABLE, CodecovClient, empty_report, source_key
from app.integrations.github_errors import GitHubError
from app.services import github_credentials as vault
from app.services.coverage_pairs import (
    AMBIGUOUS,
    Integration,
    available,
    compare,
    resolve,
)
from app.services.selection import instant
from app.services.snapshots import _columns

MAX_ATTEMPTS = 3


def begin(session, job, snapshot):
    cards = session.scalars(
        select(SnapshotPR.pr_number)
        .where(
            SnapshotPR.snapshot_id == snapshot.id,
            SnapshotPR.scope == "cohort",
            SnapshotPR.cutoff_state == "merged",
            SnapshotPR.cutoff_base_ref == snapshot.target_branch,
        )
        .order_by(SnapshotPR.pr_number)
    )
    numbers = list(cards)
    eligible = set(numbers)
    for row in session.scalars(
        select(PRSource).where(
            PRSource.snapshot_id == snapshot.id, PRSource.source_kind == "codecov"
        )
    ):
        if row.pr_number in eligible:
            row.status = "pending"
            row.reason_code = None
            row.checkpoint = {"phase": "parents"}
        else:
            row.reason_code = "outside_coverage_cohort"
    session.add(
        SnapshotSource(
            snapshot_id=snapshot.id,
            source_kind="codecov",
            status="pending",
            expected_count=len(numbers),
            checkpoint={"numbers": numbers, "done": 0},
            source_details={"reports": 0, "valid_reports": 0, "method": "codecov/1.0"},
        )
    )
    job.stage = "codecov"


def integration(session, snapshot, number):
    card = session.get(SnapshotPR, (snapshot.id, number))
    commits = session.get(PRSource, (snapshot.id, number, "commits"))
    events = list(
        session.scalars(
            select(PREvent).where(
                PREvent.snapshot_id == snapshot.id,
                PREvent.pr_number == number,
                PREvent.event_kind == "merged",
                PREvent.occurred_at <= snapshot.cutoff_at,
            )
        )
    )
    event = events[0] if len(events) == 1 else None
    at = card.observed_merged_at or (event.occurred_at if event else None)
    if event and event.occurred_at != at:
        event = None
    return Integration(
        number,
        card.observed_merge_sha or (event.commit_sha if event else None),
        card.observed_base_sha,
        card.observed_head_sha,
        tuple(commits.source_details.get("shas", []))
        if commits and commits.status == "complete"
        else (),
        event.commit_sha if event else None,
        at.isoformat() if at else None,
        event.id if event else None,
    )


def _cached(session, snapshot, commit):
    return session.scalar(
        select(CoverageReport).where(
            CoverageReport.snapshot_id == snapshot.id,
            CoverageReport.source_key
            == source_key(snapshot.repository_full_name, commit),
        )
    )


def _complete(session, snapshot, source, row, now, reason, before=None, after=None):
    cp = row.checkpoint
    reports = [r for r in (before, after) if r is not None]
    status = (
        "verified"
        if not reason
        else "ambiguous"
        if not cp.get("before")
        else "incomparable"
        if reason
        in (
            "incomparable_reports",
            "codecov_scope",
            "codecov_repo_mismatch",
            "codecov_sha_mismatch",
        )
        else "missing"
    )
    session.add(
        PRCoveragePair(
            snapshot_id=snapshot.id,
            pr_number=row.pr_number,
            merge_event_id=cp.get("event_id"),
            before_sha=cp.get("before"),
            after_sha=cp.get("after"),
            before_report_id=before.id if before else None,
            after_report_id=after.id if after else None,
            pair_status=status,
            reason_code=reason,
            verified_at=now if not reason else None,
            integration_evidence={
                **cp["proof"],
                "check": reason or "comparable",
                "checked_at": now.isoformat(),
            },
        )
    )
    row.collected_count = sum(available(r, snapshot.cutoff_at) for r in reports)
    row.expected_count = 2
    row.status = (
        "complete"
        if not reason
        else "partial"
        if row.collected_count
        else "unavailable"
    )
    row.reason_code = reason
    row.source_details = {
        "pair_status": status,
        "before": cp.get("before"),
        "after": cp.get("after"),
    }
    row.checkpoint = {"complete": True}
    row.collected_at = now
    source.checkpoint = {**source.checkpoint, "done": source.checkpoint["done"] + 1}
    source.collected_count += int(not reason)
    if reason and not source.reason_code:
        source.reason_code = reason


def _finish(job, source, now):
    if source.collected_count == source.expected_count:
        source.status = "complete"
    else:
        source.status = "partial" if source.collected_count else "unavailable"
    source.collected_at = now
    source.checkpoint = {"complete": True, "done": source.expected_count}
    job.stage = "publish"


@dataclass(frozen=True)
class Work:
    number: int
    cursor: dict | None = None
    item: Integration | None = None
    commit: str | None = None


def _prepare(session, job, snapshot, now):
    source = session.get(SnapshotSource, (snapshot.id, "codecov"))
    cp = source.checkpoint
    if cp["done"] == source.expected_count:
        _finish(job, source, now)
        return None
    n = cp["numbers"][cp["done"]]
    row = session.get(PRSource, (snapshot.id, n, "codecov"))
    if row.checkpoint["phase"] == "parents":
        return Work(
            n,
            cursor=row.checkpoint.get("cursor"),
            item=integration(session, snapshot, n),
        )
    reports = []
    for key in ("before", "after"):
        commit = row.checkpoint[key]
        cached = _cached(session, snapshot, commit)
        if not cached:
            return Work(n, commit=commit)
        reports.append(cached)
    reason = compare(*reports, snapshot.cutoff_at, snapshot.repository_full_name)
    _complete(session, snapshot, source, row, now, reason, *reports)
    return None


def _save_report(session, job, source, row, result, now, cutoff):
    attempt = row.checkpoint.get("attempt", 0) + 1
    code = result.reason_code
    if (
        code in RETRYABLE
        and attempt < MAX_ATTEMPTS
        and not source.source_details.get("blocked")
    ):
        row.checkpoint = {**row.checkpoint, "attempt": attempt}
        # Release this lease so other imports can run while Codecov backs off.
        deadline = instant(result.raw_payload.get("retry_at"))
        job.retry_after_at = max(deadline or now, now + timedelta(seconds=2**attempt))
        job.last_error_code = code
        job.status = "queued"
        job.lease_token = job.lease_until = None
        return False
    details = source.source_details
    if code in ("codecov_quota", "codecov_access"):
        details = {**details, "blocked": code}
    source.source_details = {
        **details,
        "reports": details["reports"] + 1,
        "valid_reports": details["valid_reports"] + int(available(result, cutoff)),
    }
    session.add(CoverageReport(snapshot_id=job.snapshot_id, **_columns(result)))
    row.checkpoint = {**row.checkpoint, "phase": "reports", "attempt": 0}
    return True


def step(jobs, claim):
    with jobs.sessions.begin() as s:
        job, snap = jobs._lock(s, claim)
        work = _prepare(s, job, snap, jobs.clock())
        if not work:
            return True
        repo = snap.repository_full_name
        demo = snap.selection_rule["demo"]
        blocked = s.get(SnapshotSource, (snap.id, "codecov")).source_details.get(
            "blocked"
        )
        if work.item:
            token = vault.credential(
                s, job.public_id, job.owner_hash, job.connection_mode, jobs.clock()
            )

    def renew(cursor=None):
        with jobs.sessions.begin() as s:
            _, snapshot = jobs._lock(s, claim)
            if cursor:
                row = s.get(PRSource, (snapshot.id, work.number, "codecov"))
                row.checkpoint = {**row.checkpoint, "cursor": cursor}

    if work.item:
        reason = AMBIGUOUS
        try:
            with jobs.client_factory(
                token, demo=demo, clock=jobs.clock, started=snap.collection_started_at
            ) as client:
                parent, proof = resolve(
                    client, repo, work.item, cursor=work.cursor, save_cursor=renew
                )
        except GitHubError as exc:
            if exc.interrupts:
                raise
            parent, proof = (
                None,
                {
                    "method": "unknown",
                    "github_error": exc.code,
                    "merged_at": work.item.merged_at,
                },
            )
            reason = "commit_unavailable"
    elif blocked:
        result = empty_report(repo, work.commit, jobs.clock(), blocked)
    else:
        with jobs.coverage_factory(demo=demo, clock=jobs.clock) as client:
            result = client.report(repo, work.commit, renew=renew)
    with jobs.sessions.begin() as s:
        job, snap = jobs._lock(s, claim)
        source = s.get(SnapshotSource, (snap.id, "codecov"))
        row = s.get(PRSource, (snap.id, work.number, "codecov"))
        if work.item:
            row.checkpoint = {
                "phase": "reports",
                "event_id": work.item.event_id,
                "proof": proof,
                "before": parent,
                "after": work.item.after,
            }
            if not parent:
                _complete(s, snap, source, row, jobs.clock(), reason)
            return True
        return _save_report(s, job, source, row, result, jobs.clock(), snap.cutoff_at)


def coverage_client(*, demo, clock):
    if demo:
        from app.integrations.github_demo import coverage_transport

        return CodecovClient(token="", clock=clock, transport=coverage_transport())
    return CodecovClient(clock=clock)
