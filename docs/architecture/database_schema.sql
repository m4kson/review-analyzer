-- Review Analyzer MVP 2.0. Reference DDL for PostgreSQL 15+.
-- Apply only to an empty database. This document is a design, not an Alembic migration.
begin;

create domain finite_numeric as numeric
    check (value not in ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric));
create domain unit_score as finite_numeric check (value between 0 and 1);
create domain commit_sha as text check (value ~ '^([0-9a-f]{40}|[0-9a-f]{64})$');
create domain source_status as text check (value in
    ('pending', 'complete', 'partial', 'unavailable', 'not_requested', 'error', 'unknown'));

-- Repository identity and immutable input snapshots.
create table repositories (
    id bigint generated always as identity primary key,
    github_id bigint not null unique check (github_id > 0),
    owner_login text not null,
    name text not null,
    html_url text not null,
    default_branch text,
    last_observed_at timestamptz not null
);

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
);

create table import_jobs (
    id bigint generated always as identity primary key,
    snapshot_id bigint not null unique references snapshots(id),
    status text not null check (status in ('queued', 'running', 'paused', 'succeeded', 'failed')),
    stage text not null,
    attempt_count integer not null default 0 check (attempt_count >= 0),
    processed_prs integer not null default 0 check (processed_prs >= 0),
    total_prs integer check (total_prs >= 0),
    retry_after_at timestamptz,
    lease_token uuid,
    lease_until timestamptz,
    last_error_code text,
    last_error_message text,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    finished_at timestamptz,
    check (total_prs is null or processed_prs <= total_prs),
    check ((lease_token is null) = (lease_until is null)),
    check ((status = 'running') = (lease_token is not null)),
    check ((status in ('succeeded', 'failed')) = (finished_at is not null))
);

-- Source coverage is independent of task success. Checkpoints contain no credentials.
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
);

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
);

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
    foreign key (snapshot_id, author_id) references snapshot_actors(snapshot_id, id),
    check (scope <> 'unclassified' or scope_reason is not null)
);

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
);

-- Optional RC evidence: a verified reference diff and its explicit line universe.
create table pr_diff_manifests (
    snapshot_id bigint not null,
    pr_number bigint not null,
    base_sha commit_sha not null,
    head_sha commit_sha not null,
    selection_rule text not null,
    expected_lines bigint check (expected_lines >= 0),
    observed_at timestamptz not null,
    raw_payload jsonb not null default '{}' check (jsonb_typeof(raw_payload) = 'object'),
    primary key (snapshot_id, pr_number),
    foreign key (snapshot_id, pr_number) references snapshot_prs(snapshot_id, pr_number)
);

create table pr_diff_lines (
    snapshot_id bigint not null,
    pr_number bigint not null,
    id bigint generated always as identity,
    file_path text not null,
    side text not null check (side in ('old', 'new')),
    line_number integer not null check (line_number > 0),
    primary key (snapshot_id, pr_number, id),
    unique (snapshot_id, pr_number, file_path, side, line_number),
    foreign key (snapshot_id, pr_number) references pr_diff_manifests(snapshot_id, pr_number)
);

-- Canonical events with source IDs; assignment events are stored separately.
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
    foreign key (snapshot_id, actor_id) references snapshot_actors(snapshot_id, id),
    foreign key (snapshot_id, pr_number, related_event_id) references pr_events(snapshot_id, pr_number, id),
    foreign key (snapshot_id, pr_number, diff_line_id) references pr_diff_lines(snapshot_id, pr_number, id),
    check ((occurred_at is null) = (time_basis = 'unknown')),
    check ((event_kind = 'review_submitted') = (review_state is not null)),
    check (diff_line_id is null or event_kind = 'line_viewed'),
    check (related_event_id is null or related_event_id <> id)
);

create table reviewer_assignment_events (
    snapshot_id bigint not null,
    pr_number bigint not null,
    id bigint generated always as identity,
    source_key text not null,
    event_kind text not null check (event_kind in ('requested', 'removed', 'observed_requested')),
    requester_id bigint,
    reviewer_id bigint not null,
    occurred_at timestamptz,
    observed_at timestamptz not null,
    raw_payload jsonb not null check (jsonb_typeof(raw_payload) = 'object'),
    primary key (snapshot_id, pr_number, id),
    unique (snapshot_id, pr_number, source_key),
    foreign key (snapshot_id, pr_number) references snapshot_prs(snapshot_id, pr_number),
    foreign key (snapshot_id, requester_id) references snapshot_actors(snapshot_id, id),
    foreign key (snapshot_id, reviewer_id) references snapshot_actors(snapshot_id, id),
    check (event_kind <> 'observed_requested' or occurred_at is null)
);

