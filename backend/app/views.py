"""Presentation of stored FRT values and decisions. No metric computation."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from fastapi.templating import Jinja2Templates

from app.services.calculations import PRResult
from app.services.snapshots import SnapshotHistory

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"
templates = Jinja2Templates(directory=FRONTEND_DIR / "templates")

REASONS = {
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
    return REASONS.get(code, code or "Причина не указана")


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


def timeline(history: SnapshotHistory, pr: PRResult) -> list[TimelineEntry]:
    """Annotate the snapshot chronology only with links from this observation."""
    source = history.prs[pr.selection.pr_number]
    links = {e.link.event_id: e.link for e in pr.events}
    rows = []

    def actor_name(actor_id: int | None) -> str:
        actor = history.actors.get(actor_id)
        if actor is None:
            return "Участник неизвестен"
        return actor.login or actor.display_name or actor.external_key

    start = pr.observation.details.get("start_at")
    if start and not any(link.role == "start" for link in links.values()):
        rows.append(
            TimelineEntry(
                datetime.fromisoformat(start),
                "Создан PR",
                actor_name(source.card.author_id),
                None,
                "Начало интервала по карточке PR",
                "start",
                None,
            )
        )
    for event in source.events:
        link = links.get(event.id)
        role, note = None, None
        if link:
            role = link.role
            if role == "start":
                note = "Начало интервала"
            elif role == "first_response":
                note = "Первый учтённый отклик"
            elif link.reason_code:
                note = reason(link.reason_code)
        elif event.occurred_at and event.occurred_at > history.snapshot.cutoff_at:
            note = "После среза"
        title = ACTIONS.get(event.event_kind, "Другое событие")
        if (
            event.event_kind in ("issue_comment", "review_comment")
            and event.actor_id is not None
            and event.actor_id == source.card.author_id
        ):
            title = "Комментарий автора"
        rows.append(
            TimelineEntry(
                event.occurred_at,
                title,
                actor_name(event.actor_id),
                event.body,
                note,
                role,
                event.id,
            )
        )
    # Keep SnapshotService's tie order when inserting the card-based start.
    if rows and rows[0].event_id is None:
        rows.sort(key=lambda row: (row.at is None, row.at))
    return rows
