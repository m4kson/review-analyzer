from datetime import date, datetime
from decimal import Decimal
from typing import Any, ClassVar
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, DOMAIN, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    type_annotation_map: ClassVar = {
        int: BigInteger,
        str: Text,
        datetime: DateTime(timezone=True),
        dict[str, Any]: JSONB,
    }


COMMIT_SHA = DOMAIN(
    "commit_sha",
    Text,
    check="value ~ '^([0-9a-f]{40}|[0-9a-f]{64})$'",
    metadata=Base.metadata,
)
SOURCE_STATUS = DOMAIN(
    "source_status",
    Text,
    check="value in ('pending', 'complete', 'partial', 'unavailable', 'not_requested', 'error', 'unknown')",
    metadata=Base.metadata,
)


class Repository(Base):
    __tablename__ = "repositories"

    id: Mapped[int] = mapped_column(Identity(always=True), primary_key=True)
    github_id: Mapped[int] = mapped_column(unique=True)
    owner_login: Mapped[str] = mapped_column()
    name: Mapped[str] = mapped_column()
    html_url: Mapped[str]
    default_branch: Mapped[str | None]
    last_observed_at: Mapped[datetime]

    __table_args__ = (
        CheckConstraint("github_id > 0"),
        Index("repositories_name_idx", func.lower(owner_login), func.lower(name)),
    )


class Snapshot(Base):
    __tablename__ = "snapshots"

    id: Mapped[int] = mapped_column(Identity(always=True), primary_key=True)
    repository_id: Mapped[int | None] = mapped_column(ForeignKey("repositories.id"))
    repository_full_name: Mapped[str | None]
    target_branch: Mapped[str | None]
    period_from: Mapped[date | None]
    period_to: Mapped[date | None]
    cutoff_at: Mapped[datetime | None]
    origin: Mapped[str]
    selection_kind: Mapped[str]
    requested_pr_numbers: Mapped[list[int] | None] = mapped_column(ARRAY(BigInteger))
    selector_version: Mapped[str]
    selection_rule: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'"))
    codecov_requested: Mapped[bool] = mapped_column(server_default=text("false"))
    educational_source: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default=text("'building'"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    collection_started_at: Mapped[datetime | None]
    finalized_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint("origin in ('github', 'fixture', 'educational')"),
        CheckConstraint("selection_kind in ('period', 'explicit_prs', 'educational')"),
        CheckConstraint("jsonb_typeof(selection_rule) = 'object'"),
        CheckConstraint("status in ('building', 'ready', 'failed')"),
        CheckConstraint("(status = 'ready') = (finalized_at is not null)"),
        CheckConstraint("finalized_at is null or finalized_at >= created_at"),
        CheckConstraint(
            "collection_started_at is null or finalized_at is null or finalized_at >= "
            "collection_started_at"
        ),
        CheckConstraint(
            " (origin = 'educational' and selection_kind = 'educational' and "
            "educational_source is not null and repository_id is null and "
            "repository_full_name is null and target_branch is null and period_from is "
            "null and period_to is null and cutoff_at is null and not "
            "codecov_requested) or (origin in ('github', 'fixture') and selection_kind "
            "in ('period', 'explicit_prs') and educational_source is null and "
            "repository_id is not null and repository_full_name is not null and "
            "target_branch is not null and period_from is not null and period_to is not "
            "null and period_from <= period_to and cutoff_at is not null and cutoff_at "
            ">= (period_from::timestamp at time zone 'UTC'))"
        ),
        CheckConstraint(
            "(selection_kind = 'explicit_prs' and requested_pr_numbers is not null and "
            "cardinality(requested_pr_numbers) > 0) or (selection_kind <> "
            "'explicit_prs' and requested_pr_numbers is null)"
        ),
        Index(
            "snapshots_repository_period_idx",
            "repository_id",
            "target_branch",
            "period_from",
            "period_to",
            created_at.desc(),
        ),
    )


class SourceCoverage:
    status: Mapped[str] = mapped_column(SOURCE_STATUS)
    expected_count: Mapped[int | None]
    collected_count: Mapped[int] = mapped_column(server_default=text("0"))
    observation_from: Mapped[datetime | None]
    observation_through: Mapped[datetime | None]
    collected_at: Mapped[datetime | None]
    reason_code: Mapped[str | None]
    reason_detail: Mapped[str | None]
    checkpoint: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'"))
    source_details: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'"))


