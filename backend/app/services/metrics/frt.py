"""First public response in a ready snapshot. No I/O or display rounding."""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from statistics import median

from app.db.models import (
    PREvent,
    ProfileVersion,
    PRSource,
    Snapshot,
    SnapshotPR,
    SnapshotSource,
)
from app.services.snapshots import PRHistory, SnapshotHistory

SOURCES = {
    "issue_comment": "issue_comments",
    "review_comment": "review_comments",
    "review_submitted": "reviews",
}
METHODOLOGY = "frt-v1"


@dataclass(frozen=True)
class Rules:
    event_kinds: tuple[str, ...]
    exclude_author: bool
    exclude_bots: bool
    unknown_actor_policy: str
    draft_policy: str

    @classmethod
    def from_profile(cls, profile: ProfileVersion) -> "Rules":
        kinds = profile.rules.get("frt_event_kinds")
        if (
            profile.methodology_version != METHODOLOGY
            or profile.general_comment_policy not in ("include", "exclude")
            or profile.unknown_actor_policy not in ("unknown", "exclude")
            or profile.draft_policy not in ("include", "exclude")
            or not isinstance(kinds, list)
            or not all(isinstance(k, str) and k in SOURCES for k in kinds)
        ):
            raise ValueError("Unsupported FRT profile")
        enabled = set(kinds)
        if profile.general_comment_policy == "exclude":
            enabled.discard("issue_comment")
        if not enabled:
            raise ValueError("No response types enabled")
        return cls(
            tuple(sorted(enabled)),
            profile.exclude_author,
            profile.exclude_bots,
            profile.unknown_actor_policy,
            profile.draft_policy,
        )


@dataclass(frozen=True)
class Evidence:
    event_id: int
    role: str
    disposition: str
    reason_code: str | None = None


@dataclass
class Observation:
    status: str
    reason: str
    seconds: Decimal | None = None
    cohort: str = "included"
    links: list[Evidence] = field(default_factory=list)
    missing_sources: list[str] = field(default_factory=list)


@dataclass
class FRT:
    observations: dict[int, Observation]
    seconds: Decimal | None
    status: str
    reason: str | None
    used: int
    total: int | None
    coverage_status: str
    coverage_reason: str | None


def _selection(
    card: SnapshotPR, snapshot: Snapshot, rules: Rules
) -> Observation | None:
    if card.scope == "queue_history":
        return Observation("excluded", "queue_history", cohort="outside_period")
    start = card.pr_created_at
    if start is None:
        cohort = "unknown" if card.scope == "unclassified" else "included"
        return Observation("invalid_data", "missing_created_at", cohort=cohort)
    if not snapshot.period_from <= start.astimezone(UTC).date() <= snapshot.period_to:
        return Observation("excluded", "outside_period", cohort="outside_period")
    if start > snapshot.cutoff_at:
        return Observation("excluded", "created_after_cutoff", cohort="outside_period")
    if card.scope == "unclassified":
        return Observation("incomplete_source", "unclassified", cohort="unknown")
    if rules.draft_policy == "exclude":
        if card.cutoff_draft is None:
            return Observation("incomplete_source", "unknown_draft", cohort="unknown")
        if card.cutoff_draft:
            return Observation("excluded", "draft", cohort="excluded")
    return None


def complete_source(source: PRSource | SnapshotSource | None) -> bool:
    return (
        source is not None
        and source.status == "complete"
        and (
            source.expected_count is None
            or source.expected_count == source.collected_count
        )
    )


def covers(
    source: PRSource | SnapshotSource | None, start: datetime, end: datetime
) -> bool:
    return (
        complete_source(source)
        and (source.observation_from is None or source.observation_from <= start)
        and (source.observation_through is None or source.observation_through >= end)
    )


def action_reason(
    event: PREvent, card: SnapshotPR, history: SnapshotHistory, rules: Rules
) -> str | None:
    if event.review_state == "pending":
        return "unpublished"
    if (
        rules.exclude_author
        and event.actor_id is not None
        and event.actor_id == card.author_id
    ):
        return "author_excluded"
    actor = history.actors.get(event.actor_id)
    if actor and actor.actor_kind in ("team", "organization"):
        return "not_individual"
    if actor and actor.actor_kind == "bot" and rules.exclude_bots:
        return "bot_excluded"
    if (
        not actor
        or actor.actor_kind == "unknown"
        or (rules.exclude_author and card.author_id is None)
    ):
        return (
            "unknown_actor"
            if rules.unknown_actor_policy == "unknown"
            else "actor_excluded"
        )
    if event.time_basis not in ("published", "verified") or event.occurred_at is None:
        return "unknown_publication"
    return None


@dataclass
class Activity:
    """One historical window for response, participation and review evidence."""

    end: datetime
    merged: datetime | None
    events: list[PREvent] = field(default_factory=list)
    outside: set[int] = field(default_factory=set)
    problem: str | None = None


