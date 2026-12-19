"""The raw MVP metric catalog, deliberately independent of scoring and weights."""

from app.services.metrics.common import Context, Metric
from app.services.metrics.coverage import coverage_impact, line_coverage
from app.services.metrics.quality import defect_quality, review_quality
from app.services.metrics.timing import (
    approval_interval,
    frt_metric,
    median_metric,
    merge_interval,
)
from app.services.metrics.workload import backlog, participation

# Stored alongside each result so historical values remain interpretable.
CATALOG = {
    "RCT": ("seconds", "pr", "median(merged_at - pr_created_at)"),
    "FRT": ("seconds", "pr", "median(first_response_at - pr_created_at)"),
    "TTM": ("seconds", "pr", "median(merged_at - last_active_approval_at)"),
    "DDR": ("percent", "defects", "100 * review / (review + production)"),
    "BER": ("defects_per_100_pr", "pr", "100 * escaped / observed_prs"),
    "RR": ("percent", "pr", "100 * reviewed_new_revision / cohort"),
    "CAR": ("percent", "pr", "100 * approved_without_change_request / cohort"),
    "RU": ("ratio", "participants", "1 - population_stddev(load) / mean(load)"),
    "RB": ("pr_count", "pr", "count(ready_open_without_response)"),
    "AR": ("participants_per_pr", "pr", "sum(distinct_participants_per_pr) / cohort"),
    "RC": ("percent", "pr", "100 * viewed_lines / changed_lines"),
    "TCI": (
        "percentage_points",
        "report_pairs",
        "mean(after_percent - before_percent)",
    ),
}


def calculate_all(ctx: Context, population: str) -> dict[str, Metric]:
    merges = [
        merge_interval(n, item, ctx.history.snapshot) for n, item in ctx.cohort.items()
    ]
    approvals = [approval_interval(ctx.cohort[m.number], m) for m in merges]
    rr, car = review_quality(ctx)
    ddr, ber = defect_quality(ctx)
    ru, ar = participation(ctx, population)
    return {
        "RCT": median_metric(merges, ctx),
        "FRT": frt_metric(ctx),
        "TTM": median_metric(approvals, ctx),
        "DDR": ddr,
        "BER": ber,
        "RR": rr,
        "CAR": car,
        "RU": ru,
        "RB": backlog(ctx),
        "AR": ar,
        "RC": line_coverage(ctx),
        "TCI": coverage_impact(ctx, merges),
    }