create table snapshot_team_members (
    snapshot_id bigint not null,
    actor_id bigint not null,
    membership_basis text not null,
    observed_at timestamptz not null,
    evidence jsonb not null default '{}' check (jsonb_typeof(evidence) = 'object'),
    primary key (snapshot_id, actor_id),
    foreign key (snapshot_id, actor_id) references snapshot_actors(snapshot_id, id)
);

-- Optional confirmed defects and explicit attribution to PRs.
create table snapshot_defects (
    snapshot_id bigint not null references snapshots(id),
    id bigint generated always as identity,
    external_key text not null,
    detection_phase text not null check (detection_phase in ('review', 'production', 'unknown')),
    confirmation_status text not null check (confirmation_status in ('confirmed', 'unconfirmed', 'rejected')),
    detected_at timestamptz,
    confirmed_at timestamptz,
    observed_at timestamptz not null,
    evidence_url text,
    evidence jsonb not null check (jsonb_typeof(evidence) = 'object'),
    primary key (snapshot_id, id),
    unique (snapshot_id, external_key),
    check (detected_at is null or confirmed_at is null or confirmed_at >= detected_at)
);

create table defect_pr_links (
    snapshot_id bigint not null,
    defect_id bigint not null,
    pr_number bigint not null,
    attribution_status text not null check (attribution_status in ('confirmed', 'possible', 'rejected')),
    established_at timestamptz,
    evidence jsonb not null check (jsonb_typeof(evidence) = 'object'),
    primary key (snapshot_id, defect_id, pr_number),
    foreign key (snapshot_id, defect_id) references snapshot_defects(snapshot_id, id),
    foreign key (snapshot_id, pr_number) references snapshot_prs(snapshot_id, pr_number)
);

-- Codecov reports and the explicitly verified pair of integration SHAs for a PR.
create table coverage_reports (
    snapshot_id bigint not null references snapshots(id),
    id bigint generated always as identity,
    source_key text not null,
    sha commit_sha not null,
    scope_key text not null,
    report_status text not null check (report_status in ('valid', 'invalid', 'unavailable')),
    coverage_percent finite_numeric check (coverage_percent between 0 and 100),
    report_at timestamptz,
    observed_at timestamptz not null,
    reason_code text,
    raw_payload jsonb not null check (jsonb_typeof(raw_payload) = 'object'),
    primary key (snapshot_id, id),
    unique (snapshot_id, source_key),
    unique (snapshot_id, id, sha),
    check ((report_status = 'valid') = (coverage_percent is not null)),
    check (report_status = 'valid' or reason_code is not null)
);

create table pr_coverage_pairs (
    snapshot_id bigint not null,
    pr_number bigint not null,
    merge_event_id bigint,
    before_sha commit_sha,
    after_sha commit_sha,
    before_report_id bigint,
    after_report_id bigint,
    pair_status text not null check (pair_status in ('verified', 'missing', 'ambiguous', 'incomparable')),
    verified_at timestamptz,
    reason_code text,
    integration_evidence jsonb not null check (jsonb_typeof(integration_evidence) = 'object'),
    primary key (snapshot_id, pr_number),
    foreign key (snapshot_id, pr_number) references snapshot_prs(snapshot_id, pr_number),
    foreign key (snapshot_id, pr_number, merge_event_id) references pr_events(snapshot_id, pr_number, id),
    foreign key (snapshot_id, before_report_id, before_sha) references coverage_reports(snapshot_id, id, sha),
    foreign key (snapshot_id, after_report_id, after_sha) references coverage_reports(snapshot_id, id, sha),
    check (before_report_id is null or before_sha is not null),
    check (after_report_id is null or after_sha is not null),
    check (pair_status <> 'verified' or (before_report_id is not null and after_report_id is not null
           and before_sha is not null and after_sha is not null and before_sha <> after_sha
           and merge_event_id is not null and verified_at is not null)),
    check (pair_status = 'verified' or reason_code is not null)
);

