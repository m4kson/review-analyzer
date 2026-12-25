"""Exact scoring policy, nullable legacy scores and atomic MI publication."""

import json
from pathlib import Path

import sqlalchemy as sa
from alembic import op

revision = "0004_maturity"
down_revision = "0003_raw_metrics"


def upgrade():
    op.execute("""
        ALTER TABLE metric_results
          ADD score finite_numeric CHECK(score BETWEEN 0 AND 1),
          ADD normalization_status text,
          ADD admitted boolean,
          ADD admission_reason text,
          ADD CONSTRAINT metric_normalization CHECK (
            (normalization_status IS NULL AND score IS NULL AND admitted IS NULL AND admission_reason IS NULL)
            OR (normalization_status IS NOT NULL AND admitted IS NOT NULL AND admission_reason IS NOT NULL
              AND (NOT admitted OR score IS NOT NULL)
              AND ((normalization_status='computed' AND raw_value IS NOT NULL AND score IS NOT NULL)
                OR (normalization_status='supplied' AND raw_value IS NULL AND score IS NOT NULL)
                OR (normalization_status='missing_raw' AND raw_value IS NULL AND score IS NULL))))
    """)
    op.execute("""
        CREATE TABLE maturity_results (
            run_id bigint PRIMARY KEY REFERENCES analysis_runs(id),
            methodology_version text NOT NULL REFERENCES methodology_versions(version),
            status text NOT NULL CHECK(status IN ('full','partial','insufficient','empty')),
            completeness finite_numeric NOT NULL CHECK(completeness BETWEEN 0 AND 1),
            lower_bound finite_numeric NOT NULL, upper_bound finite_numeric NOT NULL,
            value finite_numeric,
            report jsonb NOT NULL,
            CHECK ((status IN ('full','partial')) = (value IS NOT NULL)),
            CHECK (lower_bound>=0 AND lower_bound<=upper_bound AND upper_bound<=1),
            CHECK (value BETWEEN lower_bound AND upper_bound),
            CHECK (abs(upper_bound-lower_bound+completeness-1)<1e-24),
            CHECK (jsonb_typeof(report)='object' AND report ?& array['rows','groups','model','policy'])
        )
    """)
    op.execute("""INSERT INTO methodology_versions(version,source_ref,description)
              VALUES ('mi/1.0','docs/methodology/maturity.md','Линейная нормализация и частичный MI')""")
    config = json.loads((Path(__file__).parents[1] / "data/mi_v1.json").read_text())
    # Freeze a separate starting profile. Existing published versions stay unchanged.
    op.execute(
        sa.text("""
        WITH profile AS (
          INSERT INTO evaluation_profiles(name) VALUES ('MI') RETURNING id
        )
        INSERT INTO profile_versions (
            profile_id,version_number,display_name,methodology_version,origin,origin_details,
            status,draft_policy,exclude_author,exclude_bots,general_comment_policy,
            unknown_actor_policy,ru_population,rules,published_at)
        SELECT id,1,'Команда','frt-v1','demonstration','ТЗ §6 и макет settings. Демонстрационные цели.',
          'published','include',true,true,'include','unknown','observed_active',
          cast(:rules as jsonb),now() FROM profile
    """).bindparams(
            sa.bindparam(
                "rules",
                value=json.dumps(
                    {
                        "frt_event_kinds": [
                            "issue_comment",
                            "review_comment",
                            "review_submitted",
                        ],
                        "scoring": config,
                    }
                ),
                type_=sa.Text(),
            )
        )
    )


def downgrade():
    op.execute("""DO $$ BEGIN
      IF EXISTS(SELECT FROM maturity_results) THEN
        RAISE EXCEPTION 'Cannot drop saved MI results';
      END IF;
    END $$""")
    op.drop_table("maturity_results")
    op.execute("""ALTER TABLE metric_results DROP COLUMN score, DROP COLUMN normalization_status,
      DROP COLUMN admitted, DROP COLUMN admission_reason""")
    op.execute("DELETE FROM methodology_versions WHERE version='mi/1.0'")
    op.execute("""WITH deleted AS (
        DELETE FROM profile_versions WHERE rules->'scoring'->>'version'='mi/1.0'
        AND version_number=1 AND origin='demonstration' AND profile_id IN
        (SELECT id FROM evaluation_profiles WHERE name='MI') RETURNING profile_id)
        DELETE FROM evaluation_profiles WHERE id IN (SELECT profile_id FROM deleted)""")