def source_checks() -> tuple[CheckConstraint, ...]:
    return (
        CheckConstraint("expected_count >= 0"),
        CheckConstraint("collected_count >= 0"),
        CheckConstraint("jsonb_typeof(checkpoint) = 'object'"),
        CheckConstraint("jsonb_typeof(source_details) = 'object'"),
        CheckConstraint("expected_count is null or collected_count <= expected_count"),
        CheckConstraint(
            "observation_from is null or observation_through is null or "
            "observation_from <= observation_through"
        ),
        CheckConstraint("status in ('pending', 'complete') or reason_code is not null"),
    )


class SnapshotSource(SourceCoverage, Base):
    __tablename__ = "snapshot_sources"

    snapshot_id: Mapped[int] = mapped_column(
        ForeignKey("snapshots.id"), primary_key=True
    )
    source_kind: Mapped[str] = mapped_column(primary_key=True)

    __table_args__ = (
        CheckConstraint(
            "source_kind in ('pr_listing', 'queue_history', 'team_roster', 'defects', "
            "'line_log', 'codecov')"
        ),
        *source_checks(),
    )


class SnapshotActor(Base):
    __tablename__ = "snapshot_actors"

    snapshot_id: Mapped[int] = mapped_column(
        ForeignKey("snapshots.id"), primary_key=True
    )
    id: Mapped[int] = mapped_column(Identity(always=True), primary_key=True)
    external_key: Mapped[str]
    github_id: Mapped[int | None]
    login: Mapped[str | None]
    display_name: Mapped[str | None]
    actor_kind: Mapped[str]
    observed_at: Mapped[datetime]
    classification_basis: Mapped[str]
    raw_payload: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'"))

    __table_args__ = (
        CheckConstraint("github_id > 0"),
        CheckConstraint(
            "actor_kind in ('human', 'bot', 'team', 'organization', 'unknown')"
        ),
        CheckConstraint("jsonb_typeof(raw_payload) = 'object'"),
        UniqueConstraint("snapshot_id", "external_key"),
    )


class SnapshotPR(Base):
    __tablename__ = "snapshot_prs"

    snapshot_id: Mapped[int] = mapped_column(
        ForeignKey("snapshots.id"), primary_key=True
    )
    pr_number: Mapped[int] = mapped_column(primary_key=True)
    github_id: Mapped[int | None]
    scope: Mapped[str]
    scope_reason: Mapped[str | None]
    title: Mapped[str | None]
    html_url: Mapped[str | None]
    author_id: Mapped[int | None]
    pr_created_at: Mapped[datetime | None]
    observed_at: Mapped[datetime]
    observed_state: Mapped[str | None]
    observed_draft: Mapped[bool | None]
    observed_closed_at: Mapped[datetime | None]
    observed_merged_at: Mapped[datetime | None]
    observed_base_ref: Mapped[str | None]
    observed_head_ref: Mapped[str | None]
    observed_head_sha: Mapped[str | None] = mapped_column(COMMIT_SHA)
    observed_base_sha: Mapped[str | None] = mapped_column(COMMIT_SHA)
    observed_merge_sha: Mapped[str | None] = mapped_column(COMMIT_SHA)
    cutoff_state: Mapped[str]
    cutoff_draft: Mapped[bool | None]
    cutoff_base_ref: Mapped[str | None]
    cutoff_state_basis: Mapped[str | None]
    raw_payload: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'"))

    __table_args__ = (
        CheckConstraint("pr_number > 0"),
        CheckConstraint("github_id > 0"),
        CheckConstraint("scope in ('cohort', 'queue_history', 'unclassified')"),
        CheckConstraint("observed_state in ('open', 'closed', 'merged')"),
        CheckConstraint("cutoff_state in ('open', 'closed', 'merged', 'unknown')"),
        CheckConstraint("jsonb_typeof(raw_payload) = 'object'"),
        UniqueConstraint("snapshot_id", "github_id"),
        ForeignKeyConstraint(
            ["snapshot_id", "author_id"],
            ["snapshot_actors.snapshot_id", "snapshot_actors.id"],
            name="snapshot_prs_author_id_fk",
        ),
        CheckConstraint("scope <> 'unclassified' or scope_reason is not null"),
        Index(
            "snapshot_prs_scope_created_idx",
            "snapshot_id",
            "scope",
            "pr_created_at",
            "pr_number",
        ),
        Index("snapshot_prs_author_idx", "snapshot_id", "author_id"),
        Index("snapshot_prs_state_idx", "snapshot_id", "cutoff_state", "cutoff_draft"),
    )


