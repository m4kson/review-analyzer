"""One projection for the interactive comparison, printable HTML and tabular CSV."""

import csv
from datetime import UTC
from fractions import Fraction as F
from io import StringIO

from app.services.comparison import Saved, compare
from app.services.metrics.registry import CATALOG, GROUP_NAMES
from app.services.profiles import FIELDS, UNITS
from app.views import (
    ACTIONS,
    FRONTEND_DIR,
    SOURCE_LABELS,
    instant,
    metric_coverage,
    metric_status,
    num,
    percent,
    substitution,
    target,
    templates,
)

STATUS = {
    "full": "Полная оценка",
    "partial": "Частичная оценка",
    "empty": "Нет доступных баллов",
    "insufficient": "Недостаточно данных",
}
UNITS_DISPLAY = UNITS | {"seconds": "ч", "defects_per_100_pr": "дефекты на 100 PR"}
DELTA_UNITS = UNITS_DISPLAY | {"percent": "п. п."}
INDEX_NAMES = {"MI": "Индекс зрелости", **GROUP_NAMES}
CAUTION = "Сравнение описывает наблюдаемые изменения. Для вывода о причинах нужны дополнительные свидетельства."


def display(value, places=3, signed=False):
    if value is None:
        return "—"
    text = num(value, places).rstrip("0").rstrip(",")
    if F(value) and text in ("0", "-0"):
        bound = "0," + "0" * (places - 1) + "1"
        return f"от −{bound} до 0" if F(value) < 0 else f"от 0 до {bound}"
    return ("+" if signed and F(value) > 0 else "") + text.replace("-", "−")


SOURCE_STATUS = {
    "complete": "полностью",
    "partial": "частично",
    "unknown": "охват неизвестен",
    "error": "ошибка",
    "unavailable": "недоступно",
    "not_requested": "не запрошено",
}


def context(side):
    s, p = side.snapshot, side.profile
    selection = {
        "period": "По дате создания PR",
        "explicit_prs": "По номерам PR",
        "educational": "Готовые баллы",
    }[s.selection_kind]
    if s.requested_pr_numbers:
        selection += " · " + ", ".join(map(str, s.requested_pr_numbers))
    horizon = until = None
    if side.window:
        _, end, cut = side.window
        hours = (cut - end).total_seconds() / 3600
        horizon = display(str(abs(hours))) + (
            " ч до конца периода" if hours < 0 else " ч после периода"
        )
        until = instant(min(end, cut)) + (
            " включительно" if cut < end else " исключительно"
        )
    sources = " · ".join(
        f"{level} · {SOURCE_LABELS.get(kind, kind)} — {SOURCE_STATUS.get(status, status)} ×{count}"
        + (f" ({reason})" if reason else "")
        for level, kind, status, reason, count in side.sources
    )
    population = {
        "full_roster": "весь состав",
        "observed_active": "активные участники",
    }.get(p.ru_population, p.ru_population)
    kinds = p.rules.get("frt_event_kinds", [])
    events = ", ".join(
        ACTIONS.get(k, k)
        for k in kinds
        if k != "issue_comment" or p.general_comment_policy == "include"
    )
    participation = " · ".join(
        [
            "Автор исключён" if p.exclude_author else "Автор учтён",
            "Боты исключены" if p.exclude_bots else "Боты учтены",
            "Черновики исключены"
            if p.draft_policy == "exclude"
            else "Черновики учтены",
            "Общие комментарии исключены"
            if p.general_comment_policy == "exclude"
            else "Общие комментарии разрешены",
            "Неизвестный автор исключён"
            if p.unknown_actor_policy == "exclude"
            else "Неизвестный автор ограничивает охват",
            f"Команда — {population}",
            f"События — {events}",
        ]
    )
    return {
        "Расчёт": side.run.id,
        "Снимок": s.id,
        "Исходный расчёт": (side.maturity or {}).get("source_run_id"),
        "Проект": s.repository_full_name or s.educational_source,
        "Ветка": s.target_branch,
        "Начало": s.period_from,
        "Конец": s.period_to,
        "Срез UTC": s.cutoff_at.astimezone(UTC).isoformat() if s.cutoff_at else None,
        "Граница создания UTC": until,
        "Горизонт": horizon,
        "Отбор": selection,
        "Версия отбора": s.selector_version,
        "Основание отбора": {
            "fixture": "Синтетические данные",
            "github": "GitHub",
            "educational": "Учебные данные",
        }[s.origin]
        + (" · имитация" if s.selection_rule.get("demo") else ""),
        "Момент выбора ветки": "Слияние или срез"
        if s.selection_rule.get("branch_at") == "merge_or_cutoff"
        else s.selection_rule.get("branch_at"),
        "Состояние черновика": "На срезе по профилю"
        if s.selection_rule.get("draft_at") == "cutoff_by_profile"
        else s.selection_rule.get("draft_at"),
        "Очередь с": s.selection_rule.get("queue_from"),
        "PR": None if side.study else side.count,
        "Профиль": p.display_name,
        "Версия": p.version_number,
        "ID версии": p.id,
        "Происхождение": p.origin_details,
        "Методика": p.methodology_version,
        "Методика MI": side.methodology,
        "Алгоритм": side.run.engine_version,
        "Участие": None if side.study else participation,
        "Источники": sources,
    }


