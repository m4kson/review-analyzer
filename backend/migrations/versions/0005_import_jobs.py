"""Resumable GitHub jobs and expiring encrypted credentials."""

from alembic import op

revision = "0005_import_jobs"
down_revision = "0004_maturity"


def upgrade():
    op.execute("""CREATE TABLE import_jobs (
        id bigint generated always as identity primary key,
        public_id uuid not null unique,
        owner_hash text not null,
        snapshot_id bigint not null unique references snapshots(id),
        profile_version_id bigint not null references profile_versions(id),
        run_id bigint unique,
        connection_mode text not null check (connection_mode in ('anonymous','server','personal','demo')),
        status text not null check (status in ('queued','running','paused','succeeded','failed')),
        stage text not null, processed_prs bigint not null default 0,
        total_prs bigint, attempt_count bigint not null default 0,
        lease_token uuid, lease_until timestamptz, retry_after_at timestamptz,
        last_error_code text, created_at timestamptz not null default now(),
        updated_at timestamptz not null default now(), finished_at timestamptz,
        foreign key (run_id,snapshot_id) references analysis_runs(id,snapshot_id),
        foreign key (run_id,profile_version_id) references analysis_runs(id,profile_version_id),
        check (processed_prs >= 0 and attempt_count >= 0 and processed_prs <= total_prs),
        check ((lease_token is null) = (lease_until is null)),
        check ((status='running') = (lease_token is not null)),
        check ((status in ('succeeded','failed')) = (finished_at is not null)),
        check ((status='succeeded') = (run_id is not null)),
        check (status not in ('paused','failed') or last_error_code is not null)
    )""")
    op.execute("""CREATE INDEX import_claim_idx ON import_jobs(status,lease_until,created_at)
                WHERE status in ('queued','running')""")
    op.execute("""CREATE TABLE import_secrets (
        public_id uuid not null, pending boolean not null, owner_hash text not null,
        ciphertext bytea not null, expires_at timestamptz not null,
        primary key(public_id,pending)
    )""")
    op.create_index("ix_import_secrets_expires_at", "import_secrets", ["expires_at"])


def downgrade():
    op.drop_table("import_secrets")
    op.drop_table("import_jobs")