-- Versioned definitions of the 12 metrics and immutable evaluation profiles.
create table methodology_versions (
    version text primary key,
    source_ref text not null,
    description text not null,
    created_at timestamptz not null default now()
);

create table metric_definitions (
    methodology_version text not null references methodology_versions(version),
    metric_code text not null,
    group_code text not null,
    name_ru text not null,
    raw_unit text not null check (raw_unit in ('seconds', 'percent', 'defects_per_100_pr', 'ratio', 'pr_count', 'participants_per_pr', 'percentage_points')),
    coverage_unit text not null check (coverage_unit in ('pr', 'participants', 'defects', 'report_pairs')),
    definition_text text not null,
    formula_text text not null,
    aggregation_kind text not null,
    domain_min finite_numeric,
    domain_max finite_numeric,
    is_event_proxy boolean not null default false,
    primary key (methodology_version, metric_code),
    unique (methodology_version, metric_code, group_code),
    check ((group_code = 'S' and metric_code in ('RCT', 'FRT', 'TTM'))
        or (group_code = 'Q' and metric_code in ('DDR', 'BER', 'RR', 'CAR'))
        or (group_code = 'W' and metric_code in ('RU', 'RB', 'AR'))
        or (group_code = 'C' and metric_code in ('RC', 'TCI'))),
    check (domain_min is null or domain_max is null or domain_min <= domain_max)
);

create table evaluation_profiles (
    id bigint generated always as identity primary key,
    name text not null,
    description text,
    created_at timestamptz not null default now()
);

create table profile_versions (
    id bigint generated always as identity primary key,
    profile_id bigint not null references evaluation_profiles(id),
    version_number integer not null check (version_number > 0),
    display_name text not null,
    methodology_version text not null references methodology_versions(version),
    origin text not null check (origin in ('demonstration', 'team_agreement', 'calibrated', 'educational')),
    origin_details text not null,
    status text not null check (status in ('draft', 'published')),
    draft_policy text not null check (draft_policy in ('include', 'exclude')),
    exclude_author boolean not null,
    exclude_bots boolean not null,
    general_comment_policy text not null,
    unknown_actor_policy text not null,
    ru_population text not null check (ru_population in ('observed_active', 'full_roster')),
    rules jsonb not null default '{}' check (jsonb_typeof(rules) = 'object'),
    created_at timestamptz not null default now(),
    published_at timestamptz,
    unique (profile_id, version_number),
    unique (id, methodology_version),
    check ((status = 'published') = (published_at is not null))
);

create table profile_group_weights (
    profile_version_id bigint not null references profile_versions(id),
    group_code text not null check (group_code in ('S', 'Q', 'W', 'C')),
    weight_num bigint not null,
    weight_den bigint not null,
    primary key (profile_version_id, group_code),
    check (weight_num > 0 and weight_den >= weight_num)
);

create table profile_metric_settings (
    profile_version_id bigint not null,
    methodology_version text not null,
    metric_code text not null,
    group_code text not null,
    weight_num bigint not null,
    weight_den bigint not null,
    normalization_kind text not null check (normalization_kind in ('increase', 'decrease', 'interval', 'supplied_score')),
    lower_bound finite_numeric,
    target_min finite_numeric,
    target_max finite_numeric,
    upper_bound finite_numeric,
    primary key (profile_version_id, metric_code),
    foreign key (profile_version_id, methodology_version) references profile_versions(id, methodology_version),
    foreign key (methodology_version, metric_code, group_code) references metric_definitions(methodology_version, metric_code, group_code),
    foreign key (profile_version_id, group_code) references profile_group_weights(profile_version_id, group_code),
    check (weight_num > 0 and weight_den >= weight_num),
    check (
        (normalization_kind = 'increase' and lower_bound is not null and target_min is not null
         and lower_bound < target_min and target_max is null and upper_bound is null)
        or (normalization_kind = 'decrease' and target_min is not null and upper_bound is not null
         and target_min < upper_bound and lower_bound is null and target_max is null)
        or (normalization_kind = 'interval' and lower_bound is not null and target_min is not null
         and target_max is not null and upper_bound is not null
         and lower_bound < target_min and target_min <= target_max and target_max < upper_bound)
        or (normalization_kind = 'supplied_score' and lower_bound is null and target_min is null
         and target_max is null and upper_bound is null)
    )
);