def fact(side, code):
    metric = side.metrics.get(code)
    rule = side.policy["metrics"][code] if side.policy else None
    d = metric.calculation_details if metric else {}
    unit = d.get("unit", CATALOG[code].unit)
    raw = metric.raw_value if metric else None
    value = F(raw) / (3600 if unit == "seconds" else 1) if raw is not None else None
    status = metric_status(metric) if metric else "Не входила в расчёт"
    coverage = "—"
    if metric and not side.study:
        if d.get("coverage_unit", CATALOG[code].coverage_unit) in {
            "pr",
            "report_pairs",
            "defects",
            "participants",
        }:
            coverage = metric_coverage(metric)
        else:
            coverage = f"{metric.coverage_used} из {metric.coverage_total} {d.get('coverage_unit')}"
    if side.study:
        status = (
            "Готовый балл"
            if side.maturity and side.maturity["rows"][code]["admitted"]
            else "Искусственный пропуск"
        )
    note = d.get("approximation") or ""
    if code == "RU":
        note = {
            "observed_active": "Активные участники",
            "full_roster": "Весь состав команды",
        }.get(d.get("population"), "")
    return {
        "metric": metric,
        "value": value,
        "unit": UNITS_DISPLAY.get(unit, unit),
        "delta_unit": DELTA_UNITS.get(unit, unit),
        "raw_unit": unit,
        "status": status,
        "coverage": coverage,
        "formula": d.get("formula", ""),
        "rule": rule,
        "target": target(rule) if rule else None,
        "bounds": " · ".join(f"{k} = {rule[k]}" for k in FIELDS[rule["kind"]])
        if rule
        else "",
        "substitution": substitution(rule, raw, metric)
        if raw is not None and rule
        else "",
        "note": note,
    }


