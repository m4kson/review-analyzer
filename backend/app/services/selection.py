"""Creation cohorts and historical PR state, independent of the evaluation profile."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from app.services.snapshot_data import EventData, PRData


def instant(value) -> datetime | None:
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value)
        except ValueError:
            return None
        if stamp.utcoffset() is not None:
            return stamp.astimezone(UTC)
    return None


@dataclass(frozen=True, kw_only=True)
class Selection:
    branch: str
    period_from: date
    period_to: date
    cutoff_at: datetime
    queue_since: date | None = None

    def __post_init__(self):
        if (
            not self.branch.strip()
            or self.branch != self.branch.strip()
            or any(ord(c) < 32 for c in self.branch)
        ):
            raise ValueError("Укажите целевую ветку")
        if self.period_from > self.period_to or self.period_to == date.max:
            raise ValueError("Некорректный период создания PR")
        if self.queue_since and self.queue_since > self.period_from:
            raise ValueError("История очереди должна начинаться не позднее периода")
        if self.cutoff_at.utcoffset() is None or self.cutoff_at < self.start:
            raise ValueError("Нужен срез с часовым поясом не раньше начала периода")
        object.__setattr__(self, "cutoff_at", self.cutoff_at.astimezone(UTC))

    @property
    def start(self):
        return datetime.combine(self.period_from, time.min, UTC)

    @property
    def end(self):
        return datetime.combine(self.period_to + timedelta(days=1), time.min, UTC)

    @property
    def history_start(self):
        if self.queue_since:
            return datetime.combine(self.queue_since, time.min, UTC)
        return None

    def candidate(self, item: dict) -> bool:
        created = instant(item.get("created_at"))
        if created is None:
            return True
        if created >= self.end or created > self.cutoff_at:
            return False
        if created >= self.start:
            return True
        if self.history_start and created < self.history_start:
            return False
        # The latest close is conclusive only for a PR that is still closed.
        closed = instant(item.get("closed_at"))
        return not (
            item.get("state") == "closed" and closed and closed <= self.cutoff_at
        )

    def scope(self, card: PRData) -> str | None:
        created = card.pr_created_at
        if created and (created >= self.end or created > self.cutoff_at):
            return None
        if card.cutoff_base_ref and card.cutoff_base_ref != self.branch:
            return None
        if created and created < self.start:
            if card.cutoff_state in ("closed", "merged") or (
                self.history_start and created < self.history_start
            ):
                return None
            return "queue_history" if card.cutoff_base_ref else "unclassified"
        if not created or not card.cutoff_base_ref:
            return "unclassified"
        return "cohort"

    def rule(self):
        return {
            "created_from": self.start.isoformat(),
            "created_before": self.end.isoformat(),
            "cutoff_inclusive": self.cutoff_at.isoformat(),
            "truncated": self.cutoff_at < self.end - timedelta(microseconds=1),
            "queue_from": self.history_start.isoformat()
            if self.history_start
            else None,
            "branch_at": "merge_or_cutoff",
            "draft_at": "cutoff_by_profile",
        }


def reconstruct(card: PRData, cutoff: datetime) -> None:
    """Undo post-cutoff transitions. Never infer the old base from the new one."""
    events = card.events
    merged = card.observed_merged_at or next(
        (e.occurred_at for e in events if e.event_kind == "merged" and e.occurred_at),
        None,
    )
    closed = card.observed_closed_at
    state = card.observed_state or "unknown"
    draft, base = card.observed_draft, card.observed_base_ref
    complete = card.sources["timeline"].status == "complete"
    terminal = merged is not None and merged <= cutoff
    branch_at = merged if terminal else cutoff
    reasons = []
    if not complete:
        # Without the timeline, current labels alone cannot prove historical state.
        state, draft, base = "unknown", None, None
        reasons.append("incomplete_timeline")
    if terminal:
        state = "merged"
    elif complete:
        state = _state_at(events, cutoff, state, closed, merged)
    if state == "unknown":
        reasons.append("unknown_lifecycle")

    def undo(kinds: tuple[str, ...], at: datetime):
        changes = [e for e in events if e.event_kind in kinds]
        if any(e.occurred_at is None for e in changes):
            return None
        return sorted(
            (e for e in changes if e.occurred_at > at),
            key=lambda e: e.occurred_at,
            reverse=True,
        )

    moves = undo(("base_changed",), branch_at)
    if moves is None:
        base = None
    elif complete:
        seen = set()
        for change in moves:
            if change.occurred_at in seen or (
                change.base_ref_after and change.base_ref_after != base
            ):
                base = None
                break
            base = change.base_ref_before
            if not base:
                break
            seen.add(change.occurred_at)
    transitions = undo(("converted_to_draft", "ready_for_review"), cutoff)
    if transitions is None:
        draft = None
    elif complete:
        seen = set()
        for change in transitions:
            became_draft = change.event_kind == "converted_to_draft"
            if change.occurred_at in seen or (
                draft is not None and draft != became_draft
            ):
                draft = None
                break
            draft = not became_draft
            seen.add(change.occurred_at)
    if not base:
        reasons.append("unknown_base")
    if draft is None:
        reasons.append("unknown_draft")
    card.cutoff_state, card.cutoff_draft, card.cutoff_base_ref = state, draft, base
    card.cutoff_state_basis = ",".join(reasons) or "card_and_timeline"


def _state_at(events: tuple[EventData, ...], cutoff, observed, closed, merged):
    changes = {}
    for event in events:
        if event.event_kind not in ("closed", "reopened", "merged"):
            continue
        if not event.occurred_at:
            return "unknown"
        changes.setdefault(event.occurred_at, set()).add(event.event_kind)
    if merged:
        changes.setdefault(merged, set()).add("merged")
    if closed:
        changes.setdefault(closed, set()).add("closed")
    state = "open"
    at_cutoff = state
    for at, kinds in sorted(changes.items()):
        if "reopened" in kinds and len(kinds) > 1:
            return "unknown"
        if "merged" in kinds:
            state = "merged"
        elif "reopened" in kinds:
            if state != "closed":
                return "unknown"
            state = "open"
        elif state != "merged":
            state = "closed"
        if at <= cutoff:
            at_cutoff = state
    if state != observed:
        return "unknown"
    return at_cutoff