create table educational_scores (
    snapshot_id bigint not null references snapshots(id),
    methodology_version text not null,
    metric_code text not null,
    score unit_score not null,
    source_ref text not null,
    primary key (snapshot_id, metric_code),
    foreign key (methodology_version, metric_code) references metric_definitions(methodology_version, metric_code)
);

-- A run is independent of import and freezes the exact computation inputs.
create table analysis_runs (
    id bigint generated always as identity primary key,
    request_key uuid not null unique,
    snapshot_id bigint not null references snapshots(id),
    profile_version_id bigint not null references profile_versions(id),
    engine_version text not null,
    status text not null check (status in ('queued', 'running', 'succeeded', 'failed')),
    created_at timestamptz not null default now(),
    started_at timestamptz,
    finished_at timestamptz,
    error_code text,
    error_detail text,
    mi unit_score,
    known_mi_sum unit_score,
    available_weight unit_score,
    available_metrics smallint check (available_metrics between 0 and 12),
    unique (id, snapshot_id),
    unique (id, profile_version_id),
    check (started_at is null or started_at >= created_at),
    check (finished_at is null or finished_at >= created_at),
    check (finished_at is null or started_at is null or finished_at >= started_at),
    check ((status in ('succeeded', 'failed')) = (finished_at is not null)),
    check (status <> 'failed' or error_code is not null),
    check ((status = 'succeeded') = (available_metrics is not null)),
    check ((known_mi_sum is null) = (available_weight is null)),
    check ((status = 'succeeded') = (known_mi_sum is not null)),
    check (known_mi_sum <= available_weight),
    check (available_metrics is null or available_metrics <> 0 or (available_weight = 0 and known_mi_sum = 0)),
    check (available_metrics is null or available_metrics not between 1 and 11 or (available_weight > 0 and available_weight < 1)),
    check ((mi is not null) = coalesce(available_metrics = 12, false)),
    check (mi is null or (available_weight = 1 and mi = known_mi_sum))
);

create table calculation_prs (
    run_id bigint not null,
    snapshot_id bigint not null,
    pr_number bigint not null,
    cohort_status text not null check (cohort_status in ('included', 'excluded', 'unknown', 'outside_period')),
    cohort_reason text,
    primary key (run_id, pr_number),
    unique (run_id, snapshot_id, pr_number),
    foreign key (run_id, snapshot_id) references analysis_runs(id, snapshot_id),
    foreign key (snapshot_id, pr_number) references snapshot_prs(snapshot_id, pr_number),
    check (cohort_status = 'included' or cohort_reason is not null)
);

create table calculation_pr_participants (
    run_id bigint not null,
    snapshot_id bigint not null,
    pr_number bigint not null,
    actor_id bigint not null,
    first_qualifying_event_id bigint not null,
    primary key (run_id, pr_number, actor_id),
    foreign key (run_id, snapshot_id, pr_number) references calculation_prs(run_id, snapshot_id, pr_number),
    foreign key (snapshot_id, actor_id) references snapshot_actors(snapshot_id, id),
    foreign key (snapshot_id, pr_number, first_qualifying_event_id) references pr_events(snapshot_id, pr_number, id)
);

create table metric_results (
    run_id bigint not null,
    profile_version_id bigint not null,
    metric_code text not null,
    raw_value finite_numeric,
    raw_status text not null check (raw_status in
        ('measured', 'no_observation', 'source_missing', 'incomplete_source', 'zero_denominator',
         'invalid_data', 'score_only', 'calculation_error')),
    raw_reason text,
    numerator finite_numeric,
    denominator finite_numeric check (denominator >= 0),
    coverage_status text not null check (coverage_status in ('complete', 'partial', 'unknown', 'unavailable', 'not_applicable')),
    coverage_used bigint check (coverage_used >= 0),
    coverage_total bigint check (coverage_total >= 0),
    coverage_reason text,
    score unit_score,
    normalization_status text not null check (normalization_status in
        ('computed', 'supplied', 'missing_raw', 'invalid_raw', 'invalid_parameters', 'error')),
    normalization_reason text,
    calculation_details jsonb not null default '{}' check (jsonb_typeof(calculation_details) = 'object'),
    primary key (run_id, metric_code),
    foreign key (run_id, profile_version_id) references analysis_runs(id, profile_version_id),
    foreign key (profile_version_id, metric_code) references profile_metric_settings(profile_version_id, metric_code),
    check ((raw_status = 'measured') = (raw_value is not null)),
    check (raw_status = 'measured' or raw_reason is not null),
    check (raw_status <> 'zero_denominator' or (denominator is not null and denominator = 0)),
    check (coverage_used is null or coverage_total is null or coverage_used <= coverage_total),
    check (coverage_status <> 'complete' or (coverage_used is not null and coverage_total is not null and coverage_used = coverage_total)),
    check (coverage_status = 'complete' or coverage_reason is not null),
    check ((normalization_status in ('computed', 'supplied')) = (score is not null)),
    check (normalization_status in ('computed', 'supplied') or normalization_reason is not null),
    check (normalization_status <> 'computed' or raw_status = 'measured'),
    check ((normalization_status = 'supplied') = (raw_status = 'score_only'))
);