def prepare(a: Saved, b: Saved | None = None):
    comparison = compare(a, b) if b else None
    sides = []
    for label, side in (("A", a), ("B", b)):
        if side is None:
            continue
        reports = {}
        if side.maturity:
            reports["Исходный"] = side.maturity
        if comparison and comparison.reports:
            reports["Общий"] = comparison.reports[len(sides)]
        sides.append(
            {
                "label": label,
                "saved": side,
                "context": context(side),
                "facts": {code: fact(side, code) for code in CATALOG},
                "reports": reports,
            }
        )
    changes = {}
    if comparison:
        for code, r in comparison.rows.items():
            fa = sides[0]["facts"][code]
            delta = r.fact
            if delta is not None and fa["raw_unit"] == "seconds":
                delta /= 3600
            notes = r.notes.copy()
            if r.score is not None:
                notes.append(
                    "Балл вырос"
                    if r.score > 0
                    else "Балл снизился"
                    if r.score < 0
                    else "Балл не изменился"
                )
                if not b.study and F(b.maturity["rows"][code]["score"]) == 1:
                    notes.append("Цель достигнута в B")
            missing = [
                s["label"] + " · " + s["facts"][code]["status"]
                for s in sides
                if s["facts"][code]["value"] is None
            ]
            excluded = list(
                dict.fromkeys(
                    r.excluded
                    + (
                        [m for m in missing if "Готовый балл" not in m]
                        if r.excluded
                        else []
                    )
                )
            )
            changes[code] = {
                "delta": delta,
                "unit": fa["delta_unit"],
                "relative": r.relative,
                "score": r.score,
                "group": r.group,
                "mi": r.mi,
                "notes": " · ".join(notes),
                "fact_status": "Сопоставимы"
                if delta is not None
                else " · ".join(r.fact_limits + missing),
                "score_status": "Сопоставимы"
                if r.score is not None
                else " · ".join(r.score_limits or ["Нет пары баллов"]),
                "exclusion": " · ".join(excluded)
                or (
                    comparison.index_limits.get("MI", "")
                    if code not in comparison.common
                    else ""
                ),
                "contribution_status": "Группа и MI"
                if r.mi is not None and r.group is not None
                else "Только MI"
                if r.mi is not None
                else "Только группа"
                if r.group is not None
                else "Нет сопоставимого вклада",
                "included": code in comparison.common,
            }
    return {
        "sides": sides,
        "cmp": comparison,
        "changes": changes,
        "index_names": INDEX_NAMES,
        "status_names": STATUS,
        "show": display,
        "caution": CAUTION,
        "thresholds": thresholds,
    }


def html_report(document):
    return (
        templates.env.get_template("reports/analysis.html")
        .render(
            **document,
            offline=True,
            css=(
                (FRONTEND_DIR / "static/css/comparison.css").read_text(encoding="utf-8")
            ),
        )
        .encode("utf-8")
    )


def cell(value):
    if value is None:
        return ""
    if isinstance(value, F):
        # Do not silently turn a small, nonzero observation into zero.
        places = 15
        if value and abs(value) < 1:
            places = max(
                places,
                len(str(value.denominator)) - len(str(abs(value.numerator))) + 15,
            )
        return num(value, places).rstrip("0").rstrip(",")
    if not isinstance(value, str):
        return str(value).replace(".", ",")
    if value.lstrip().lstrip("\ufeff").lstrip().startswith(
        ("=", "+", "-", "@", "＝", "＋", "－", "＠")
    ) or value.startswith(("\t", "\r", "\n")):
        return "'" + value
    return value


