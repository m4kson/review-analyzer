"""Create the snapshot subset of docs/architecture/database_schema.sql.

Keep the DDL local to this revision. Until pr_diff_lines exists the temporary
pr_events_diff_line_pending check prevents dangling references.
"""

from alembic import op

revision = "0001_snapshots"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        create domain commit_sha as text check (value ~ '^([0-9a-f]{40}|[0-9a-f]{64})$')
        """
    )
    op.execute(
        """
        create domain source_status as text check (value in
            ('pending', 'complete', 'partial', 'unavailable', 'not_requested', 'error', 'unknown'))
        """
    )
    op.execute(
        """
        create table repositories (
            id bigint generated always as identity primary key,
            github_id bigint not null unique check (github_id > 0),
            owner_login text not null,
            name text not null,
            html_url text not null,
            default_branch text,
            last_observed_at timestamptz not null
        )
        """
    )
    op.execute(
        """
        create table snapshots (
            id bigint generated always as identity primary key,
            repository_id bigint references repositories(id),
            repository_full_name text,
            target_branch text,
            period_from date,
            period_to date,
            cutoff_at timestamptz,
            origin text not null check (origin in ('github', 'fixture', 'educational')),
            selection_kind text not null check (selection_kind in ('period', 'explicit_prs', 'educational')),
            requested_pr_numbers bigint[],
            selector_version text not null,
            selection_rule jsonb not null default '{}' check (jsonb_typeof(selection_rule) = 'object'),
            codecov_requested boolean not null default false,
            educational_source text,
            status text not null default 'building' check (status in ('building', 'ready', 'failed')),
            created_at timestamptz not null default now(),
            collection_started_at timestamptz,
            finalized_at timestamptz,
            check ((status = 'ready') = (finalized_at is not null)),
            check (finalized_at is null or finalized_at >= created_at),
            check (collection_started_at is null or finalized_at is null or finalized_at >= collection_started_at),
            check (
                (origin = 'educational' and selection_kind = 'educational'
                 and educational_source is not null and repository_id is null and repository_full_name is null
                 and target_branch is null and period_from is null and period_to is null and cutoff_at is null
                 and not codecov_requested)
                or
                (origin in ('github', 'fixture') and selection_kind in ('period', 'explicit_prs')
                 and educational_source is null and repository_id is not null and repository_full_name is not null
                 and target_branch is not null and period_from is not null and period_to is not null
                 and period_from <= period_to and cutoff_at is not null
                 and cutoff_at >= (period_from::timestamp at time zone 'UTC'))
            ),
            check ((selection_kind = 'explicit_prs' and requested_pr_numbers is not null
                    and cardinality(requested_pr_numbers) > 0)
                or (selection_kind <> 'explicit_prs' and requested_pr_numbers is null))
        )
        """
    )
    op.execute(
        """
        create table snapshot_sources (
            snapshot_id bigint not null references snapshots(id),
            source_kind text not null check (source_kind in
                ('pr_listing', 'queue_history', 'team_roster', 'defects', 'line_log', 'codecov')),
            status source_status not null,
            expected_count bigint check (expected_count >= 0),
            collected_count bigint not null default 0 check (collected_count >= 0),
            observation_from timestamptz,
            observation_through timestamptz,
            collected_at timestamptz,
            reason_code text,
            reason_detail text,
            checkpoint jsonb not null default '{}' check (jsonb_typeof(checkpoint) = 'object'),
            source_details jsonb not null default '{}' check (jsonb_typeof(source_details) = 'object'),
            primary key (snapshot_id, source_kind),
            check (expected_count is null or collected_count <= expected_count),
            check (observation_from is null or observation_through is null or observation_from <= observation_through),
            check (status in ('pending', 'complete') or reason_code is not null)
        )
        """
    )
    op.execute(
        """
        create table snapshot_actors (
            snapshot_id bigint not null references snapshots(id),
            id bigint generated always as identity,
            external_key text not null,
            github_id bigint check (github_id > 0),
            login text,
            display_name text,
            actor_kind text not null check (actor_kind in ('human', 'bot', 'team', 'organization', 'unknown')),
            observed_at timestamptz not null,
            classification_basis text not null,
            raw_payload jsonb not null default '{}' check (jsonb_typeof(raw_payload) = 'object'),
            primary key (snapshot_id, id),
            unique (snapshot_id, external_key)
        )
        """
    )
    op.execute(
        """
        create table snapshot_prs (
            snapshot_id bigint not null references snapshots(id),
            pr_number bigint not null check (pr_number > 0),
            github_id bigint check (github_id > 0),
            scope text not null check (scope in ('cohort', 'queue_history', 'unclassified')),
            scope_reason text,
            title text,
            html_url text,
            author_id bigint,
            pr_created_at timestamptz,
            observed_at timestamptz not null,
            observed_state text check (observed_state in ('open', 'closed', 'merged')),
            observed_draft boolean,
            observed_closed_at timestamptz,
            observed_merged_at timestamptz,
            observed_base_ref text,
            observed_head_ref text,
            observed_head_sha commit_sha,
            observed_base_sha commit_sha,
            observed_merge_sha commit_sha,
            cutoff_state text not null check (cutoff_state in ('open', 'closed', 'merged', 'unknown')),
            cutoff_draft boolean,
            cutoff_base_ref text,
            cutoff_state_basis text,
            raw_payload jsonb not null default '{}' check (jsonb_typeof(raw_payload) = 'object'),
            primary key (snapshot_id, pr_number),
            unique (snapshot_id, github_id),
            constraint snapshot_prs_author_id_fk foreign key (snapshot_id, author_id) references snapshot_actors(snapshot_id, id),
            check (scope <> 'unclassified' or scope_reason is not null)
        )
        """
    )
    op.execute(
        """
        create table pr_sources (
            snapshot_id bigint not null,
            pr_number bigint not null,
            source_kind text not null check (source_kind in
                ('detail', 'timeline', 'reviews', 'issue_comments', 'review_comments',
                 'commits', 'assignments', 'defects', 'line_log', 'codecov')),
            status source_status not null,
            expected_count bigint check (expected_count >= 0),
            collected_count bigint not null default 0 check (collected_count >= 0),
            observation_from timestamptz,
            observation_through timestamptz,
            collected_at timestamptz,
            reason_code text,
            reason_detail text,
            checkpoint jsonb not null default '{}' check (jsonb_typeof(checkpoint) = 'object'),
            source_details jsonb not null default '{}' check (jsonb_typeof(source_details) = 'object'),
            primary key (snapshot_id, pr_number, source_kind),
            foreign key (snapshot_id, pr_number) references snapshot_prs(snapshot_id, pr_number),
            check (expected_count is null or collected_count <= expected_count),
            check (observation_from is null or observation_through is null or observation_from <= observation_through),
            check (status in ('pending', 'complete') or reason_code is not null)
        )
        """
    )
    op.execute(
        """
        create table pr_events (
            snapshot_id bigint not null,
            pr_number bigint not null,
            id bigint generated always as identity,
            source_kind text not null,
            source_key text not null,
            event_kind text not null check (event_kind in
                ('created', 'closed', 'reopened', 'merged', 'ready_for_review', 'converted_to_draft',
                 'base_changed', 'head_changed', 'review_submitted', 'review_dismissed',
                 'issue_comment', 'review_comment', 'line_viewed', 'other')),
            actor_id bigint,
            occurred_at timestamptz,
            time_basis text not null check (time_basis in ('published', 'lifecycle', 'verified', 'unknown')),
            observed_at timestamptz not null,
            review_state text check (review_state in
                ('approved', 'changes_requested', 'commented', 'dismissed', 'pending', 'unknown')),
            related_event_id bigint,
            commit_sha commit_sha,
            head_sha_before commit_sha,
            head_sha_after commit_sha,
            base_ref_before text,
            base_ref_after text,
            diff_line_id bigint,
            body text,
            html_url text,
            raw_payload jsonb not null check (jsonb_typeof(raw_payload) = 'object'),
            primary key (snapshot_id, pr_number, id),
            unique (snapshot_id, pr_number, source_kind, source_key),
            foreign key (snapshot_id, pr_number) references snapshot_prs(snapshot_id, pr_number),
            constraint pr_events_actor_id_fk foreign key (snapshot_id, actor_id) references snapshot_actors(snapshot_id, id),
            foreign key (snapshot_id, pr_number, related_event_id) references pr_events(snapshot_id, pr_number, id),
            constraint pr_events_diff_line_pending check (diff_line_id is null),
            check ((occurred_at is null) = (time_basis = 'unknown')),
            check ((event_kind = 'review_submitted') = (review_state is not null)),
            check (diff_line_id is null or event_kind = 'line_viewed'),
            check (related_event_id is null or related_event_id <> id)
        )
        """
    )
    op.execute(
        """
        create index repositories_name_idx
            on repositories (lower(owner_login), lower(name))
        """
    )
    op.execute(
        """
        create index snapshots_repository_period_idx
            on snapshots (repository_id, target_branch, period_from, period_to, created_at desc)
        """
    )
    op.execute(
        """
        create index snapshot_prs_scope_created_idx
            on snapshot_prs (snapshot_id, scope, pr_created_at, pr_number)
        """
    )
    op.execute(
        """
        create index snapshot_prs_author_idx
            on snapshot_prs (snapshot_id, author_id)
        """
    )
    op.execute(
        """
        create index snapshot_prs_state_idx
            on snapshot_prs (snapshot_id, cutoff_state, cutoff_draft)
        """
    )
    op.execute(
        """
        create index pr_events_chronology_idx
            on pr_events (snapshot_id, pr_number, occurred_at, id)
        """
    )
    op.execute(
        """
        create index pr_events_actor_idx
            on pr_events (snapshot_id, actor_id, pr_number)
        """
    )
    op.execute(
        """
        create index pr_events_related_idx
            on pr_events (snapshot_id, pr_number, related_event_id)
        """
    )
    op.execute(
        """
        create index pr_events_diff_line_idx
            on pr_events (snapshot_id, pr_number, diff_line_id)
        """
    )


def downgrade() -> None:
    op.drop_table("pr_events")
    op.drop_table("pr_sources")
    op.drop_table("snapshot_prs")
    op.drop_table("snapshot_actors")
    op.drop_table("snapshot_sources")
    op.drop_table("snapshots")
    op.drop_table("repositories")
    op.execute("drop domain source_status")
    op.execute("drop domain commit_sha")
