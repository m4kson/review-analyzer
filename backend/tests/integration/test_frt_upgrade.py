"""A run written under 0002 must remain readable after upgrading to 0003."""

from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db.connection import get_engine
from app.main import app
from app.services.calculations import CalculationService
from app.services.snapshots import SnapshotService
from tests.fixtures.snapshots import sample


def test_read_legacy_frt(database, alembic, monkeypatch):
    service = CalculationService(database)
    snapshot_id = SnapshotService(database).save(sample(7))
    alembic("downgrade", "0002_frt")
    with database.begin() as conn:
        profile_id = conn.scalar(
            text("select id from profile_versions where version_number=1")
        )
        run_id = conn.scalar(
            text("""
            INSERT INTO analysis_runs
                (request_key, snapshot_id, profile_version_id, engine_version, status, started_at, finished_at)
            VALUES (:key, :snapshot, :profile, 'frt/1.0', 'succeeded', now(), now())
            RETURNING id
        """),
            {"key": uuid4(), "snapshot": snapshot_id, "profile": profile_id},
        )
        args = {"run": run_id, "profile": profile_id, "snapshot": snapshot_id}
        conn.execute(
            text("""
            INSERT INTO metric_results
                (run_id, profile_version_id, metric_code, raw_status, raw_value,
                 coverage_status, coverage_used, coverage_total, calculation_details)
            VALUES (:run, :profile, 'FRT', 'measured', 7200, 'complete', 1, 1,
                    '{"rules": {"event_kinds": ["issue_comment"], "exclude_bots": true, "exclude_author": true}}')
        """),
            args,
        )
        conn.execute(
            text("""
            INSERT INTO calculation_prs (run_id,snapshot_id,pr_number,cohort_status)
            VALUES (:run, :snapshot, 7, 'included')
        """),
            args,
        )
        conn.execute(
            text("""
            INSERT INTO metric_observations
                (run_id,snapshot_id,metric_code,observation_key,subject_kind,pr_number,
                 status,reason_code,observed_value,details)
            VALUES (:run,:snapshot,'FRT','pr:7','pr',7,'included','first_response',7200,'{}')
        """),
            args,
        )
        conn.execute(
            text("""
            INSERT INTO observation_event_links
                (observation_id,run_id,snapshot_id,pr_number,event_id,role,disposition)
            SELECT obs.id,obs.run_id,obs.snapshot_id,obs.pr_number,e.id,'first_response','used'
            FROM metric_observations obs JOIN pr_events e USING (snapshot_id,pr_number)
            WHERE obs.run_id=:run AND e.source_key='b'
        """),
            args,
        )
    alembic("upgrade", "head")
    saved = service.get(run_id)
    assert set(saved.metrics) == {"FRT"}
    assert saved.metric.raw_value == saved.prs[7].observation.observed_value == 7200
    assert saved.metric.denominator is None

    monkeypatch.setitem(app.dependency_overrides, get_engine, lambda: database)
    url = f"/calculations/{run_id}"
    with TestClient(app) as web:
        assert "120 мин" in web.get(url).text
        assert "PR #7" in web.get(f"{url}/metrics/frt").text
        assert (
            "Первый учтённый отклик"
            in web.get(f"{url}/snapshots/{snapshot_id}/prs/7?metric=frt").text
        )