class PRSource(SourceCoverage, Base):
    __tablename__ = "pr_sources"

    snapshot_id: Mapped[int] = mapped_column(primary_key=True)
    pr_number: Mapped[int] = mapped_column(primary_key=True)
    source_kind: Mapped[str] = mapped_column(primary_key=True)

    __table_args__ = (
        CheckConstraint(
            "source_kind in ('detail', 'timeline', 'reviews', 'issue_comments', "
            "'review_comments', 'commits', 'assignments', 'defects', 'line_log', "
            "'codecov')"
        ),
        *source_checks(),
        ForeignKeyConstraint(
            ["snapshot_id", "pr_number"],
            ["snapshot_prs.snapshot_id", "snapshot_prs.pr_number"],
        ),
    )


class PREvent(Base):
    __tablename__ = "pr_events"

    snapshot_id: Mapped[int] = mapped_column(primary_key=True)
    pr_number: Mapped[int] = mapped_column(primary_key=True)
    id: Mapped[int] = mapped_column(Identity(always=True), primary_key=True)
    source_kind: Mapped[str]
    source_key: Mapped[str]
    event_kind: Mapped[str]
    actor_id: Mapped[int | None]
    occurred_at: Mapped[datetime | None]
    time_basis: Mapped[str]
    observed_at: Mapped[datetime]
    review_state: Mapped[str | None]
    related_event_id: Mapped[int | None]
    commit_sha: Mapped[str | None] = mapped_column(COMMIT_SHA)
    head_sha_before: Mapped[str | None] = mapped_column(COMMIT_SHA)
    head_sha_after: Mapped[str | None] = mapped_column(COMMIT_SHA)
    base_ref_before: Mapped[str | None]
    base_ref_after: Mapped[str | None]
    diff_line_id: Mapped[int | None]
    body: Mapped[str | None]
    html_url: Mapped[str | None]
    raw_payload: Mapped[dict[str, Any]]

    __table_args__ = (
        CheckConstraint(
            "event_kind in ('created', 'closed', 'reopened', 'merged', "
            "'ready_for_review', 'converted_to_draft', 'base_changed', 'head_changed', "
            "'review_submitted', 'review_dismissed', 'issue_comment', 'review_comment', "
            "'line_viewed', 'other')"
        ),
        CheckConstraint(
            "time_basis in ('published', 'lifecycle', 'verified', 'unknown')"
        ),
        CheckConstraint(
            "review_state in ('approved', 'changes_requested', 'commented', "
            "'dismissed', 'pending', 'unknown')"
        ),
        CheckConstraint("jsonb_typeof(raw_payload) = 'object'"),
        UniqueConstraint("snapshot_id", "pr_number", "source_kind", "source_key"),
        ForeignKeyConstraint(
            ["snapshot_id", "pr_number"],
            ["snapshot_prs.snapshot_id", "snapshot_prs.pr_number"],
        ),
        ForeignKeyConstraint(
            ["snapshot_id", "actor_id"],
            ["snapshot_actors.snapshot_id", "snapshot_actors.id"],
            name="pr_events_actor_id_fk",
        ),
        ForeignKeyConstraint(
            ["snapshot_id", "pr_number", "related_event_id"],
            ["pr_events.snapshot_id", "pr_events.pr_number", "pr_events.id"],
        ),
        CheckConstraint("diff_line_id is null", name="pr_events_diff_line_pending"),
        CheckConstraint("(occurred_at is null) = (time_basis = 'unknown')"),
        CheckConstraint(
            "(event_kind = 'review_submitted') = (review_state is not null)"
        ),
        CheckConstraint("diff_line_id is null or event_kind = 'line_viewed'"),
        CheckConstraint("related_event_id is null or related_event_id <> id"),
        Index(
            "pr_events_chronology_idx", "snapshot_id", "pr_number", "occurred_at", "id"
        ),
        Index("pr_events_actor_idx", "snapshot_id", "actor_id", "pr_number"),
        Index("pr_events_related_idx", "snapshot_id", "pr_number", "related_event_id"),
        Index("pr_events_diff_line_idx", "snapshot_id", "pr_number", "diff_line_id"),
    )


# Raw FRT uses the profile and audit subset of the MVP schema (D and E).
FINITE_NUMERIC = DOMAIN(
    "finite_numeric",
    Numeric,
    check="value not in ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric)",
    metadata=Base.metadata,
)


