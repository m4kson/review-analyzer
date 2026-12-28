"""Line-weighted review coverage and signed, comparable integration deltas."""

from decimal import Decimal

from app.services.metrics.common import Context, Finding, Metric, ratio, unavailable
from app.services.metrics.frt import Evidence, action_reason, complete_source, covers


def line_coverage(ctx: Context) -> Metric:
    rows = []
    viewed = changed = used = 0
    for n, item in ctx.cohort.items():
        pr = item.pr
        diff = pr.diff
        if not diff:
            rows.append(Finding(n, None, "missing_diff", "source_missing"))
            continue
        lines = set()
        links = []
        problem = item.window.problem
        if (
            diff.expected_lines is None
            or diff.expected_lines != len(pr.lines)
            or not diff.base_sha
            or not diff.head_sha
            or diff.base_sha.lower() == diff.head_sha.lower()
        ):
            problem = "unverified_diff"
        elif not pr.card.pr_created_at or not covers(
            pr.sources.get("line_log"), pr.card.pr_created_at, item.window.end
        ):
            problem = "incomplete_line_log"
        for e in item.window.events:
            if e.event_kind != "line_viewed":
                continue
            reason = (
                "outside_lifecycle"
                if e.id in item.window.outside
                else action_reason(e, pr.card, ctx.history, ctx.rules)
            )
            if reason in ("unknown_publication", "unknown_actor"):
                problem = problem or reason
            if not reason:
                if e.diff_line_id not in pr.lines:
                    problem = reason = "unmapped_line"
                elif e.diff_line_id in lines:
                    reason = "repeat_view"
                else:
                    lines.add(e.diff_line_id)
            links.append(
                Evidence(e.id, "viewed_line", "excluded" if reason else "used", reason)
            )
        size = len(pr.lines)
        if problem:
            rows.append(
                Finding(n, None, problem, "incomplete_source", links, subject="diff_pr")
            )
            continue
        viewed += len(lines)
        changed += size
        used += 1
        rows.append(
            Finding(
                n,
                Decimal(len(lines)) * 100 / size if size else None,
                "line_coverage" if size else "empty_diff",
                "measured" if size else "zero_denominator",
                links,
                numerator=len(lines),
                denominator=size,
                subject="diff_pr",
            )
        )
    src = ctx.history.sources.get("line_log")
    if not src or src.status in ("unknown", "unavailable", "error", "not_requested"):
        return unavailable(rows, 0, ctx.total, "missing_line_log", "source_missing")
    if not complete_source(src) or used != ctx.total:
        return unavailable(rows, used, ctx.total, "incomplete_line_coverage")
    return ratio(rows, used, ctx.total, viewed, changed)


def report_delta(ctx: Context, merge: Finding) -> Finding:
    n = merge.number
    item = ctx.cohort[n]
    pair = item.pr.coverage_pair
    if merge.value is None:
        return Finding(
            n,
            None,
            merge.reason,
            merge.status,
            subject="coverage_pair" if pair else "pr",
        )
    snapshot = ctx.history.snapshot
    if not pair:
        disabled = snapshot.origin == "github" and not snapshot.codecov_requested
        return Finding(
            n,
            None,
            "codecov_not_requested" if disabled else "missing_report_pair",
            "source_missing",
            details={"merged_at": item.window.merged.isoformat()},
        )

    before = ctx.history.reports.get(pair.before_report_id)
    after = ctx.history.reports.get(pair.after_report_id)
    proof = pair.integration_evidence or {}
    details = {
        "merged_at": item.window.merged.isoformat(),
        "method": proof.get("method"),
        "pair_status": pair.pair_status,
        "before_sha": pair.before_sha,
        "after_sha": pair.after_sha,
        "before_report_id": pair.before_report_id,
        "after_report_id": pair.after_report_id,
    }
    for side, report in (("before", before), ("after", after)):
        if report is None:
            continue
        meta = report.raw_payload or {}
        if report.coverage_percent is not None:
            details[side + "_percent"] = str(report.coverage_percent)
        details[side] = {
            "time_basis": meta.get("time_basis"),
            "report_at": report.report_at.isoformat() if report.report_at else None,
            "observed_at": report.observed_at.isoformat()
            if report.observed_at
            else None,
            "reason": report.reason_code,
            "files": meta.get("files"),
            "sessions": meta.get("sessions"),
            "flags": meta.get("flags_count"),
            "provider": meta.get("provider"),
            "status": report.report_status,
        }

    def missing(reason, status="incomplete_source"):
        return Finding(
            n, None, reason, status, subject="coverage_pair", details=details
        )

    if pair.pair_status != "verified":
        return missing(
            pair.reason_code or pair.pair_status,
            "source_missing" if pair.pair_status == "missing" else "incomplete_source",
        )
    event = next((e for e in item.window.events if e.id == pair.merge_event_id), None)
    if (
        not event
        or event.event_kind != "merged"
        or event.occurred_at != item.window.merged
        or not pair.before_sha
        or not pair.after_sha
        or pair.before_sha.lower() == pair.after_sha.lower()
        or not pair.verified_at
    ):
        return missing("unverified_integration", "invalid_data")
    for sha in (event.commit_sha, item.pr.card.observed_merge_sha):
        if sha and sha.lower() != pair.after_sha.lower():
            return missing("merge_sha_mismatch", "invalid_data")
    if (
        not before
        or not after
        or before.report_status != "valid"
        or after.report_status != "valid"
    ):
        return missing("missing_report", "source_missing")
    if (
        before.sha.lower() != pair.before_sha.lower()
        or after.sha.lower() != pair.after_sha.lower()
        or any(
            (r.raw_payload or {}).get("repository", snapshot.repository_full_name)
            != snapshot.repository_full_name
            for r in (before, after)
        )
        or before.scope_key != after.scope_key
        or before.scope_key.split(":")[0] != "overall"
    ):
        return missing("incomparable_reports")
    if any(
        not r.report_at or r.report_at > ctx.history.snapshot.cutoff_at
        for r in (before, after)
    ):
        return missing("report_not_available_at_cutoff")
    return Finding(
        n,
        after.coverage_percent - before.coverage_percent,
        "verified_pair",
        links=[Evidence(event.id, "merge", "used")],
        subject="coverage_pair",
        details=details,
    )


def coverage_impact(ctx: Context, merges: list[Finding]) -> Metric:
    rows = [report_delta(ctx, m) for m in merges if m.status != "excluded"]
    values = [r.value for r in rows if r.value is not None]
    unknown = ctx.total is None or any(
        m.reason in ("unknown_merge", "unknown_merge_branch") for m in merges
    )
    total = None if unknown else len(rows)
    if not values:
        if not rows:
            if total is None:
                return unavailable([], 0, None, "unknown_cohort")
            return unavailable([], 0, total, "no_merged_pr", "no_observation")
        return unavailable(rows, 0, total, rows[0].reason, rows[0].status)
    return Metric(
        rows,
        Decimal(sum(values)) / len(values),
        len(values),
        total,
        numerator=sum(values),
        denominator=len(values),
    )
