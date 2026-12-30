"""Read saved results and compare only like-for-like observations and scores."""

from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from fractions import Fraction as F

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import (
    AnalysisRun,
    CalculationPR,
    MaturityResult,
    MetricResult,
    ProfileVersion,
    PRSource,
    Snapshot,
    SnapshotSource,
)
from app.services.metrics.maturity import common_scores
from app.services.metrics.registry import CATALOG
from app.services.pr_history import header
from app.services.profiles import FIELDS, GROUPS, VERSION, number


@dataclass
class Saved:
    run: AnalysisRun
    snapshot: Snapshot
    profile: ProfileVersion
    metrics: dict[str, MetricResult]
    maturity: dict | None
    methodology: str | None
    count: int
    sources: list[tuple]

    @property
    def policy(self):
        return self.maturity["policy"] if self.maturity else None

    @property
    def study(self):
        return self.snapshot.origin == "educational"

    @property
    def window(self):
        s = self.snapshot
        if self.study:
            return None
        start = datetime.combine(s.period_from, time.min, UTC)
        end = datetime.combine(s.period_to + timedelta(days=1), time.min, UTC)
        return start, end, s.cutoff_at.astimezone(UTC)


def read(session: Session, run_id: int) -> Saved | None:
    h = header(session, run_id)
    if not h:
        return None
    metrics = {
        m.metric_code: m
        for m in session.scalars(
            select(MetricResult).where(MetricResult.run_id == run_id)
        )
    }
    if not metrics:
        return None
    maturity = session.get(MaturityResult, run_id)
    count = session.scalar(
        select(func.count())
        .select_from(CalculationPR)
        .where(
            CalculationPR.run_id == run_id, CalculationPR.cohort_status == "included"
        )
    )
    sources = []
    for model, level in [(SnapshotSource, "Снимок"), (PRSource, "PR")]:
        keys = (model.source_kind, model.status, model.reason_code)
        sources.extend(
            (level, *row)
            for row in session.execute(
                select(*keys, func.count())
                .where(model.snapshot_id == h.snapshot.id)
                .group_by(*keys)
                .order_by(*keys)
            )
        )
    return Saved(
        h.run,
        h.snapshot,
        h.profile,
        metrics,
        maturity.report if maturity else None,
        maturity.methodology_version if maturity else None,
        count,
        sources,
    )


def choices(session: Session, exclude: int):
    return session.execute(
        select(
            AnalysisRun.id,
            Snapshot.repository_full_name,
            Snapshot.target_branch,
            Snapshot.period_from,
            Snapshot.period_to,
            Snapshot.educational_source,
            ProfileVersion.display_name,
            ProfileVersion.version_number,
        )
        .select_from(AnalysisRun)
        .join(Snapshot)
        .join(ProfileVersion)
        .where(
            AnalysisRun.status == "succeeded",
            Snapshot.status == "ready",
            AnalysisRun.id != exclude,
            select(MetricResult.run_id)
            .where(MetricResult.run_id == AnalysisRun.id)
            .exists(),
        )
        .order_by(AnalysisRun.id.desc())
    ).all()


@dataclass
class Change:
    fact: F | None = None
    relative: F | None = None
    score: F | None = None
    group: F | None = None
    mi: F | None = None
    fact_limits: list[str] = field(default_factory=list)
    score_limits: list[str] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class Comparison:
    a: Saved
    b: Saved
    blockers: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    rows: dict[str, Change] = field(default_factory=dict)
    common: list[str] = field(default_factory=list)
    reports: list[dict] = field(default_factory=list)
    index_limits: dict[str, str] = field(default_factory=dict)
    deltas: dict[str, F] = field(default_factory=dict)
    direction: str = ""
    shifts: dict[str, tuple[F, F]] = field(default_factory=dict)


def _selection(s):
    # Dates and observed counts describe a particular sample, not the selection algorithm.
    ignored = {
        "created_from",
        "created_before",
        "cutoff_inclusive",
        "truncated",
        "queue_from",
        "codecov_requested",
        "scopes",
        "collected_through",
        "repository_created_at",
        "repository_id",
        "scores",
        "demo",
    }
    return {k: v for k, v in s.selection_rule.items() if k not in ignored}