class MethodologyVersion(Base):
    __tablename__ = "methodology_versions"

    version: Mapped[str] = mapped_column(primary_key=True)
    source_ref: Mapped[str]
    description: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class EvaluationProfile(Base):
    __tablename__ = "evaluation_profiles"

    id: Mapped[int] = mapped_column(Identity(always=True), primary_key=True)
    name: Mapped[str]
    description: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ProfileVersion(Base):
    __tablename__ = "profile_versions"

    id: Mapped[int] = mapped_column(Identity(always=True), primary_key=True)
    profile_id: Mapped[int] = mapped_column(ForeignKey("evaluation_profiles.id"))
    version_number: Mapped[int] = mapped_column(Integer)
    display_name: Mapped[str]
    methodology_version: Mapped[str] = mapped_column(
        ForeignKey("methodology_versions.version")
    )
    origin: Mapped[str]
    origin_details: Mapped[str]
    status: Mapped[str]
    draft_policy: Mapped[str]
    exclude_author: Mapped[bool]
    exclude_bots: Mapped[bool]
    general_comment_policy: Mapped[str]
    unknown_actor_policy: Mapped[str]
    ru_population: Mapped[str]
    rules: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    published_at: Mapped[datetime | None]

    __table_args__ = (
        UniqueConstraint("profile_id", "version_number"),
        UniqueConstraint("id", "methodology_version"),
        CheckConstraint("version_number > 0"),
        CheckConstraint(
            "origin in ('demonstration','team_agreement','calibrated','educational')"
        ),
        CheckConstraint("status in ('draft','published')"),
        CheckConstraint("(status = 'published') = (published_at is not null)"),
        CheckConstraint("draft_policy in ('include','exclude')"),
        CheckConstraint("ru_population in ('observed_active','full_roster')"),
        CheckConstraint("jsonb_typeof(rules) = 'object'"),
        Index("profile_versions_methodology_idx", "methodology_version"),
    )


class AnalysisRun(Base):
    __tablename__ = "analysis_runs"

    id: Mapped[int] = mapped_column(Identity(always=True), primary_key=True)
    request_key: Mapped[UUID] = mapped_column(unique=True)
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("snapshots.id"))
    profile_version_id: Mapped[int] = mapped_column(ForeignKey("profile_versions.id"))
    engine_version: Mapped[str]
    status: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    error_code: Mapped[str | None]
    error_detail: Mapped[str | None]

    __table_args__ = (
        UniqueConstraint("id", "snapshot_id"),
        UniqueConstraint("id", "profile_version_id"),
        CheckConstraint("status in ('queued','running','succeeded','failed')"),
        CheckConstraint("started_at >= created_at"),
        CheckConstraint("finished_at >= started_at"),
        CheckConstraint(
            "(status in ('succeeded','failed')) = (finished_at is not null)"
        ),
        CheckConstraint("status <> 'failed' or error_code is not null"),
        Index("analysis_runs_snapshot_idx", "snapshot_id", created_at.desc()),
        Index("analysis_runs_profile_idx", "profile_version_id", created_at.desc()),
    )


class CalculationPR(Base):
    __tablename__ = "calculation_prs"

    run_id: Mapped[int] = mapped_column(primary_key=True)
    snapshot_id: Mapped[int]
    pr_number: Mapped[int] = mapped_column(primary_key=True)
    cohort_status: Mapped[str]
    cohort_reason: Mapped[str | None]

    __table_args__ = (
        UniqueConstraint("run_id", "snapshot_id", "pr_number"),
        ForeignKeyConstraint(
            ["run_id", "snapshot_id"], ["analysis_runs.id", "analysis_runs.snapshot_id"]
        ),
        ForeignKeyConstraint(
            ["snapshot_id", "pr_number"],
            ["snapshot_prs.snapshot_id", "snapshot_prs.pr_number"],
        ),
        CheckConstraint(
            "cohort_status in ('included','excluded','unknown','outside_period')"
        ),
        CheckConstraint("cohort_status = 'included' or cohort_reason is not null"),
        Index("calculation_prs_snapshot_pr_idx", "snapshot_id", "pr_number"),
    )


