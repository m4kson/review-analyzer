"""Merged-PR durations and the FRT adapter for the common result format."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from statistics import median

from app.db.models import Snapshot
from app.services.metrics.common import (
    Context,
    Finding,
    Metric,
    ReviewHistory,
    unavailable,
)
from app.services.metrics.frt import Evidence, covers


def seconds(start: datetime, end: datetime) -> Decimal:
    delta = end.astimezone(UTC) - start.astimezone(UTC)
    return Decimal(delta // timedelta(microseconds=1)) / 1_000_000


def frt_metric(ctx: Context) -> Metric:
    frt = ctx.frt
    rows = []
    for n, obs in frt.observations.items():
        created = ctx.history.prs[n].card.pr_created_at
        rows.append(
            Finding(
                n,
                obs.seconds,
                obs.reason,
                obs.status,
                obs.links,
                {
                    "missing_sources": obs.missing_sources,
                    "start_basis": "snapshot_prs.pr_created_at" if created else None,
                    "start_at": created.isoformat() if created else None,
                },
            )
        )
    return Metric(
        rows,
        frt.seconds,
        frt.used,
        frt.total,
        frt.status,
        frt.reason,
        coverage_reason=frt.coverage_reason,
    )


def merge_interval(n: int, item: ReviewHistory, snapshot: Snapshot) -> Finding:
    branch = snapshot.target_branch
    card, window = item.pr.card, item.window
    start, end = card.pr_created_at, window.merged
    if window.problem in ("missing_created_at", "invalid_lifecycle"):
        return Finding(n, None, window.problem, "invalid_data")
    merges = [
        e
        for e in window.events
        if e.event_kind == "merged" and e.occurred_at is not None
    ]
    if not end:
        if merges:
            return Finding(n, None, "invalid_merge_time", "invalid_data")
        if card.cutoff_state in ("merged", "unknown"):
            return Finding(n, None, "unknown_merge", "incomplete_source")
        return Finding(n, None, "not_merged", "excluded")
    if (
        card.observed_merged_at
        and card.observed_merged_at <= snapshot.cutoff_at
        and card.observed_merged_at != end
    ) or any(e.occurred_at != end or e.id in window.outside for e in merges):
        return Finding(n, None, "conflicting_merge", "invalid_data")
    # A current base ref alone cannot prove the historical target.
    refs = {
        e.base_ref_after or e.base_ref_before
        for e in merges
        if e.base_ref_after or e.base_ref_before
    }
    if card.cutoff_base_ref:
        refs.add(card.cutoff_base_ref)
    if not refs:
        return Finding(n, None, "unknown_merge_branch", "incomplete_source")
    if refs != {branch}:
        return Finding(
            n,
            None,
            "different_merge_branch",
            "excluded" if len(refs) == 1 else "invalid_data",
        )
    links = [
        Evidence(e.id, "start", "used")
        for e in window.events
        if e.event_kind == "created" and e.occurred_at == start
    ]
    links.extend(Evidence(e.id, "merge", "used") for e in merges)
    return Finding(
        n,
        seconds(start, end),
        "merged",
        links=links,
        details={
            "start_at": start.isoformat(),
            "merged_at": end.isoformat(),
            "target_branch": branch,
        },
    )


def approval_interval(item: ReviewHistory, interval: Finding) -> Finding:
    n = interval.number
    if interval.value is None:
        return interval
    end = item.window.merged
    links = [link for link in interval.links if link.role == "merge"] + item.excluded
    approvals = {e.id: e for e in item.reviews if e.review_state == "approved"}
    problem = item.review_problem
    if not covers(item.pr.sources.get("timeline"), item.pr.card.pr_created_at, end):
        problem = problem or "incomplete_dismissals"
    if any(e.review_state in ("unknown", "dismissed") for e in item.reviews):
        problem = problem or "unknown_approval_state"
    review_ids = {
        e.id for e in item.window.events if e.event_kind == "review_submitted"
    }
    dismissed = set()
    for e in item.window.events:
        if e.event_kind != "review_dismissed" or e.id in item.window.outside:
            continue
        approval = approvals.get(e.related_event_id)
        if not e.occurred_at or e.related_event_id not in review_ids:
            problem = problem or "ambiguous_dismissal"
        elif approval:
            if e.occurred_at < approval.occurred_at:
                problem = problem or "invalid_dismissal_time"
            dismissed.add(approval.id)
        links.append(Evidence(e.id, "dismissal", "context"))
    active = [a for a in approvals.values() if a.id not in dismissed]
    last = max((a.occurred_at for a in active), default=None)
    for e in item.reviews:
        if e.id in dismissed:
            links.append(Evidence(e.id, "review", "excluded", "approval_dismissed"))
        elif e.id not in approvals:
            links.append(Evidence(e.id, "review", "excluded", "not_approval"))
        elif e.occurred_at != last:
            links.append(Evidence(e.id, "review", "excluded", "earlier_approval"))
        else:
            links.append(
                Evidence(e.id, "last_approval", "context" if problem else "used")
            )
    if problem:
        status = (
            "invalid_data"
            if problem == "invalid_dismissal_time"
            else "incomplete_source"
        )
        return Finding(n, None, problem, status, links)
    if last is None:
        return Finding(n, None, "no_active_approval", "no_observation", links)
    return Finding(
        n,
        seconds(last, end),
        "last_approval",
        links=links,
        details={"approved_at": last.isoformat(), "merged_at": end.isoformat()},
    )


def median_metric(rows: list[Finding], ctx: Context) -> Metric:
    values = [row.value for row in rows if row.value is not None]
    eligible = [r for r in rows if r.status != "excluded"]
    unknown = ctx.total is None or any(
        r.reason in ("unknown_merge", "unknown_merge_branch") for r in rows
    )
    total = None if unknown else len(eligible)
    if values:
        return Metric(rows, median(values), len(values), total)
    for status in ("invalid_data", "incomplete_source", "no_observation"):
        if row := next((r for r in eligible if r.status == status), None):
            return unavailable(rows, 0, total, row.reason, status)
    if unknown:
        return unavailable(rows, 0, total, "unknown_cohort")
    return unavailable(rows, 0, total, "no_merged_pr", "no_observation")