def _context(c):
    a, b = c.a, c.b
    x, y = a.snapshot, b.snapshot
    for different, reason in [
        (x.repository_id != y.repository_id, "Разные репозитории"),
        (x.target_branch != y.target_branch, "Разные целевые ветки"),
        (
            x.origin != y.origin
            or bool(x.selection_rule.get("demo")) != bool(y.selection_rule.get("demo")),
            "Разные источники выборок",
        ),
        (x.selection_kind != y.selection_kind, "Разные типы отбора"),
        (
            set(x.requested_pr_numbers or ()) != set(y.requested_pr_numbers or ()),
            "Разные списки номеров PR",
        ),
        (
            not a.study and x.selector_version != y.selector_version,
            "Разные версии отбора",
        ),
        (_selection(x) != _selection(y), "Разные правила отбора"),
        (a.run.engine_version != b.run.engine_version, "Разные версии алгоритма"),
        (
            a.profile.methodology_version != b.profile.methodology_version,
            "Разные методики метрик",
        ),
        (
            a.profile.draft_policy != b.profile.draft_policy,
            "Разные правила для черновиков",
        ),
        (
            a.study and a.profile.origin_details != b.profile.origin_details,
            "Разное происхождение учебных баллов",
        ),
    ]:
        if different:
            c.blockers.append(reason)
    if a.window and b.window:
        sa, ea, ca = a.window
        sb, eb, cb = b.window
        if (sa, ea) == (sb, eb):
            c.warnings.append("Совпадает период создания PR")
        elif max(sa, sb) <= min(
            ea - timedelta(microseconds=1), eb - timedelta(microseconds=1), ca, cb
        ):
            c.warnings.append("Периоды пересекаются")
        if ea - sa != eb - sb:
            c.warnings.append("Различается длина периодов")
        if ca - ea != cb - eb:
            c.warnings.append(
                "Разный горизонт наблюдения может изменить число видимых событий"
            )
        for label, end, cut in [("A", ea, ca), ("B", eb, cb)]:
            if cut < end - timedelta(microseconds=1):
                c.warnings.append(f"{label} · срез ограничивает период создания PR")
        if x.selection_kind == "explicit_prs":
            c.warnings.append("Явный список PR не представляет весь период")
    if x.selection_kind == y.selection_kind == "period" and bool(
        x.selection_rule.get("queue_from")
    ) != bool(y.selection_rule.get("queue_from")):
        c.warnings.append("История очереди ограничена только в одном периоде")
    for label, side in (("A", a), ("B", b)):
        incomplete = sorted(
            {
                kind
                for _, kind, status, _, _ in side.sources
                if status in ("partial", "error", "unavailable", "unknown")
            }
        )
        if incomplete:
            c.warnings.append(
                f"{label} · неполных источников — {len(incomplete)}. Подробности в основаниях"
            )
    if (
        a.maturity
        and b.maturity
        and any(
            a.maturity["rows"][code]["admitted"] != b.maturity["rows"][code]["admitted"]
            for code in CATALOG
        )
    ):
        c.warnings.append(
            "Состав допущенных баллов изменился. Сравнивайте индексы по общему набору"
        )
    if a.sources != b.sources:
        c.warnings.append(
            "Различается объём или полнота источников. См. основания A и B"
        )
    if a.profile.id != b.profile.id:
        c.warnings.append(
            "Выбраны разные версии профиля. Параметры проверены по каждой метрике"
        )


def _scale(rule):
    factor = 3600 if rule["unit"] == "hours" else 1
    return (
        rule["kind"],
        "seconds" if factor != 1 else rule["unit"],
        *(number(rule[k]) * factor for k in FIELDS[rule["kind"]]),
    )


def _metric(c, code):
    a, b = c.a, c.b
    r = Change(fact_limits=c.blockers.copy())
    x, y = a.metrics.get(code), b.metrics.get(code)
    if x is None or y is None:
        r.fact_limits.append(
            "Метрика не входила в расчёт " + ("A" if x is None else "B")
        )
    else:
        dx, dy = x.calculation_details, y.calculation_details
        for key, label in (
            ("unit", "единицы"),
            ("formula", "формулы"),
            ("methodology", "методики"),
            ("coverage_unit", "единицы охвата"),
        ):
            if dx.get(key) != dy.get(key):
                r.fact_limits.append("Различаются " + label)
        for key, label in (
            ("exclude_author", "автор"),
            ("exclude_bots", "боты"),
            ("unknown_actor_policy", "неизвестный участник"),
            ("draft_policy", "черновики"),
            ("event_kinds", "виды событий"),
            ("ru_population", "состав команды"),
        ):
            if key == "ru_population" and code != "RU":
                continue
            if key == "event_kinds" and code not in ("FRT", "AR", "RU", "RB"):
                continue
            if key not in ("draft_policy", "ru_population") and code in (
                "DDR",
                "BER",
                "RCT",
                "TCI",
                "RC",
            ):
                continue
            if dx.get("rules", {}).get(key) != dy.get("rules", {}).get(key):
                r.fact_limits.append("Разные правила · " + label)
        if (x.coverage_used, x.coverage_total, x.coverage_status) != (
            y.coverage_used,
            y.coverage_total,
            y.coverage_status,
        ):
            r.notes.append("Охват различается")
        if not r.fact_limits and x.raw_value is not None and y.raw_value is not None:
            base = F(x.raw_value)
            r.fact = F(y.raw_value) - base
            if base > 0 and dx.get("unit") not in ("percent", "percentage_points"):
                r.relative = 100 * r.fact / base
            if base == 0:
                r.notes.append("Нулевая база · только абсолютная разность")
    r.score_limits = r.fact_limits.copy()
    if not a.policy or not b.policy:
        r.score_limits.append("Нет сохранённой нормализации")
    else:
        u, v = (side.policy["metrics"][code] for side in (a, b))
        if a.methodology != b.methodology or a.policy["version"] != b.policy["version"]:
            r.score_limits.append("Разные версии нормализации")
        if _scale(u) != _scale(v):
            if u["kind"] != v["kind"]:
                r.score_limits.append("Разные функции нормализации")
            else:
                r.score_limits.append("Различаются цели или внешние границы")
        if u["partial"] != v["partial"]:
            r.excluded.append("Разные правила допуска частичного охвата")
        left, right = (side.maturity["rows"][code] for side in (a, b))
        if (
            left["score"] is not None
            and right["score"] is not None
            and not r.score_limits
        ):
            r.score = F(right["score"]) - F(left["score"])
        for label, row in (("A", left), ("B", right)):
            if not row["admitted"]:
                r.excluded.append(f"{label} · балл не допущен")
    r.excluded += r.score_limits
    return r