class MetricResult(Base):
    __tablename__ = "metric_results"

    run_id: Mapped[int] = mapped_column(primary_key=True)
    profile_version_id: Mapped[int]
    metric_code: Mapped[str] = mapped_column(primary_key=True)
    raw_value: Mapped[Decimal | None] = mapped_column(FINITE_NUMERIC)
    raw_status: Mapped[str]
    raw_reason: Mapped[str | None]
    coverage_status: Mapped[str]
    coverage_used: Mapped[int]
    coverage_total: Mapped[int | None]
    coverage_reason: Mapped[str | None]
    calculation_details: Mapped[dict[str, Any]]

    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "profile_version_id"],
            ["analysis_runs.id", "analysis_runs.profile_version_id"],
        ),
        CheckConstraint("metric_code = 'FRT'", name="metric_results_frt_only"),
        CheckConstraint(
            "raw_status in ('measured','no_observation','incomplete_source','invalid_data')"
        ),
        CheckConstraint("(raw_status = 'measured') = (raw_value is not null)"),
        CheckConstraint("raw_value >= 0"),
        CheckConstraint("raw_status = 'measured' or raw_reason is not null"),
        CheckConstraint(
            "coverage_status in ('complete','partial','unknown','unavailable','not_applicable')"
        ),
        CheckConstraint("coverage_used >= 0 and coverage_used <= coverage_total"),
        CheckConstraint(
            "coverage_status <> 'complete' or (coverage_total is not null and coverage_used = coverage_total)"
        ),
        CheckConstraint("coverage_status = 'complete' or coverage_reason is not null"),
        CheckConstraint("jsonb_typeof(calculation_details) = 'object'"),
        Index("metric_results_profile_metric_idx", "profile_version_id", "metric_code"),
    )


class MetricObservation(Base):
    __tablename__ = "metric_observations"

    id: Mapped[int] = mapped_column(Identity(always=True), primary_key=True)
    run_id: Mapped[int]
    snapshot_id: Mapped[int]
    metric_code: Mapped[str]
    observation_key: Mapped[str]
    subject_kind: Mapped[str]
    pr_number: Mapped[int]
    status: Mapped[str]
    reason_code: Mapped[str]
    reason_detail: Mapped[str | None]
    observed_value: Mapped[Decimal | None] = mapped_column(FINITE_NUMERIC)
    details: Mapped[dict[str, Any]]

    __table_args__ = (
        UniqueConstraint("id", "run_id", "snapshot_id", "pr_number"),
        UniqueConstraint("run_id", "metric_code", "observation_key"),
        ForeignKeyConstraint(
            ["run_id", "metric_code"],
            ["metric_results.run_id", "metric_results.metric_code"],
        ),
        ForeignKeyConstraint(
            ["run_id", "snapshot_id", "pr_number"],
            [
                "calculation_prs.run_id",
                "calculation_prs.snapshot_id",
                "calculation_prs.pr_number",
            ],
        ),
        CheckConstraint("subject_kind = 'pr'", name="metric_observations_pr_only"),
        CheckConstraint("status in ('included','excluded','unavailable')"),
        CheckConstraint("(status = 'included') = (observed_value is not null)"),
        CheckConstraint("observed_value >= 0"),
        CheckConstraint("jsonb_typeof(details) = 'object'"),
        Index(
            "metric_observations_pr_idx",
            "run_id",
            "snapshot_id",
            "pr_number",
            "metric_code",
        ),
    )


class ObservationEventLink(Base):
    __tablename__ = "observation_event_links"

    observation_id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int]
    snapshot_id: Mapped[int] = mapped_column(primary_key=True)
    pr_number: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(primary_key=True)
    role: Mapped[str] = mapped_column(primary_key=True)
    disposition: Mapped[str]
    reason_code: Mapped[str | None]

    __table_args__ = (
        ForeignKeyConstraint(
            ["observation_id", "run_id", "snapshot_id", "pr_number"],
            [
                "metric_observations.id",
                "metric_observations.run_id",
                "metric_observations.snapshot_id",
                "metric_observations.pr_number",
            ],
        ),
        ForeignKeyConstraint(
            ["snapshot_id", "pr_number", "event_id"],
            ["pr_events.snapshot_id", "pr_events.pr_number", "pr_events.id"],
        ),
        CheckConstraint("disposition in ('used','excluded','context')"),
        CheckConstraint("disposition <> 'excluded' or reason_code is not null"),
        Index(
            "observation_event_links_event_idx", "snapshot_id", "pr_number", "event_id"
        ),
        Index("observation_event_links_pr_idx", "run_id", "snapshot_id", "pr_number"),
    )
