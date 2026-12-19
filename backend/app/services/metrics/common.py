"""Raw metric values, traceable operands and shared historical selection."""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from app.db.models import PREvent
from app.services.metrics.frt import (
    FRT,
    SOURCES,
    Activity,
    Evidence,
    Rules,
    action_reason,
    activity,
    calculate_frt,
    covers,
)
from app.services.snapshots import PRHistory, SnapshotHistory

type Number = Decimal | int


@dataclass
class Finding:
    number: int
    value: Number | None
    reason: str
    status: str = "measured"
    links: list[Evidence] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)
    numerator: Number | None = None
    denominator: Number | None = None
    subject: str = "pr"


@dataclass
class Metric:
    rows: list[Finding]
    value: Number | None
    used: int
    total: int | None
    status: str = "measured"
    reason: str | None = None
    numerator: Number | None = None
    denominator: Number | None = None
    details: dict[str, Any] = field(default_factory=dict)
    coverage_reason: str | None = None

    @property
    def coverage_status(self) -> str:
        if self.total is None:
            return "unknown"
        if not self.total:
            return "not_applicable"
        if self.used == self.total:
            return "complete"
        return "partial" if self.used else "unavailable"


def unavailable(
    rows: list[Finding],
    used: int,
    total: int | None,
    reason: str,
    status: str = "incomplete_source",
    **kwargs,
) -> Metric:
    return Metric(rows, None, used, total, status, reason, **kwargs)


def ratio(
    rows: list[Finding],
    used: int,
    total: int | None,
    numerator: Number,
    denominator: int,
    scale: int = 100,
) -> Metric:
    if denominator == 0:
        return unavailable(
            rows,
            used,
            total,
            "zero_denominator",
            "zero_denominator",
            numerator=numerator,
            denominator=0,
        )
    return Metric(
        rows,
        Decimal(numerator) * scale / denominator,
        used,
        total,
        numerator=numerator,
        denominator=denominator,
    )


def cohort_ratio(rows: list[Finding], total: int | None, scale: int = 100) -> Metric:
    """A missing outcome cannot quietly shrink a cohort-wide denominator."""
    known = [r.value for r in rows if r.value is not None]
    if total is None or len(known) != total:
        return unavailable(
            rows,
            len(known),
            total,
            "unknown_cohort" if total is None else "incomplete_history",
            denominator=total,
            details={"known_sum": sum(known)},
        )
    return ratio(rows, len(known), total, sum(known), total, scale)


@dataclass
class ReviewHistory:
    pr: PRHistory
    window: Activity
    reviews: list[PREvent]
    excluded: list[Evidence]
    review_problem: str | None
    participants: dict[int, PREvent]
    participation_links: list[Evidence]
    participation_problem: str | None


def review_history(
    history: SnapshotHistory, pr: PRHistory, rules: Rules
) -> ReviewHistory:
    window = activity(pr, history.snapshot)
    start = pr.card.pr_created_at

    def complete(key):
        return start is not None and covers(pr.sources.get(key), start, window.end)

    participants = {}
    reviews, excluded, links = [], [], []
    review_problem = participation_problem = window.problem
    if not complete("reviews"):
        review_problem = review_problem or "incomplete_reviews"
    if not all(complete(SOURCES[k]) for k in rules.event_kinds):
        participation_problem = participation_problem or "incomplete_actions"
    for event in window.events:
        kind = event.event_kind
        if kind not in SOURCES:
            continue
        reason = (
            "outside_lifecycle"
            if event.id in window.outside
            else action_reason(event, pr.card, history, rules)
        )
        uncertain = reason in ("unknown_actor", "unknown_publication")
        if kind == "review_submitted":
            if reason:
                excluded.append(Evidence(event.id, "review", "excluded", reason))
                if uncertain:
                    review_problem = review_problem or reason
            else:
                reviews.append(event)
        if kind not in rules.event_kinds:
            reason = "action_excluded"
        elif uncertain:
            participation_problem = participation_problem or reason
        if not reason and event.actor_id in participants:
            reason = "repeat_participant"
        if reason:
            links.append(Evidence(event.id, "participant_action", "excluded", reason))
        else:
            participants[event.actor_id] = event
            links.append(Evidence(event.id, "participant_action", "used"))
    return ReviewHistory(
        pr,
        window,
        reviews,
        excluded,
        review_problem,
        participants,
        links,
        participation_problem,
    )


@dataclass
class Context:
    history: SnapshotHistory
    rules: Rules
    frt: FRT
    cohort: dict[int, ReviewHistory]

    @classmethod
    def build(cls, history: SnapshotHistory, rules: Rules) -> "Context":
        frt = calculate_frt(history, rules)
        cohort = {
            n: review_history(history, history.prs[n], rules)
            for n, row in frt.observations.items()
            if row.cohort == "included"
        }
        return cls(history, rules, frt, cohort)

    @property
    def total(self) -> int | None:
        return self.frt.total