create table metric_observations (
    id bigint generated always as identity primary key,
    run_id bigint not null,
    snapshot_id bigint not null,
    metric_code text not null,
    observation_key text not null,
    subject_kind text not null check (subject_kind in ('pr', 'actor', 'defect', 'coverage_pair', 'diff_pr')),
    pr_number bigint,
    actor_id bigint,
    defect_id bigint,
    pair_pr_number bigint,
    diff_pr_number bigint,
    status text not null check (status in ('included', 'excluded', 'unavailable')),
    reason_code text not null,
    reason_detail text,
    observed_value finite_numeric,
    numerator finite_numeric,
    denominator finite_numeric check (denominator >= 0),
    details jsonb not null default '{}' check (jsonb_typeof(details) = 'object'),
    unique (id, run_id, snapshot_id),
    unique (run_id, metric_code, observation_key),
    foreign key (run_id, snapshot_id) references analysis_runs(id, snapshot_id),
    foreign key (run_id, metric_code) references metric_results(run_id, metric_code),
    foreign key (run_id, snapshot_id, pr_number) references calculation_prs(run_id, snapshot_id, pr_number),
    foreign key (snapshot_id, actor_id) references snapshot_actors(snapshot_id, id),
    foreign key (snapshot_id, defect_id) references snapshot_defects(snapshot_id, id),
    foreign key (snapshot_id, pair_pr_number) references pr_coverage_pairs(snapshot_id, pr_number),
    foreign key (snapshot_id, diff_pr_number) references pr_diff_manifests(snapshot_id, pr_number),
    check (
        (subject_kind = 'pr' and pr_number is not null and actor_id is null and defect_id is null and pair_pr_number is null and diff_pr_number is null)
        or (subject_kind = 'actor' and pr_number is null and actor_id is not null and defect_id is null and pair_pr_number is null and diff_pr_number is null)
        or (subject_kind = 'defect' and pr_number is null and actor_id is null and defect_id is not null and pair_pr_number is null and diff_pr_number is null)
        or (subject_kind = 'coverage_pair' and pr_number is not null and actor_id is null and defect_id is null and pair_pr_number is not null and pair_pr_number = pr_number and diff_pr_number is null)
        or (subject_kind = 'diff_pr' and pr_number is not null and actor_id is null and defect_id is null and pair_pr_number is null and diff_pr_number is not null and diff_pr_number = pr_number)
    )
);

create table observation_event_links (
    observation_id bigint not null,
    run_id bigint not null,
    snapshot_id bigint not null,
    pr_number bigint not null,
    event_id bigint not null,
    role text not null,
    disposition text not null check (disposition in ('used', 'excluded', 'context')),
    reason_code text,
    primary key (observation_id, snapshot_id, pr_number, event_id, role),
    foreign key (observation_id, run_id, snapshot_id) references metric_observations(id, run_id, snapshot_id),
    foreign key (run_id, snapshot_id, pr_number) references calculation_prs(run_id, snapshot_id, pr_number),
    foreign key (snapshot_id, pr_number, event_id) references pr_events(snapshot_id, pr_number, id),
    check (disposition <> 'excluded' or reason_code is not null)
);

