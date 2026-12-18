"""Prepared PR history. All instants must be timezone-aware.

Actors are referenced by external_key within this input. Event references
use (source_kind, source_key) within the same PR, in either input order.
Only sanitized API data belongs in payloads, checkpoints and diagnostics.
"""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any, Literal

SNAPSHOT_SOURCES = (
    "pr_listing",
    "queue_history",
    "team_roster",
    "defects",
    "line_log",
    "codecov",
)


@dataclass(kw_only=True)
class RepositoryData:
    github_id: int
    owner_login: str
    name: str
    html_url: str
    last_observed_at: datetime
    default_branch: str | None = None


@dataclass(kw_only=True)
class SourceData:
    """A complete source with zero items represents a successful empty response."""

    status: Literal[
        "complete", "partial", "unavailable", "not_requested", "error", "unknown"
    ]
    collected_count: int = 0
    expected_count: int | None = None
    observation_from: datetime | None = None
    observation_through: datetime | None = None
    collected_at: datetime | None = None
    reason_code: str | None = None
    reason_detail: str | None = None
    checkpoint: dict[str, Any] = field(default_factory=dict)
    source_details: dict[str, Any] = field(default_factory=dict)


@dataclass(kw_only=True)
class ActorData:
    external_key: str
    actor_kind: str
    classification_basis: str
    observed_at: datetime
    github_id: int | None = None
    login: str | None = None
    display_name: str | None = None
    raw_payload: dict[str, Any] = field(default_factory=dict)


@dataclass(kw_only=True)
class EventData:
    source_kind: str
    source_key: str
    event_kind: str
    occurred_at: datetime | None
    time_basis: Literal["published", "lifecycle", "verified", "unknown"]
    observed_at: datetime
    raw_payload: dict[str, Any]
    actor_key: str | None = None
    related_event: tuple[str, str] | None = None
    review_state: str | None = None
    commit_sha: str | None = None
    head_sha_before: str | None = None
    head_sha_after: str | None = None
    base_ref_before: str | None = None
    base_ref_after: str | None = None
    body: str | None = None
    html_url: str | None = None


@dataclass(kw_only=True)
class PRData:
    pr_number: int
    scope: Literal["cohort", "queue_history", "unclassified"]
    observed_at: datetime
    cutoff_state: str
    sources: dict[str, SourceData]
    events: tuple[EventData, ...] = ()
    author_key: str | None = None
    pr_created_at: datetime | None = None
    github_id: int | None = None
    scope_reason: str | None = None
    title: str | None = None
    html_url: str | None = None
    observed_state: str | None = None
    observed_draft: bool | None = None
    observed_closed_at: datetime | None = None
    observed_merged_at: datetime | None = None
    observed_base_ref: str | None = None
    observed_head_ref: str | None = None
    observed_head_sha: str | None = None
    observed_base_sha: str | None = None
    observed_merge_sha: str | None = None
    cutoff_draft: bool | None = None
    cutoff_base_ref: str | None = None
    cutoff_state_basis: str | None = None
    raw_payload: dict[str, Any] = field(default_factory=dict)


@dataclass(kw_only=True)
class SnapshotData:
    """Inclusive UTC creation dates. Omitted snapshot sources have unknown coverage."""

    repository: RepositoryData
    target_branch: str
    period_from: date
    period_to: date
    cutoff_at: datetime
    origin: Literal["github", "fixture"]
    selection_kind: Literal["period", "explicit_prs"]
    selector_version: str
    sources: dict[str, SourceData]
    actors: tuple[ActorData, ...] = ()
    prs: tuple[PRData, ...] = ()
    requested_pr_numbers: tuple[int, ...] | None = None
    selection_rule: dict[str, Any] = field(default_factory=dict)
    codecov_requested: bool = False
    collection_started_at: datetime | None = None


def _check_times(item: object) -> None:
    for name, value in vars(item).items():
        if isinstance(value, datetime) and value.utcoffset() is None:
            raise ValueError(f"{name} must include a UTC offset")


def _check_sources(sources: dict[str, SourceData]) -> None:
    for kind, source in sources.items():
        _check_times(source)
        if source.status == "pending":
            raise ValueError(f"Unfinished source: {kind}")
        if source.status != "complete" and not (source.reason_code or "").strip():
            raise ValueError(f"Missing reason for {kind}")


def validate_snapshot(data: SnapshotData) -> None:
    _check_times(data)
    _check_times(data.repository)
    _check_sources(data.sources)
    if "pr_listing" not in data.sources:
        raise ValueError("An explicit pr_listing status is required")
    if unknown := data.sources.keys() - set(SNAPSHOT_SOURCES):
        raise ValueError(f"Unknown snapshot sources: {sorted(unknown)}")
    numbers = data.requested_pr_numbers or ()
    requested = set(numbers)
    if data.selection_kind == "explicit_prs":
        if not requested or min(requested) <= 0 or len(requested) != len(numbers):
            raise ValueError("Expected unique positive PR numbers")
    elif data.requested_pr_numbers is not None:
        raise ValueError("A period selection cannot request individual PRs")

    if (
        requested
        and data.sources["pr_listing"].status == "complete"
        and requested - {pr.pr_number for pr in data.prs}
    ):
        raise ValueError("Complete listing omits requested PRs")

    for actor in data.actors:
        _check_times(actor)
    for pr in data.prs:
        _check_times(pr)
        _check_sources(pr.sources)
        if requested and pr.scope != "queue_history" and pr.pr_number not in requested:
            raise ValueError(f"PR #{pr.pr_number} was not requested")
        if pr.pr_created_at is not None:
            created = pr.pr_created_at.astimezone(UTC).date()
            if (
                pr.scope == "cohort"
                and not data.period_from <= created <= data.period_to
            ):
                raise ValueError(f"PR #{pr.pr_number} is outside the period")
            if pr.scope == "queue_history" and created >= data.period_from:
                raise ValueError(f"PR #{pr.pr_number} is not historical")
        for event in pr.events:
            _check_times(event)
