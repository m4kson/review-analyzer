"""Formal review proxies and independently confirmed defect evidence."""

from collections import defaultdict
from datetime import datetime

from app.services.metrics.common import (
    Context,
    Finding,
    Metric,
    ReviewHistory,
    cohort_ratio,
    ratio,
    unavailable,
)
from app.services.metrics.frt import Evidence, complete_source


def review_flags(n: int, item: ReviewHistory) -> tuple[Finding, Finding]:
    requests = [r for r in item.reviews if r.review_state == "changes_requested"]
    approvals = [r for r in item.reviews if r.review_state == "approved"]
    links = item.excluded + [Evidence(e.id, "review", "used") for e in item.reviews]
    # Missing pages cannot undo an observed request or an established RR pair.
    # A negative RR or positive CAR, however, requires knowing the whole history.
    ambiguous = item.review_problem
    if any(e.review_state in ("unknown", "dismissed") for e in item.reviews):
        ambiguous = ambiguous or "unknown_review_state"
    if requests:
        car = Finding(n, 0, "changes_requested", links=links)
    elif ambiguous:
        car = Finding(n, None, ambiguous, "incomplete_source", links)
    else:
        car = Finding(
            n,
            int(bool(approvals)),
            "approved" if approvals else "no_approval",
            links=links,
        )
    for request in requests:
        for review in item.reviews:
            if request.id == review.id or review.occurred_at < request.occurred_at:
                continue
            if not review.commit_sha or not request.commit_sha:
                ambiguous = "unknown_revision"
            elif review.commit_sha.lower() != request.commit_sha.lower():
                if review.occurred_at == request.occurred_at:
                    ambiguous = "unknown_review_order"
                else:
                    return Finding(
                        n,
                        1,
                        "reviewed_new_revision",
                        links=item.excluded
                        + [
                            Evidence(request.id, "changes_requested", "used"),
                            Evidence(review.id, "later_review", "used"),
                        ],
                        details={
                            "before_sha": request.commit_sha,
                            "after_sha": review.commit_sha,
                        },
                    ), car
    if ambiguous:
        return Finding(n, None, ambiguous, "incomplete_source", links), car
    return Finding(
        n, 0, "no_revision_change" if requests else "no_change_request", links=links
    ), car


def review_quality(ctx: Context) -> tuple[Metric, Metric]:
    flags = [review_flags(n, item) for n, item in ctx.cohort.items()]
    rr = cohort_ratio([pair[0] for pair in flags], ctx.total)
    car = cohort_ratio([pair[1] for pair in flags], ctx.total)
    for metric in (rr, car):
        metric.details["approximation"] = "Приближение по событиям"
    return rr, car


def _observation_windows(ctx: Context) -> dict[int, tuple[datetime, datetime]]:
    """Use only the supplied production horizons. Never infer one from a bug label."""
    windows = {}
    cutoff = ctx.history.snapshot.cutoff_at
    for n, item in ctx.cohort.items():
        src = item.pr.sources.get("defects")
        created = item.pr.card.pr_created_at
        if (
            complete_source(src)
            and src.observation_from
            and src.observation_through
            and created
        ):
            start = max(src.observation_from, created)
            end = min(src.observation_through, cutoff)
            if start <= end:
                windows[n] = (start, end)
    return windows


def defect_quality(ctx: Context) -> tuple[Metric, Metric]:
    history = ctx.history
    cutoff = history.snapshot.cutoff_at
    source = history.sources.get("defects")
    if not complete_source(source):
        status = (
            "incomplete_source"
            if source and source.status in ("partial", "complete")
            else "source_missing"
        )
        return (
            unavailable([], 0, None, "defect_register_unavailable", status),
            unavailable([], 0, ctx.total, "defect_register_unavailable", status),
        )

    windows = _observation_windows(ctx)
    confirmed = defaultdict(set)
    for link in history.defect_links:
        if (
            link.attribution_status == "confirmed"
            and link.established_at
            and link.established_at <= cutoff
        ):
            confirmed[link.defect_id].add(link.pr_number)

    ddr_rows, ber_rows = [], []
    review = production = 0
    by_pr = defaultdict(list)
    incomplete = False
    # Iterate over defects rather than links: one issue can span several PRs.
    for key, defect in history.defects.items():
        if any(t and t > cutoff for t in (defect.detected_at, defect.confirmed_at)):
            continue
        numbers = confirmed[key] & ctx.cohort.keys()
        if defect.confirmation_status != "confirmed":
            ddr_rows.append(
                Finding(key, None, "unconfirmed_defect", "excluded", subject="defect")
            )
            continue
        if not numbers and confirmed[key]:
            ddr_rows.append(
                Finding(key, None, "outside_cohort", "excluded", subject="defect")
            )
            continue
        if (
            not numbers
            or not defect.detected_at
            or not defect.confirmed_at
            or defect.detection_phase == "unknown"
        ):
            incomplete = True
            unknown = Finding(
                key,
                None,
                "unknown_defect_attribution",
                "incomplete_source",
                subject="defect",
            )
            ddr_rows.append(unknown)
            ber_rows.append(unknown)
            continue
        found = defect.detection_phase == "review"
        if not found:
            eligible = {
                n
                for n in numbers & windows.keys()
                if windows[n][0] <= defect.detected_at <= windows[n][1]
            }
            if not eligible:
                reason = (
                    "outside_production_window"
                    if numbers <= windows.keys()
                    else "unknown_production_window"
                )
                skipped = Finding(key, None, reason, "excluded", subject="defect")
                ddr_rows.append(skipped)
                ber_rows.append(skipped)
                continue
            numbers = eligible
            production += 1
            for n in numbers:
                by_pr[n].append(key)
            ber_rows.append(
                Finding(
                    key,
                    1,
                    "production",
                    subject="defect",
                    details={"pr_numbers": sorted(numbers)},
                )
            )
        else:
            review += 1
        ddr_rows.append(
            Finding(
                key,
                int(found),
                defect.detection_phase,
                subject="defect",
                details={"pr_numbers": sorted(numbers)},
            )
        )

    for n in ctx.cohort:
        if n in windows:
            start, end = windows[n]
            ber_rows.append(
                Finding(
                    n,
                    len(by_pr[n]),
                    "observed_production",
                    details={
                        "defect_ids": sorted(by_pr[n]),
                        "from": start.isoformat(),
                        "through": end.isoformat(),
                    },
                )
            )
        else:
            ber_rows.append(
                Finding(n, None, "unknown_production_window", "source_missing")
            )

    count = review + production
    used = len(windows)
    if incomplete:
        return (
            unavailable(ddr_rows, count, None, "unknown_defect_attribution"),
            unavailable(
                ber_rows,
                used,
                ctx.total,
                "unknown_defect_attribution",
                denominator=used,
            ),
        )
    if not windows and (ctx.cohort or ctx.total is None):
        return (
            unavailable(
                ddr_rows, count, None, "missing_production_history", "source_missing"
            ),
            unavailable(
                ber_rows, 0, ctx.total, "missing_production_history", "source_missing"
            ),
        )
    if used != ctx.total:
        ddr = unavailable(ddr_rows, count, None, "incomplete_defect_history")
    else:
        ddr = ratio(ddr_rows, count, count, review, count)
    return ddr, ratio(ber_rows, used, ctx.total, production, used)