def compare(a: Saved, b: Saved) -> Comparison:
    if a.run.id == b.run.id:
        raise ValueError("Выберите другой расчёт B")
    c = Comparison(a, b)
    _context(c)
    c.rows = {code: _metric(c, code) for code in CATALOG}
    if (
        not a.policy
        or not b.policy
        or a.methodology != VERSION
        or b.methodology != VERSION
        or a.policy["version"] != VERSION
        or b.policy["version"] != VERSION
    ):
        c.index_limits = dict.fromkeys(
            ["MI", *GROUPS], "Требуется пересчёт по актуальной методике"
        )
        return c
    if a.policy["thresholds"] != b.policy["thresholds"]:
        c.index_limits = dict.fromkeys(["MI", *GROUPS], "Различаются пороги публикации")
        return c
    # A group can still be compared if only its external weight changed.
    for g, codes in GROUPS.items():
        if any(
            number(a.policy["metrics"][code]["weight"])
            != number(b.policy["metrics"][code]["weight"])
            for code in codes
        ):
            c.index_limits[g] = "Различаются внутренние веса группы"
            c.index_limits["MI"] = "Различаются внутренние веса метрик"
            for code in codes:
                c.rows[code].excluded.append(c.index_limits[g])
        if number(a.policy["groups"][g]) != number(b.policy["groups"][g]):
            c.index_limits["MI"] = "Различаются веса групп"
            c.warnings.append(f"{g} · изменился вес группы")
    c.common = [code for code, r in c.rows.items() if not r.excluded]
    for side in (a, b):
        report = common_scores(side.maturity, c.common)
        if "MI" in c.index_limits:
            # There is no common model without agreed weights. Individual groups
            # whose internal weights match can still have a valid comparison.
            report["model"] = None
            for group in report["groups"].values():
                group["contribution"] = None
            for row in report["rows"].values():
                row["mi_weight"] = row["mi_effective"] = row["mi_contribution"] = None
        c.reports.append(report)
    for key in ["MI", *GROUPS]:
        if key in c.index_limits:
            continue
        x, y = (
            report["model"] if key == "MI" else report["groups"][key]
            for report in c.reports
        )
        if key == "MI" and c.common:
            if y["low"] > x["high"]:
                c.direction = (
                    "Рост MI сохраняется при всех допустимых значениях пропусков."
                )
            elif y["high"] < x["low"]:
                c.direction = (
                    "Снижение MI сохраняется при всех допустимых значениях пропусков."
                )
            elif x["k"] < 1:
                c.direction = "Диапазоны пересекаются. Пропуски не позволяют подтвердить строгое направление изменения."
            else:
                c.direction = "Полные индексы совпадают."
        if x["value"] is None or y["value"] is None:
            c.index_limits[key] = (
                "Нет общих баллов"
                if not x["k"]
                else "Не пройдены пороги по "
                + " и ".join(
                    "весу"
                    if t == "weight"
                    else ("числу групп" if key == "MI" else "числу метрик")
                    for t in x["reasons"]
                )
            )
            continue
        c.deltas[key] = y["value"] - x["value"]
        original_a, original_b = (
            s.maturity["model"] if key == "MI" else s.maturity["groups"][key]
            for s in (a, b)
        )
        if original_a["value"] is not None and original_b["value"] is not None:
            c.shifts[key] = (
                x["value"] - F(original_a["value"]),
                y["value"] - F(original_b["value"]),
            )
        for code in c.common if key == "MI" else GROUPS[key]:
            if code not in c.common:
                continue
            attr = "mi" if key == "MI" else "group"
            left, right = (
                report["rows"][code][attr + "_contribution"] for report in c.reports
            )
            setattr(c.rows[code], attr, right - left)
    return c