def _csv_rows(doc):
    c = doc["cmp"]
    for s in doc["sides"]:
        side = s["saved"]
        base = {
            "Сторона": s["label"],
            **s["context"],
            "Пороги": thresholds(side.policy),
        }
        if c:
            base.update(
                {
                    "Общие метрики": ", ".join(c.common),
                    "Ограничения": " · ".join(c.blockers + c.warnings),
                    "Динамика MI": c.direction,
                    "Интерпретация": doc["caution"],
                }
            )
        for title, report in (s["reports"] or {"Исходный": {}}).items():
            shared = title == "Общий"
            head = base | {"Набор": title}
            if report:
                for key, name in INDEX_NAMES.items():
                    index = report["model"] if key == "MI" else report["groups"][key]
                    if index is None:
                        yield head | {
                            "Код": key,
                            "Показатель": name,
                            "Ограничение индекса": c.index_limits[key],
                        }
                        continue
                    yield head | {
                        "Код": key,
                        "Показатель": name,
                        "Индекс": rational(index["value"]),
                        "Публикация": STATUS[index["status"]],
                        "Полнота": F(index["k"]),
                        "Баллов": index["count"],
                        "Всего": index.get("total", 12),
                        "Минимум": F(index["low"]),
                        "Максимум": F(index["high"]),
                        "Вес группы": rational(index.get("weight")),
                        "Вклад в MI": rational(index.get("contribution")),
                        "Δ индекса": c.deltas.get(key) if shared else None,
                        "Сдвиг к общему набору": c.shifts[key][int(s["label"] == "B")]
                        if shared and key in c.shifts
                        else None,
                        "Ограничение индекса": c.index_limits.get(key) if c else None,
                    }
            for code, f in s["facts"].items():
                row = report.get("rows", {}).get(code, {})
                m = f["metric"]
                rule = f["rule"] or {}
                values = {
                    "Код": code,
                    "Показатель": CATALOG[code].name,
                    "Группа": CATALOG[code].group,
                    "Факт": f["value"],
                    "Единица": f["unit"],
                    "Исходное значение": m.raw_value if m else None,
                    "Исходная единица": m.calculation_details.get(
                        "unit", CATALOG[code].unit
                    )
                    if m
                    else None,
                    "Статус факта": m.raw_status if m else None,
                    "Статус": f["status"],
                    "Охват": f["coverage"],
                    "Статус охвата": m.coverage_status if m else None,
                    "Причина": m.raw_reason if m else None,
                    "Причина охвата": m.coverage_reason if m else None,
                    "Числитель": m.numerator if m else None,
                    "Знаменатель": m.denominator if m else None,
                    "Формула": f["formula"],
                    "Пометка": f["note"],
                    "Цель": f["target"],
                    "Границы": f["bounds"],
                    "Функция": rule.get("kind"),
                    "Подстановка": f["substitution"],
                    "Допуск частичного охвата": rule.get("partial"),
                    "Допущено": row.get("admitted"),
                    "Основание допуска": (
                        "Общий набор" if row["admitted"] else "Исключено"
                    )
                    if shared
                    else row.get("reason"),
                    "Балл": rational(row.get("score")),
                    "Вес внутри группы": rational(row.get("weight")),
                    "Эффективный вес в группе": rational(row.get("group_effective")),
                    "Вклад в группу": rational(row.get("group_contribution")),
                    "Исходный вес в MI": rational(row.get("mi_weight")),
                    "Эффективный вес в MI": rational(row.get("mi_effective")),
                    "Вклад в MI": rational(row.get("mi_contribution")),
                }
                if c:
                    d = doc["changes"][code]
                    values.update(
                        {
                            "Δ факта": d["delta"],
                            "Единица Δ": d["unit"],
                            "Δ относительно A, %": d["relative"],
                            "Δ балла": d["score"],
                            "Δ вклада в группу": d["group"],
                            "Δ вклада в MI": d["mi"],
                            "Сопоставимые вклады": d["contribution_status"],
                            "Сравнение факта": d["fact_status"],
                            "Сравнение балла": d["score_status"],
                            "В общем наборе": d["included"],
                            "Исключение": d["exclusion"],
                            "Динамика": d["notes"],
                        }
                    )
                yield head | values


def thresholds(policy):
    if not policy:
        return "Нет нормализации"
    t = policy["thresholds"]
    return f"Группа от {percent(t['group'])} и {t['metrics']} метрик · MI от {percent(t['model'])} и {t['groups']} групп"


def rational(value):
    return F(value) if value is not None else None


def csv_report(document):
    rows = list(_csv_rows(document))
    output = StringIO(newline="")
    writer = csv.DictWriter(
        output,
        fieldnames=list(dict.fromkeys(k for row in rows for k in row)),
        delimiter=";",
    )
    writer.writeheader()
    writer.writerows({k: cell(v) for k, v in row.items()} for row in rows)
    return output.getvalue().encode("utf-8-sig")
