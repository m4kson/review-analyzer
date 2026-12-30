"""Presentation of stored metric values and decisions. No metric computation."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

from fastapi.templating import Jinja2Templates

from app.db.models import MetricResult
from app.services.metrics.registry import CATALOG, GROUP_NAMES
from app.services.profiles import FIELDS, GROUPS, KINDS, UNITS, number

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"
templates = Jinja2Templates(directory=FRONTEND_DIR / "templates")

SOURCE_LABELS = {
    "team_roster": "Состав команды",
    "defects": "Дефекты",
    "line_log": "Просмотр строк",
    "pr_listing": "Список PR",
    "timeline": "Хронология",
    "detail": "Карточка PR",
    "reviews": "Ревью",
    "review_comments": "Построчные комментарии",
    "issue_comments": "Общие комментарии",
    "commits": "Коммиты",
    "assignments": "Назначения",
    "queue_history": "Очередь",
    "save_pr": "Сохранение PR",
    "codecov": "Получение отчётов Codecov",
    "publish": "Публикация снимка",
    "calculate": "Расчёт метрик и MI",
    "done": "Расчёт готов",
}

REASONS = {
    "verified_pair": "Сопоставимая пара отчётов",
    "first_response": "Первый учтённый отклик",
    "merged": "Слияние подтверждено",
    "last_approval": "Последнее действующее одобрение",
    "reviewed_new_revision": "После запроса доработки проверена другая версия",
    "no_revision_change": "Повторная проверка другой версии не обнаружена",
    "no_change_request": "Не было запроса доработки",
    "no_approval": "Нет одобрения",
    "changes_requested": "Запрошены доработки",
    "approved": "Одобрено без запроса доработки",
    "review": "Выявлено на ревью",
    "production": "Выявлено в эксплуатации",
    "observed_production": "Известен период наблюдения в эксплуатации",
    "distinct_participants": "Уникальные участники",
    "distinct_prs": "Участие в ревью",
    "not_open_or_draft": "Завершён или остаётся черновиком",
    "other_branch": "Другая ветка",
    "awaiting_response": "В очереди на дату среза",
    "already_answered": "Есть отклик",
    "line_coverage": "Просмотр строк подтверждён",
    "empty_diff": "Нет изменённых строк",
    "repeat_view": "Повторный просмотр строки",
    "repeat_participant": "Участник уже учтён",
    "approval_dismissed": "Одобрение отменено",
    "earlier_approval": "Есть более позднее одобрение",
    "not_approval": "Ревью без одобрения",
    "not_in_run": "Нет наблюдения в этом расчёте",
    "no_response": "Нет подходящего отклика при полной истории",
    "incomplete_history": "История неполная. Возможен более ранний отклик",
    "unknown_lifecycle_end": "Неизвестно время закрытия PR",
    "uncertain_response": "Нельзя подтвердить первый отклик",
    "invalid_pr_data": "Недостаточно корректных данных PR",
    "invalid_lifecycle": "Даты жизненного цикла PR противоречат друг другу",
    "missing_created_at": "Неизвестно время создания PR",
    "empty_cohort": "В выборке нет подходящих PR",
    "unknown_cohort": "Состав выборки не установлен",
    "incomplete_listing": "Список PR неполный",
    "queue_history": "PR сохранён только для истории очереди",
    "outside_period": "PR вне периода",
    "created_after_cutoff": "PR создан после среза",
    "unclassified": "Принадлежность к выборке не установлена",
    "draft": "Черновики исключены профилем",
    "unknown_draft": "Неизвестно, был ли PR черновиком",
    "author_excluded": "Исключено действие автора PR",
    "bot_excluded": "Исключено действие бота",
    "action_excluded": "Тип действия исключён профилем",
    "actor_excluded": "Неизвестный участник исключён профилем",
    "unpublished": "Отзыв не опубликован",
    "not_individual": "Действие команды или организации",
    "unknown_actor": "Не удалось установить участника",
    "unknown_publication": "Время публикации не подтверждено",
    "unconfirmed_first": "Первенство отклика не подтверждено",
    "outside_lifecycle": "Вне жизненного цикла PR",
    "later_response": "Первый отклик уже учтён",
}

ACTIONS = {
    "created": "Создан PR",
    "closed": "PR закрыт",
    "merged": "PR влит",
    "reopened": "PR открыт повторно",
    "ready_for_review": "Готов к проверке",
    "converted_to_draft": "Переведён в черновик",
    "base_changed": "Изменена целевая ветка",
    "head_changed": "Обновлён код",
    "issue_comment": "Общий комментарий",
    "review_comment": "Построчный комментарий",
    "review_submitted": "Ревью",
    "review_dismissed": "Ревью отменено",
    "line_viewed": "Просмотр строки",
}


def reason(code: str) -> str:
    return REASONS.get(code) or METRIC_REASONS.get(code) or "Причина не указана"


def duration(seconds: Decimal) -> str:
    """Use whole minutes when possible, preserving fractional seconds otherwise."""
    minutes, rest = divmod(seconds, 60)
    parts = []
    if minutes:
        parts.append(f"{minutes} мин")
    if rest or not minutes:
        value = format(rest.normalize(), "f").replace(".", ",")
        parts.append(f"{value} с")
    return " ".join(parts)


# Explanations for the raw and coverage statuses emitted by the metric services.
METRIC_REASONS = {
    "outside_coverage_cohort": "PR не входит в число слитых PR выбранной когорты",
    "codecov_not_requested": "Источник не запрашивался",
    "codecov_missing": "Отчёт Codecov отсутствует",
    "codecov_pending": "Отчёт Codecov ещё обрабатывается",
    "codecov_failed": "Проверка CI или обработка отчёта завершилась ошибкой",
    "codecov_quota": "Исчерпана квота Codecov",
    "codecov_temporary": "Временный сбой Codecov",
    "codecov_invalid": "Некорректный ответ Codecov",
    "codecov_access": "Нет доступа к отчёту Codecov",
    "codecov_scope": "Не подтверждён состав отчёта Codecov",
    "codecov_sha_mismatch": "SHA в ответе Codecov не совпадает с запросом",
    "codecov_repo_mismatch": "Отчёт другого репозитория",
    "commit_unavailable": "GitHub не подтвердил историю коммита",
    "ambiguous_integration": "Не удалось однозначно определить коммиты до и после интеграции",
    "unknown_report_time": "Доступность отчёта на срезе не подтверждена",
    "missing_diff": "Нет списка изменённых строк",
    "unverified_diff": "Набор изменённых строк не подтверждён",
    "incomplete_line_log": "Журнал просмотра неполный",
    "unmapped_line": "Не удалось связать событие со строкой изменения",
    "not_merged": "PR не слит",
    "incomplete_actions": "История действий неполная",
    "unknown_review_state": "Неизвестен статус ревью",
    "unknown_revision": "Неизвестна версия кода",
    "unknown_review_order": "Неизвестна последовательность ревью",
    "unconfirmed_defect": "Дефект не подтверждён",
    "outside_cohort": "Вне когорты",
    "unknown_production_window": "Неизвестен период наблюдения за эксплуатацией",
    "outside_production_window": "Вне периода наблюдения за эксплуатацией",
    "conflicting_lifecycle": "Противоречие в жизненном цикле PR",
    "unknown_population": "Общий объём данных неизвестен",
    "empty_population": "Нет участников для расчёта",
    "missing_observations": "Есть данные только для части выборки",
    "missing_intervals": "Не для всех PR удалось измерить время",
    "incomplete_history": "История неполная для части PR",
    "zero_denominator": "Нет данных для знаменателя",
    "no_merged_pr": "Нет слитых PR",
    "unknown_merge": "Слияние не подтверждено",
    "unknown_merge_branch": "Неизвестна ветка слияния",
    "different_merge_branch": "Данные о ветке слияния расходятся",
    "invalid_merge_time": "Некорректное время слияния",
    "conflicting_merge": "Данные о слиянии расходятся",
    "no_active_approval": "Нет действующего одобрения",
    "incomplete_reviews": "История ревью неполная",
    "incomplete_dismissals": "История отмен одобрений неполная",
    "ambiguous_dismissal": "Неизвестно, какое одобрение отменено",
    "unknown_approval_state": "Нельзя подтвердить действие одобрения",
    "invalid_dismissal_time": "Отмена предшествует одобрению",
    "defect_register_unavailable": "Нет данных о подтверждённых дефектах",
    "unknown_defect_attribution": "Не удалось связать дефекты с PR",
    "missing_production_history": "Нет данных о наблюдении за эксплуатацией",
    "incomplete_defect_history": "История дефектов неполная",
    "zero_mean": "Средняя нагрузка равна нулю",
    "unknown_roster": "Состав команды не подтверждён",
    "participant_not_in_roster": "В составе команды есть не все участники ревью",
    "incomplete_participation": "История участия неполная",
    "incomplete_queue": "История очереди по ветке неполная",
    "unknown_readiness": "Не для всех PR известна готовность к ревью",
    "missing_line_log": "Нет журнала просмотра строк",
    "incomplete_line_coverage": "Неполные данные о строках или их просмотре",
    "missing_report_pair": "Нет пары отчётов о покрытии",
    "missing_report": "Нет действительного отчёта о покрытии",
    "unverified_integration": "Версии до и после слияния не подтверждены",
    "merge_sha_mismatch": "Версия в отчёте не совпадает с версией слияния",
    "incomparable_reports": "Отчёты о покрытии несопоставимы",
    "report_not_available_at_cutoff": "На дату среза отчёты недоступны",
    "missing": "Нет пары отчётов о покрытии",
    "ambiguous": "Нельзя однозначно выбрать пару отчётов",
    "incomparable": "Отчёты о покрытии несопоставимы",
}
STATUS_LABELS = {
    "source_missing": "Источник данных недоступен",
    "incomplete_source": "Недостаточно данных для расчёта",
    "invalid_data": "Противоречие в исходных данных",
    "no_observation": "Нет подходящих событий",
    "zero_denominator": "Знаменатель равен нулю",
}
RAW_UNITS = {
    "percent": " %",
    "defects_per_100_pr": " на 100 PR",
    "ratio": "",
    "pr_count": " PR",
    "participants_per_pr": " чел. на PR",
    "percentage_points": " п. п.",
}


def metric_value(value: Decimal, unit: str) -> str:
    if unit == "seconds":
        return duration(value)
    # Keep a small non-zero measurement distinguishable from a measured zero.
    rounded = round(value, 3)
    number = format(rounded or value, "f")
    if "." in number:
        number = number.rstrip("0").rstrip(".")
    return number.replace(".", ",") + RAW_UNITS[unit]


def metric_coverage(metric: MetricResult) -> str:
    unit = metric.calculation_details.get(
        "coverage_unit", CATALOG[metric.metric_code].coverage_unit
    )
    used, total = metric.coverage_used, metric.coverage_total
    forms = {
        "pr": ("PR", "PR", "PR"),
        "defects": ("дефект", "дефекта", "дефектов"),
        "participants": ("участник", "участника", "участников"),
        "report_pairs": ("пара отчётов", "пары отчётов", "пар отчётов"),
    }
    one, few, many = forms[unit]
    if total is not None:
        # «из» requires a genitive noun even for a single item.
        noun = few if total % 10 == 1 and total % 100 != 11 else many
        return f"{used} из {total} {noun}"
    noun = many
    if not 11 <= used % 100 <= 14:
        if used % 10 == 1:
            noun = one
        elif 2 <= used % 10 <= 4:
            noun = few
    return f"{used} {noun} · всего неизвестно"


def metric_status(metric: MetricResult) -> str:
    if metric.raw_value is not None:
        if metric.coverage_status == "partial":
            return "Частичный охват"
        if metric.coverage_status == "unknown":
            return REASONS.get(metric.coverage_reason, "Охват неизвестен")
        return "Рассчитано"
    code = metric.raw_reason
    if metric.metric_code == "FRT" and code in REASONS:
        return REASONS[code]
    if code == "zero_denominator":
        return {
            "DDR": "Нет подтверждённых дефектов",
            "BER": "Нет PR с известным наблюдением",
            "RC": "Нет изменённых строк",
        }.get(metric.metric_code, "В выборке нет подходящих PR")
    return (
        METRIC_REASONS.get(code)
        or REASONS.get(code)
        or STATUS_LABELS.get(metric.raw_status, "Нет данных")
    )


@dataclass(frozen=True)
class MetricRow:
    code: str
    name: str
    value: str | None
    coverage: str
    status: str
    note: str | None


def metric_groups(
    metrics: dict[str, MetricResult],
) -> list[tuple[str, str, list[MetricRow]]]:
    """Project saved results in catalog order, without inventing legacy rows."""
    groups = {}
    for code, definition in CATALOG.items():
        if code not in metrics:
            continue
        metric = metrics[code]
        details = metric.calculation_details
        note = details.get("approximation")
        if code == "RU":
            note = {
                "observed_active": "Активные участники",
                "full_roster": "Весь состав команды",
            }.get(details.get("population"))
        value = None
        if metric.raw_value is not None:
            value = metric_value(metric.raw_value, details.get("unit", definition.unit))
        groups.setdefault(definition.group, []).append(
            MetricRow(
                code,
                definition.name,
                value,
                metric_coverage(metric),
                metric_status(metric),
                note,
            )
        )
    return [(key, GROUP_NAMES[key], rows) for key, rows in groups.items()]


def instant(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%d.%m.%Y %H:%M:%S")


templates.env.filters.update(duration=duration, instant=instant, reason=reason)
templates.env.globals["actions"] = ACTIONS


@dataclass
class TimelineEntry:
    at: datetime | None
    title: str
    actor: str
    body: str | None
    note: str | None
    role: str | None
    event_id: int | None
    sha: str | None = None


ROLE_NOTES = {
    "start": "Начало интервала",
    "first_response": "Первый учтённый отклик",
    "last_approval": "Последнее действующее одобрение",
    "merge": "Слияние · конец интервала",
    "changes_requested": "Запрос доработки",
    "later_review": "Последующее ревью другой версии кода",
    "participant_action": "Первое учтённое действие участника",
    "review": "Формальное ревью",
    "viewed_line": "Просмотр изменённой строки",
}
REVIEW_TITLES = {
    "changes_requested": "Запрос доработки",
    "approved": "Одобрение",
    "commented": "Ревью с комментарием",
    "dismissed": "Отменённое ревью",
    "pending": "Неопубликованное ревью",
}


def timeline(
    *, result, card, code, observations, events, actors, links, actor, **_
) -> list[TimelineEntry]:
    """Only mark decisions recorded for the requested observation and PR."""
    rows = []
    unknown = "Участник неизвестен"
    obs = observations.get(code)
    if card.pr_created_at and not any(
        e.event_kind == "created" and e.occurred_at == card.pr_created_at
        for e in events
    ):
        used = code in ("FRT", "RCT") and obs and obs.details.get("start_at")
        rows.append(
            TimelineEntry(
                card.pr_created_at,
                "Создан PR",
                actors.get(card.author_id, unknown),
                None,
                "Начало интервала по карточке PR" if used else "По карточке PR",
                "start" if used else None,
                None,
            )
        )
    if (
        code in ("RCT", "TTM")
        and obs
        and obs.observed_value is not None
        and not any(e.event_kind == "merged" for e in events)
    ):
        rows.append(
            TimelineEntry(
                datetime.fromisoformat(obs.details["merged_at"]),
                "PR влит",
                unknown,
                None,
                "Конец интервала по карточке PR",
                "merge",
                None,
            )
        )
    for event in events:
        link = links.get(event.id)
        role, note = None, None
        if event.occurred_at and event.occurred_at > result.snapshot.cutoff_at:
            note = "После среза · не учитывается"
        elif link:
            if link.disposition == "used" and (not actor or event.actor_id == actor):
                role = link.role
                note = ROLE_NOTES.get(role, "Учтено")
                if code == "TCI" and role == "merge":
                    note = "Интеграция PR · основание TCI"
                elif code == "RB" and role == "first_response":
                    note = "Получен ответ · PR вне очереди"
            elif link.reason_code:
                note = reason(link.reason_code)
            elif actor and event.actor_id != actor:
                note = "Действие другого участника"
            else:
                note = "Контекст · " + reason(obs.reason_code)
        elif code:
            note = f"Не входит в основания {code}"
        title = ACTIONS.get(event.event_kind, "Другое событие")
        if event.event_kind == "review_submitted":
            title = REVIEW_TITLES.get(event.review_state, title)
        if (
            event.event_kind in ("issue_comment", "review_comment")
            and event.actor_id is not None
            and event.actor_id == card.author_id
        ):
            title = "Комментарий автора · " + title.lower()
        rows.append(
            TimelineEntry(
                event.occurred_at,
                title,
                actors.get(event.actor_id, unknown),
                event.body,
                note,
                role,
                event.id,
                event.commit_sha or event.head_sha_after or event.head_sha_before,
            )
        )
    rows.sort(key=lambda row: (row.at is None, row.at))
    return rows


def num(value, places=3):
    if value is None:
        return "—"
    return format(Fraction(value), f".{places}f").replace(".", ",")


def percent(value):
    if value is None:
        return "—"
    exact = Fraction(value) * 100
    rounded = round(exact, 2)
    # A rounded threshold must not suggest a different publication decision.
    prefix = ""
    if rounded in (0, 50, 75, 100) and rounded != exact:
        prefix = "< " if exact < rounded else "> "
    return prefix + num(rounded, 2).rstrip("0").rstrip(",") + " %"


def missing_weights(report):
    """Order gaps by their stored share of the original model."""
    return sorted(
        (
            (c, report["rows"][c]["mi_weight"])
            for c in CATALOG
            if not report["rows"][c]["admitted"]
        ),
        key=lambda item: -Fraction(item[1]),
    )


def target(rule):
    unit = UNITS[rule["unit"]]
    if rule["kind"] == "interval":
        value = f"{rule['A']}–{rule['B']}"
    else:
        value = ("≤ " if rule["kind"] == "decrease" else "≥ ") + rule["T"]
    return value.replace(".", ",") + " " + unit


def substitution(rule, value, metric=None):
    if value is None:
        return "Нет исходного значения"
    x = Fraction(value)
    fact = format(value, "f")
    if "." in fact:
        fact = fact.rstrip("0").rstrip(".")
    if (
        metric is not None
        and metric.metric_code == "TCI"
        and metric.numerator is not None
        and metric.denominator
        and metric.denominator > 1
    ):
        fact = f"({metric.numerator} / {metric.denominator})"
    if rule["unit"] == "hours":
        x /= 3600
        fact = f"({fact} / 3600)"
    limits = {k: number(rule[k]) for k in FIELDS[rule["kind"]]}
    if rule["kind"] == "interval" and limits["A"] <= x <= limits["B"]:
        return f"{rule['A']} ≤ {fact} ≤ {rule['B']} → 1".replace(".", ",")
    if rule["kind"] == "increase" or ("A" in limits and x < limits["A"]):
        low, high = rule["L"], rule.get("T", rule.get("A"))
        formula = f"(x − L) / ({'T' if 'T' in limits else 'A'} − L)"
        expr = f"({fact} − ({low})) / ({high} − ({low}))"
    else:
        low, high = rule.get("T", rule.get("B")), rule["U"]
        formula = f"(U − x) / (U − {'T' if 'T' in limits else 'B'})"
        expr = f"({high} − {fact}) / ({high} − ({low}))"
    return f"{formula} = {expr}".replace(".", ",")


templates.env.filters.update(
    num=num, pct=percent, target=target, substitution=substitution
)
templates.env.globals.update(
    missing_weights=missing_weights,
    functions={
        "increase": "Рост · (x − L) / (T − L)",
        "decrease": "Снижение · (U − x) / (U − T)",
        "interval": "Интервал · 1 на [A, B], слева (x − L) / (A − L), справа (U − x) / (U − B)",
    },
    catalog=CATALOG,
    group_names=GROUP_NAMES,
    group_codes=GROUPS,
    units=UNITS,
    kinds=KINDS,
    bounds=FIELDS,
    sources={
        "RCT": "События слияния в выбранную ветку",
        "FRT": "Публичные отклики и история PR",
        "TTM": "Одобрения, отмены и слияния",
        "DDR": "Реестр подтверждённых дефектов",
        "BER": "Дефекты и наблюдение за эксплуатацией",
        "RR": "Ревью разных версий кода",
        "CAR": "Одобрения и запросы доработки",
        "RU": "Участники и их действия",
        "RB": "Полная история очереди ветки",
        "AR": "Действия участников ревью",
        "RC": "Журнал просмотра и изменённые строки",
        "TCI": "Сопоставимые отчёты до и после слияния",
    },
    admissions={
        "measured": "Полный охват",
        "empty_queue": "Полная история ветки, очередь пуста",
        "partial_allowed": "Профиль допускает частичный охват с исходным весом",
        "partial_excluded": "Профиль исключает частичный охват",
        "unknown_coverage": "Не подтверждён охват",
        "missing": "Нет исходного значения",
        "supplied": "Готовый балл учебного набора",
        "withheld": "Искусственный пропуск",
    },
)


def tci_value(value):
    if value is None:
        return "—"
    return ("+" if value > 0 else "") + metric_value(
        value, "percentage_points"
    ).replace("-", "−")


def tci_context(result):
    from app.integrations.github import parse_repository
    from app.integrations.github_mapping import sha

    snapshot = result.snapshot
    try:
        repo = parse_repository(snapshot.repository_full_name)
    except ValueError:
        repo = None
    remote = (
        repo and snapshot.origin == "github" and not snapshot.selection_rule.get("demo")
    )
    rows = []
    terms = []
    for finding in result.observations["TCI"]:
        obs = finding.observation
        detail = obs.details
        values = []
        for side in ("before", "after"):
            commit = sha(detail.get(side + "_sha"))
            report = detail.get(side) or {}
            amount = detail.get(side + "_percent")
            link = remote and commit
            values.append(
                {
                    "position": side,
                    "commit": commit,
                    "report": report,
                    "id": detail.get(side + "_report_id"),
                    "value": format(Decimal(amount), "f").replace(".", ",") + " %"
                    if amount is not None
                    else "—",
                    "commit_link": f"https://github.com/{repo}/commit/{commit}"
                    if link
                    else None,
                    "report_link": f"https://app.codecov.io/gh/{repo}/commit/{commit}"
                    if link
                    and report.get("provider") == "codecov"
                    and report.get("status") == "valid"
                    else None,
                }
            )
        if obs.observed_value is not None:
            terms.append(str(obs.observed_value).replace(".", ","))
        rows.append({"obs": obs, "sides": values})
    metric = result.metrics["TCI"]
    expression = None
    if terms:
        operands = (
            " + ".join(terms).replace("+ -", "− ")
            if len(terms) <= 8
            else str(metric.numerator).replace(".", ",")
        )
        expression = f"({operands}) / {len(terms)} ≈ {tci_value(metric.raw_value)}"
    return {"pairs": rows, "expression": expression}


templates.env.filters.update(
    tci_value=tci_value,
    moment=lambda text: instant(datetime.fromisoformat(text)) if text else "—",
)
