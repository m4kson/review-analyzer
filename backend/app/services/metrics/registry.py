"""The raw MVP metric catalog, deliberately independent of scoring and weights."""

from dataclasses import dataclass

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

GROUP_NAMES = {"S": "Скорость", "Q": "Качество", "W": "Нагрузка", "C": "Покрытие"}


@dataclass(frozen=True)
class MetricDefinition:
    group: str
    name: str
    unit: str
    coverage_unit: str
    formula: str


# In display order. Units and formulas are also saved with every run.
CATALOG = {
    "RCT": MetricDefinition(
        "S", "До слияния", "seconds", "pr", "median(merged_at - pr_created_at)"
    ),
    "FRT": MetricDefinition(
        "S",
        "Первый отклик",
        "seconds",
        "pr",
        "median(first_response_at - pr_created_at)",
    ),
    "TTM": MetricDefinition(
        "S",
        "После одобрения",
        "seconds",
        "pr",
        "median(merged_at - last_active_approval_at)",
    ),
    "DDR": MetricDefinition(
        "Q",
        "Выявление дефектов",
        "percent",
        "defects",
        "100 * review / (review + production)",
    ),
    "BER": MetricDefinition(
        "Q",
        "Пропущенные дефекты",
        "defects_per_100_pr",
        "pr",
        "100 * escaped / observed_prs",
    ),
    "RR": MetricDefinition(
        "Q", "Повторное ревью", "percent", "pr", "100 * reviewed_new_revision / cohort"
    ),
    "CAR": MetricDefinition(
        "Q",
        "Принятие без доработок",
        "percent",
        "pr",
        "100 * approved_without_change_request / cohort",
    ),
    "RU": MetricDefinition(
        "W",
        "Равномерность участия",
        "ratio",
        "participants",
        "1 - population_stddev(load) / mean(load)",
    ),
    "RB": MetricDefinition(
        "W", "Очередь по ветке", "pr_count", "pr", "count(ready_open_without_response)"
    ),
    "AR": MetricDefinition(
        "W",
        "Участники на PR",
        "participants_per_pr",
        "pr",
        "sum(distinct_participants_per_pr) / cohort",
    ),
    "RC": MetricDefinition(
        "C", "Просмотр кода", "percent", "pr", "100 * viewed_lines / changed_lines"
    ),
    "TCI": MetricDefinition(
        "C",
        "Покрытие тестами",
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