create table group_results (
    run_id bigint not null,
    profile_version_id bigint not null,
    group_code text not null,
    index_value unit_score,
    known_score_sum unit_score not null,
    available_weight unit_score not null,
    available_metrics smallint not null check (available_metrics >= 0),
    primary key (run_id, group_code),
    foreign key (run_id, profile_version_id) references analysis_runs(id, profile_version_id),
    foreign key (profile_version_id, group_code) references profile_group_weights(profile_version_id, group_code),
    check (known_score_sum <= available_weight),
    check (available_metrics <= case group_code when 'S' then 3 when 'Q' then 4 when 'W' then 3 when 'C' then 2 else 0 end),
    check ((index_value is not null) = (available_metrics = case group_code when 'S' then 3 when 'Q' then 4 when 'W' then 3 when 'C' then 2 else 0 end)),
    check (available_metrics <> 0 or (available_weight = 0 and known_score_sum = 0)),
    check (available_metrics = 0 or index_value is not null or (available_weight > 0 and available_weight < 1)),
    check (index_value is null or (available_weight = 1 and index_value = known_score_sum))
);

-- Indexes for project/snapshot selection, resumable import, PR history and audit joins.
create index repositories_name_idx on repositories (lower(owner_login), lower(name));
create index snapshots_repository_period_idx on snapshots (repository_id, target_branch, period_from, period_to, created_at desc);
create index import_jobs_claim_idx on import_jobs (status, retry_after_at, created_at) where status in ('queued', 'paused', 'running');
create index snapshot_prs_scope_created_idx on snapshot_prs (snapshot_id, scope, pr_created_at, pr_number);
create index snapshot_prs_author_idx on snapshot_prs (snapshot_id, author_id);
create index snapshot_prs_state_idx on snapshot_prs (snapshot_id, cutoff_state, cutoff_draft);
create index pr_events_chronology_idx on pr_events (snapshot_id, pr_number, occurred_at, id);
create index pr_events_actor_idx on pr_events (snapshot_id, actor_id, pr_number);
create index pr_events_related_idx on pr_events (snapshot_id, pr_number, related_event_id);
create index pr_events_diff_line_idx on pr_events (snapshot_id, pr_number, diff_line_id);
create index reviewer_assignments_chronology_idx on reviewer_assignment_events (snapshot_id, pr_number, occurred_at, id);
create index reviewer_assignments_reviewer_idx on reviewer_assignment_events (snapshot_id, reviewer_id);
create index reviewer_assignments_requester_idx on reviewer_assignment_events (snapshot_id, requester_id);
create index defect_pr_links_pr_idx on defect_pr_links (snapshot_id, pr_number, defect_id);
create index coverage_reports_sha_idx on coverage_reports (snapshot_id, sha, scope_key);
create index coverage_pairs_before_idx on pr_coverage_pairs (snapshot_id, before_report_id, before_sha);
create index coverage_pairs_after_idx on pr_coverage_pairs (snapshot_id, after_report_id, after_sha);
create index profile_versions_methodology_idx on profile_versions (methodology_version);
create index profile_metric_settings_definition_idx on profile_metric_settings (methodology_version, metric_code, group_code);
create index profile_metric_settings_group_idx on profile_metric_settings (profile_version_id, group_code);
create index educational_scores_definition_idx on educational_scores (methodology_version, metric_code);
create index analysis_runs_snapshot_idx on analysis_runs (snapshot_id, created_at desc);
create index analysis_runs_profile_idx on analysis_runs (profile_version_id, created_at desc);
create index calculation_prs_snapshot_pr_idx on calculation_prs (snapshot_id, pr_number);
create index calculation_participants_actor_idx on calculation_pr_participants (snapshot_id, actor_id);
create index calculation_participants_event_idx on calculation_pr_participants (snapshot_id, pr_number, first_qualifying_event_id);
create index metric_results_profile_metric_idx on metric_results (profile_version_id, metric_code);
create index metric_observations_pr_idx on metric_observations (run_id, snapshot_id, pr_number, metric_code);
create index metric_observations_actor_idx on metric_observations (snapshot_id, actor_id);
create index metric_observations_defect_idx on metric_observations (snapshot_id, defect_id);
create index metric_observations_pair_idx on metric_observations (snapshot_id, pair_pr_number);
create index metric_observations_diff_idx on metric_observations (snapshot_id, diff_pr_number);
create index observation_event_links_event_idx on observation_event_links (snapshot_id, pr_number, event_id);
create index observation_event_links_pr_idx on observation_event_links (run_id, snapshot_id, pr_number);
create index group_results_profile_idx on group_results (profile_version_id, group_code);

commit;
