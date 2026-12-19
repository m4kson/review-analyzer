"""Persist prepared evidence and raw results for all twelve metrics."""

from alembic import op

revision = "0003_raw_metrics"
down_revision = "0002_frt"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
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
        )
    """)
    op.execute("""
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
        )
    """)
    op.execute("""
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
        )
    """)
    op.execute("""
        create index reviewer_assignments_chronology_idx on reviewer_assignment_events (snapshot_id, pr_number, occurred_at, id)
    """)
    op.execute("""
        create index reviewer_assignments_reviewer_idx on reviewer_assignment_events (snapshot_id, reviewer_id)
    """)
    op.execute("""
        create index reviewer_assignments_requester_idx on reviewer_assignment_events (snapshot_id, requester_id)
    """)
    op.execute("""
        create table snapshot_team_members (
            snapshot_id bigint not null,
            actor_id bigint not null,
            membership_basis text not null,
            observed_at timestamptz not null,
            evidence jsonb not null default '{}' check (jsonb_typeof(evidence) = 'object'),
            primary key (snapshot_id, actor_id),
            foreign key (snapshot_id, actor_id) references snapshot_actors(snapshot_id, id)
        )
    """)
    op.execute("""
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
        )
    """)
    op.execute("""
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
        )
    """)
    op.execute("""
        create index defect_pr_links_pr_idx on defect_pr_links (snapshot_id, pr_number, defect_id)
    """)
    op.execute("""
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
        )
    """)
    op.execute("""
        create index coverage_reports_sha_idx on coverage_reports (snapshot_id, sha, scope_key)
    """)
    op.execute("""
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
        )
    """)
    op.execute("""
        create index coverage_pairs_before_idx on pr_coverage_pairs (snapshot_id, before_report_id, before_sha)
    """)
    op.execute("""
        create index coverage_pairs_after_idx on pr_coverage_pairs (snapshot_id, after_report_id, after_sha)
    """)
    op.execute("""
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
        )
    """)
    op.execute("""
        create index calculation_participants_actor_idx on calculation_pr_participants (snapshot_id, actor_id)
    """)
    op.execute("""
        create index calculation_participants_event_idx on calculation_pr_participants (snapshot_id, pr_number, first_qualifying_event_id)
    """)
    op.execute("""
        alter table pr_events drop constraint pr_events_diff_line_pending,
            add constraint pr_events_line_fk foreign key (snapshot_id, pr_number, diff_line_id)
                references pr_diff_lines(snapshot_id, pr_number, id)
    """)
    op.execute("""
        alter table metric_results
            drop constraint metric_results_frt_only,
            drop constraint metric_results_raw_status_check,
            drop constraint metric_results_raw_value_check,
            add column numerator finite_numeric,
            add column denominator finite_numeric check (denominator >= 0),
            add constraint metric_codes check (metric_code in ('RCT','FRT','TTM','DDR','BER','RR','CAR','RU','RB','AR','RC','TCI')),
            add constraint metric_statuses check (raw_status in ('measured','no_observation','incomplete_source','invalid_data','source_missing','zero_denominator')),
            add constraint metric_range check ((metric_code in ('RU','TCI') or raw_value >= 0) and (metric_code <> 'RU' or raw_value <= 1) and (metric_code <> 'TCI' or raw_value between -100 and 100) and (metric_code not in ('DDR','RR','CAR','RC') or raw_value <= 100))
    """)
    op.execute("""
        alter table metric_observations
            drop constraint metric_observations_pr_only,
            drop constraint metric_observations_observed_value_check,
            alter column pr_number drop not null,
            add column actor_id bigint,
            add column defect_id bigint,
            add column pair_pr_number bigint,
            add column diff_pr_number bigint,
            add column numerator finite_numeric,
            add column denominator finite_numeric check (denominator >= 0),
            add foreign key (run_id,snapshot_id) references analysis_runs(id,snapshot_id),
            add foreign key (snapshot_id,actor_id) references snapshot_actors(snapshot_id,id),
            add foreign key (snapshot_id,defect_id) references snapshot_defects(snapshot_id,id),
            add foreign key (snapshot_id,pair_pr_number) references pr_coverage_pairs(snapshot_id,pr_number),
            add foreign key (snapshot_id,diff_pr_number) references pr_diff_manifests(snapshot_id,pr_number),
            add constraint observation_range check (metric_code = 'TCI' or observed_value >= 0),
            add constraint observation_subject check ((subject_kind = 'pr' and pr_number is not null and num_nonnulls(actor_id,defect_id,pair_pr_number,diff_pr_number)=0)
        or (subject_kind = 'actor' and actor_id is not null and num_nonnulls(pr_number,defect_id,pair_pr_number,diff_pr_number)=0)
        or (subject_kind = 'defect' and defect_id is not null and num_nonnulls(pr_number,actor_id,pair_pr_number,diff_pr_number)=0)
        or (subject_kind = 'coverage_pair' and pr_number is not null and pair_pr_number is not null and pair_pr_number=pr_number and num_nonnulls(actor_id,defect_id,diff_pr_number)=0)
        or (subject_kind = 'diff_pr' and pr_number is not null and diff_pr_number is not null and diff_pr_number=pr_number and num_nonnulls(actor_id,defect_id,pair_pr_number)=0))
    """)
    op.execute("""
        create index metric_observations_actor_idx on metric_observations (snapshot_id, actor_id)
    """)
    op.execute("""
        create index metric_observations_defect_idx on metric_observations (snapshot_id, defect_id)
    """)
    op.execute("""
        create index metric_observations_pair_idx on metric_observations (snapshot_id, pair_pr_number)
    """)
    op.execute("""
        create index metric_observations_diff_idx on metric_observations (snapshot_id, diff_pr_number)
    """)


def downgrade() -> None:
    # Refuse to silently discard metrics that 0002 cannot represent.
    op.execute("""
        alter table metric_results
            add constraint metric_results_frt_only check (metric_code = 'FRT'),
            add constraint metric_results_raw_status_check check (raw_status in ('measured','no_observation','incomplete_source','invalid_data')),
            add constraint metric_results_raw_value_check check (raw_value >= 0),
            drop constraint metric_codes, drop constraint metric_statuses, drop constraint metric_range,
            drop column numerator, drop column denominator
    """)
    op.execute("""
        alter table metric_observations
            drop constraint observation_subject, drop constraint observation_range,
            drop constraint metric_observations_run_id_snapshot_id_fkey,
            drop column actor_id, drop column defect_id, drop column pair_pr_number,
            drop column diff_pr_number, drop column numerator, drop column denominator,
            alter column pr_number set not null,
            add constraint metric_observations_pr_only check (subject_kind = 'pr'),
            add constraint metric_observations_observed_value_check check (observed_value >= 0)
    """)
    op.execute("""
        alter table pr_events drop constraint pr_events_line_fk,
            add constraint pr_events_diff_line_pending check (diff_line_id is null)
    """)
    op.drop_table("calculation_pr_participants")
    op.drop_table("pr_coverage_pairs")
    op.drop_table("coverage_reports")
    op.drop_table("defect_pr_links")
    op.drop_table("snapshot_defects")
    op.drop_table("snapshot_team_members")
    op.drop_table("reviewer_assignment_events")
    op.drop_table("pr_diff_lines")
    op.drop_table("pr_diff_manifests")