def activity(pr: PRHistory, snapshot: Snapshot) -> Activity:
    card = pr.card
    start, cutoff = card.pr_created_at, snapshot.cutoff_at
    if start is None:
        return Activity(cutoff, None, problem="missing_created_at")
    merged = card.observed_merged_at
    if merged and merged > cutoff:
        merged = None
    end = merged or cutoff
    if end < start or (card.observed_closed_at and card.observed_closed_at < start):
        return Activity(end, None, problem="invalid_lifecycle")

    # Merge the card's close time with the ordered timeline. A subsequent
    # reopening resumes the same PR, without resetting its creation time.
    card_close = card.observed_closed_at
    closed = None
    window = Activity(end, merged)
    for event in pr.events:  # SnapshotService orders by publication time, then id.
        at, kind = event.occurred_at, event.event_kind
        if at is not None and at > cutoff:
            continue
        if at is not None and start <= at <= end:
            if card_close and at >= card_close:
                closed = closed or card_close
                card_close = None
            if kind == "merged":
                merged = end = at
            elif kind == "closed":
                closed = min(closed, at) if closed else at
            elif kind == "reopened" and closed and at >= closed:
                closed = None
        window.events.append(event)
        if at is not None and (at < start or at > end or (closed and at > closed)):
            window.outside.add(event.id)
    if card_close and card_close <= end:
        closed = closed or card_close
    window.end = closed or end
    window.merged = merged
    if closed and merged and closed < merged:
        window.problem = "invalid_lifecycle"
    if not merged and not closed and card.cutoff_state in ("closed", "merged"):
        window.problem = "unknown_lifecycle_end"
    return window


def first_response(
    pr: PRHistory, history: SnapshotHistory, rules: Rules, window: Activity
) -> Observation:
    start = pr.card.pr_created_at
    if window.problem in ("invalid_lifecycle", "missing_created_at"):
        return Observation("invalid_data", window.problem)
    links = []
    first = None
    uncertain = []
    for event in window.events:
        at, kind = event.occurred_at, event.event_kind
        if kind == "created" and at == start:
            links.append(Evidence(event.id, "start", "used"))
        if kind not in SOURCES:
            continue
        if event.id in window.outside:
            reason = "outside_lifecycle"
        elif kind not in rules.event_kinds:
            reason = "action_excluded"
        else:
            reason = action_reason(event, pr.card, history, rules)
        if reason in ("unknown_publication", "unknown_actor"):
            uncertain.append(event)
            links.append(Evidence(event.id, "response", "context", reason))
        elif reason:
            links.append(Evidence(event.id, "response", "excluded", reason))
        elif first is None:
            first = event
        else:
            links.append(Evidence(event.id, "response", "excluded", "later_response"))

    through = first.occurred_at if first else window.end
    missing = [
        SOURCES[k]
        for k in rules.event_kinds
        if not covers(pr.sources.get(SOURCES[k]), start, through)
    ]
    problem = window.problem
    if any(
        not first or e.occurred_at is None or e.occurred_at < through for e in uncertain
    ):
        problem = "uncertain_response"
    if missing:
        problem = "incomplete_history"
    # No missing action can precede a verified response at creation.
    if problem and not (first and through == start):
        if first:
            links.append(Evidence(first.id, "response", "context", "unconfirmed_first"))
        return Observation(
            "incomplete_source", problem, links=links, missing_sources=missing
        )
    if first is None:
        return Observation("no_observation", "no_response", links=links)
    links.append(Evidence(first.id, "first_response", "used"))
    delta = through.astimezone(UTC) - start.astimezone(UTC)
    seconds = Decimal(delta // timedelta(microseconds=1)) / 1_000_000
    return Observation("measured", "first_response", seconds, links=links)


def calculate_frt(history: SnapshotHistory, rules: Rules) -> FRT:
    observations = {
        n: _selection(pr.card, history.snapshot, rules)
        or first_response(pr, history, rules, activity(pr, history.snapshot))
        for n, pr in history.prs.items()
    }
    rows = list(observations.values())
    values = [o.seconds for o in rows if o.seconds is not None]
    used = len(values)
    total = sum(o.cohort == "included" for o in rows)
    listing = history.sources.get("pr_listing")
    if not complete_source(listing):
        total, coverage, limitation = None, "unknown", "incomplete_listing"
    elif any(o.cohort == "unknown" for o in rows):
        total, coverage, limitation = None, "unknown", "unknown_cohort"
    elif not total:
        coverage, limitation = "not_applicable", "empty_cohort"
    elif used < total:
        coverage, limitation = "partial" if used else "unavailable", "missing_intervals"
    else:
        coverage, limitation = "complete", None

    if values:
        status, reason = "measured", None
    elif total is None or any(o.status == "incomplete_source" for o in rows):
        status, reason = (
            "incomplete_source",
            limitation if total is None else "incomplete_history",
        )
    elif any(o.status == "invalid_data" for o in rows):
        status, reason = "invalid_data", "invalid_pr_data"
    else:
        status, reason = "no_observation", "no_response" if total else "empty_cohort"
    return FRT(
        observations,
        median(values) if values else None,
        status,
        reason,
        used,
        total,
        coverage,
        limitation,
    )
