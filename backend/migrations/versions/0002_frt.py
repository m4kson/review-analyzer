"""Raw FRT profile, runs and PR evidence. Weights, scores and MI come later."""

from alembic import op

revision = "0002_frt"
down_revision = "0001_snapshots"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE DOMAIN finite_numeric AS numeric
            CHECK (value NOT IN ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric))
        """
    )
    op.execute(
        """
        CREATE TABLE evaluation_profiles (
            id BIGINT GENERATED ALWAYS AS IDENTITY,
            name TEXT NOT NULL,
            description TEXT,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE methodology_versions (
            version TEXT NOT NULL,
            source_ref TEXT NOT NULL,
            description TEXT NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (version)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE profile_versions (
            id BIGINT GENERATED ALWAYS AS IDENTITY,
            profile_id BIGINT NOT NULL,
            version_number INTEGER NOT NULL,
            display_name TEXT NOT NULL,
            methodology_version TEXT NOT NULL,
            origin TEXT NOT NULL,
            origin_details TEXT NOT NULL,
            status TEXT NOT NULL,
            draft_policy TEXT NOT NULL,
            exclude_author BOOLEAN NOT NULL,
            exclude_bots BOOLEAN NOT NULL,
            general_comment_policy TEXT NOT NULL,
            unknown_actor_policy TEXT NOT NULL,
            ru_population TEXT NOT NULL,
            rules JSONB DEFAULT '{}' NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            published_at TIMESTAMP WITH TIME ZONE,
            PRIMARY KEY (id),
            UNIQUE (profile_id, version_number),
            UNIQUE (id, methodology_version),
            CHECK (version_number > 0),
            CHECK (origin in ('demonstration','team_agreement','calibrated','educational')),
            CHECK (status in ('draft','published')),
            CHECK ((status = 'published') = (published_at is not null)),
            CHECK (draft_policy in ('include','exclude')),
            CHECK (ru_population in ('observed_active','full_roster')),
            CHECK (jsonb_typeof(rules) = 'object'),
            FOREIGN KEY(profile_id) REFERENCES evaluation_profiles (id),
            FOREIGN KEY(methodology_version) REFERENCES methodology_versions (version)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX profile_versions_methodology_idx ON profile_versions (methodology_version)
        """
    )
    op.execute(
        """
        CREATE TABLE analysis_runs (
            id BIGINT GENERATED ALWAYS AS IDENTITY,
            request_key UUID NOT NULL,
            snapshot_id BIGINT NOT NULL,
            profile_version_id BIGINT NOT NULL,
            engine_version TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            started_at TIMESTAMP WITH TIME ZONE,
            finished_at TIMESTAMP WITH TIME ZONE,
            error_code TEXT,
            error_detail TEXT,
            PRIMARY KEY (id),
            UNIQUE (id, snapshot_id),
            UNIQUE (id, profile_version_id),
            CHECK (status in ('queued','running','succeeded','failed')),
            CHECK (started_at >= created_at),
            CHECK (finished_at >= started_at),
            CHECK ((status in ('succeeded','failed')) = (finished_at is not null)),
            CHECK (status <> 'failed' or error_code is not null),
            UNIQUE (request_key),
            FOREIGN KEY(snapshot_id) REFERENCES snapshots (id),
            FOREIGN KEY(profile_version_id) REFERENCES profile_versions (id)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX analysis_runs_profile_idx ON analysis_runs (profile_version_id, created_at DESC)
        """
    )
    op.execute(
        """
        CREATE INDEX analysis_runs_snapshot_idx ON analysis_runs (snapshot_id, created_at DESC)
        """
    )
    op.execute(
        """
        CREATE TABLE metric_results (
            run_id BIGINT NOT NULL,
            profile_version_id BIGINT NOT NULL,
            metric_code TEXT NOT NULL,
            raw_value finite_numeric,
            raw_status TEXT NOT NULL,
            raw_reason TEXT,
            coverage_status TEXT NOT NULL,
            coverage_used BIGINT NOT NULL,
            coverage_total BIGINT,
            coverage_reason TEXT,
            calculation_details JSONB NOT NULL,
            PRIMARY KEY (run_id, metric_code),
            FOREIGN KEY(run_id, profile_version_id) REFERENCES analysis_runs (id, profile_version_id),
            CONSTRAINT metric_results_frt_only CHECK (metric_code = 'FRT'),
            CHECK (raw_status in ('measured','no_observation','incomplete_source','invalid_data')),
            CHECK ((raw_status = 'measured') = (raw_value is not null)),
            CHECK (raw_value >= 0),
            CHECK (raw_status = 'measured' or raw_reason is not null),
            CHECK (coverage_status in ('complete','partial','unknown','unavailable','not_applicable')),
            CHECK (coverage_used >= 0 and coverage_used <= coverage_total),
            CHECK (coverage_status <> 'complete' or (coverage_total is not null and coverage_used = coverage_total)),
            CHECK (coverage_status = 'complete' or coverage_reason is not null),
            CHECK (jsonb_typeof(calculation_details) = 'object')
        )
        """
    )
    op.execute(
        """
        CREATE INDEX metric_results_profile_metric_idx ON metric_results (profile_version_id, metric_code)
        """
    )
    op.execute(
        """
        CREATE TABLE calculation_prs (
            run_id BIGINT NOT NULL,
            snapshot_id BIGINT NOT NULL,
            pr_number BIGINT NOT NULL,
            cohort_status TEXT NOT NULL,
            cohort_reason TEXT,
            PRIMARY KEY (run_id, pr_number),
            UNIQUE (run_id, snapshot_id, pr_number),
            FOREIGN KEY(run_id, snapshot_id) REFERENCES analysis_runs (id, snapshot_id),
            FOREIGN KEY(snapshot_id, pr_number) REFERENCES snapshot_prs (snapshot_id, pr_number),
            CHECK (cohort_status in ('included','excluded','unknown','outside_period')),
            CHECK (cohort_status = 'included' or cohort_reason is not null)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX calculation_prs_snapshot_pr_idx ON calculation_prs (snapshot_id, pr_number)
        """
    )
    op.execute(
        """
        CREATE TABLE metric_observations (
            id BIGINT GENERATED ALWAYS AS IDENTITY,
            run_id BIGINT NOT NULL,
            snapshot_id BIGINT NOT NULL,
            metric_code TEXT NOT NULL,
            observation_key TEXT NOT NULL,
            subject_kind TEXT NOT NULL,
            pr_number BIGINT NOT NULL,
            status TEXT NOT NULL,
            reason_code TEXT NOT NULL,
            reason_detail TEXT,
            observed_value finite_numeric,
            details JSONB NOT NULL,
            PRIMARY KEY (id),
            UNIQUE (id, run_id, snapshot_id, pr_number),
            UNIQUE (run_id, metric_code, observation_key),
            FOREIGN KEY(run_id, metric_code) REFERENCES metric_results (run_id, metric_code),
            FOREIGN KEY(run_id, snapshot_id, pr_number) REFERENCES calculation_prs (run_id, snapshot_id, pr_number),
            CONSTRAINT metric_observations_pr_only CHECK (subject_kind = 'pr'),
            CHECK (status in ('included','excluded','unavailable')),
            CHECK ((status = 'included') = (observed_value is not null)),
            CHECK (observed_value >= 0),
            CHECK (jsonb_typeof(details) = 'object')
        )
        """
    )
    op.execute(
        """
        CREATE INDEX metric_observations_pr_idx ON metric_observations (run_id, snapshot_id, pr_number, metric_code)
        """
    )
    op.execute(
        """
        CREATE TABLE observation_event_links (
            observation_id BIGINT NOT NULL,
            run_id BIGINT NOT NULL,
            snapshot_id BIGINT NOT NULL,
            pr_number BIGINT NOT NULL,
            event_id BIGINT NOT NULL,
            role TEXT NOT NULL,
            disposition TEXT NOT NULL,
            reason_code TEXT,
            PRIMARY KEY (observation_id, snapshot_id, pr_number, event_id, role),
            FOREIGN KEY(observation_id, run_id, snapshot_id, pr_number) REFERENCES metric_observations (id, run_id, snapshot_id, pr_number),
            FOREIGN KEY(snapshot_id, pr_number, event_id) REFERENCES pr_events (snapshot_id, pr_number, id),
            CHECK (disposition in ('used','excluded','context')),
            CHECK (disposition <> 'excluded' or reason_code is not null)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX observation_event_links_event_idx ON observation_event_links (snapshot_id, pr_number, event_id)
        """
    )
    op.execute(
        """
        CREATE INDEX observation_event_links_pr_idx ON observation_event_links (run_id, snapshot_id, pr_number)
        """
    )
    op.execute(
        """
        INSERT INTO methodology_versions (version, source_ref, description)
        VALUES ('frt-v1', 'Review_MVP_2.0_TZ.docx §5', 'Медиана времени первого публичного отклика, с')
        """
    )
    op.execute(
        """
        WITH profile AS (
            INSERT INTO evaluation_profiles (name) VALUES ('FRT') RETURNING id
        )
        INSERT INTO profile_versions (
            profile_id, version_number, display_name, methodology_version, origin,
            origin_details, status, draft_policy, exclude_author, exclude_bots,
            general_comment_policy, unknown_actor_policy, ru_population, rules, published_at
        )
        SELECT id, 1, 'Первый отклик', 'frt-v1', 'demonstration',
               'Правила участия для FRT без нормализации', 'published', 'include', true, true,
               'include', 'unknown', 'observed_active',
               '{"frt_event_kinds": ["issue_comment", "review_comment", "review_submitted"]}', now()
        FROM profile
        """
    )


def downgrade() -> None:
    op.drop_table("observation_event_links")
    op.drop_table("metric_observations")
    op.drop_table("calculation_prs")
    op.drop_table("metric_results")
    op.drop_table("analysis_runs")
    op.drop_table("profile_versions")
    op.drop_table("methodology_versions")
    op.drop_table("evaluation_profiles")
    op.execute("DROP DOMAIN finite_numeric")
