"""Round-trip the operands, results and evidence through an isolated PostgreSQL."""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

from app.services.calculations import CalculationService
from app.services.snapshot_data import (
    AssignmentData,
    AttributionData,
    CoveragePairData,
    DefectData,
    DiffData,
    MemberData,
    ReportData,
    SourceData,
)
from app.services.snapshots import SnapshotService
from tests.fixtures.snapshots import CREATED, OBSERVED, event, sample

BEFORE, AFTER = "a" * 40, "b" * 40


def complete(count=0, **kwargs):
    return SourceData(status="complete", collected_count=count, **kwargs)


def prepared():
    data = sample(7)
    data.sources.update(
        queue_history=complete(),
        team_roster=complete(1),
        defects=complete(2),
        line_log=complete(2),
        codecov=complete(2),
    )
    data.team_members = (
        MemberData(actor_key="reviewer", membership_basis="team", observed_at=OBSERVED),
    )
    item = data.prs[0]
    item.cutoff_state, item.cutoff_base_ref, item.cutoff_draft = "merged", "main", False
    item.assignments = (
        AssignmentData(
            source_key="assigned",
            event_kind="requested",
            reviewer_key="reviewer",
            occurred_at=CREATED,
            observed_at=OBSERVED,
        ),
    )
    item.sources = {
        "issue_comments": complete(),
        "review_comments": complete(),
        "timeline": complete(1),
        "reviews": complete(1),
        "assignments": complete(1),
        "defects": complete(
            2, observation_from=CREATED, observation_through=data.cutoff_at
        ),
        "line_log": complete(2),
        "codecov": complete(2),
    }
    item.diff = DiffData(
        base_sha=BEFORE,
        head_sha="c" * 40,
        selection_rule="final",
        observed_at=OBSERVED,
        expected_lines=2,
        lines=(("app.py", "new", 1), ("app.py", "new", 2)),
    )
    approval = replace(
        event("approval", CREATED + timedelta(minutes=20), "reviewer"),
        source_kind="reviews",
        event_kind="review_submitted",
        review_state="approved",
        commit_sha=item.diff.head_sha,
    )
    view = replace(
        event("view", CREATED + timedelta(minutes=21), "reviewer"),
        source_kind="line_log",
        event_kind="line_viewed",
        time_basis="verified",
        diff_line=item.diff.lines[0],
    )
    merged = CREATED + timedelta(hours=1)
    merge = replace(
        event("merge", merged, None),
        source_kind="timeline",
        time_basis="lifecycle",
        event_kind="merged",
        commit_sha=AFTER,
    )
    item.events = (approval, view, replace(view, source_key="repeat"), merge)
    data.defects = tuple(
        DefectData(
            external_key=phase,
            detection_phase=phase,
            confirmation_status="confirmed",
            detected_at=when,
            confirmed_at=when,
            observed_at=OBSERVED,
            links=(
                AttributionData(
                    pr_number=7, attribution_status="confirmed", established_at=when
                ),
            ),
        )
        for phase, when in (
            ("review", view.occurred_at),
            ("production", merged + timedelta(days=1)),
        )
    )
    data.reports = tuple(
        ReportData(
            source_key=name,
            sha=sha,
            scope_key="overall:unit",
            report_status="valid",
            coverage_percent=Decimal(value),
            report_at=when,
            observed_at=OBSERVED,
        )
        for name, sha, value, when in (
            ("base", BEFORE, 80, CREATED),
            ("result", AFTER, 75, merged),
        )
    )
    item.coverage_pair = CoveragePairData(
        pair_status="verified",
        before_sha=BEFORE,
        after_sha=AFTER,
        before_report="base",
        after_report="result",
        merge_event=("timeline", "merge"),
        verified_at=merged,
    )
    return data


def run(database, data):
    service = CalculationService(database)
    snapshot_id = SnapshotService(database).save(data)
    run_id = service.run_all(snapshot_id, service.default_profile_version_id())
    return CalculationService(database).get(run_id)


def test_all_metrics_and_evidence(database):
    result = run(database, prepared())
    assert {k: m.raw_value for k, m in result.metrics.items()} == {
        "RCT": 3600,
        "FRT": 1200,
        "TTM": 2400,
        "DDR": 50,
        "BER": 100,
        "RR": 0,
        "CAR": 100,
        "RU": 1,
        "RB": 0,
        "AR": 1,
        "RC": 50,
        "TCI": -5,
    }
    for code, metric in result.metrics.items():
        assert metric.raw_status == "measured" and metric.coverage_status == "complete"
        assert (
            metric.coverage_used == metric.coverage_total == (2 if code == "DDR" else 1)
        )
        assert metric.calculation_details.keys() >= {
            "unit",
            "coverage_unit",
            "rules",
            "formula",
        }
        assert result.observations[code]
        assert all(
            f.observation.snapshot_id == result.run.snapshot_id
            for f in result.observations[code]
        )
    assert result.metric is result.metrics["FRT"]
    assert result.prs[7].observation.observed_value == 1200
    history = SnapshotService(database).get(result.run.snapshot_id)
    item = history.prs[7]
    (participant,) = result.participants
    assert participant.actor_id == item.assignments[0].reviewer_id
    assert participant.actor_id in history.team_members
    assert participant.first_qualifying_event_id == result.prs[7].events[0].event.id
    assert result.observations["RU"][0].observation.actor_id == participant.actor_id
    assert {f.observation.defect_id for f in result.observations["DDR"]} == set(
        history.defects
    )
    assert {e.link.role for e in result.observations["TTM"][0].events} == {
        "merge",
        "last_approval",
    }
    (rc,) = result.observations["RC"]
    assert (rc.observation.numerator, rc.observation.denominator) == (1, 2)
    assert rc.events[1].link.reason_code == "repeat_view"
    assert rc.events[0].event.diff_line_id in item.lines
    pair = result.observations["TCI"][0].observation
    assert pair.pair_pr_number == 7
    assert history.reports[pair.details["after_report_id"]].sha == AFTER


def test_partial_history_and_empty_snapshot(database):
    data = sample(1, 2)
    data.prs[0].sources["reviews"] = complete()
    result = run(database, data)
    assert len(result.metrics) == 12
    for code in ("RR", "CAR"):
        metric = result.metrics[code]
        assert metric.raw_value is None and metric.raw_reason == "incomplete_history"
        assert (metric.coverage_used, metric.coverage_total, metric.denominator) == (
            1,
            2,
            2,
        )
    assert result.metrics["DDR"].raw_status == "source_missing"
    empty = run(database, sample())
    assert len(empty.metrics) == 12
    assert all(m.raw_value is None and m.raw_reason for m in empty.metrics.values())
    assert empty.metrics["AR"].raw_status == "zero_denominator"


def test_history_all_saved_scopes_and_report_ownership(database, web):
    first, other = run(database, prepared()), run(database, prepared())
    prefix = f"/calculations/{first.run.id}"
    card = f"{prefix}/snapshots/{first.run.snapshot_id}/prs/7"
    for code in first.metrics:
        listing = web.get(f"{prefix}/history?metric={code}")
        assert listing.text.count('id="pr-7"') == 1, code
        assert f"Назад к {code}" in web.get(f"{card}?metric={code}").text

    def report_key(result):
        return result.observations["TCI"][0].observation.details["before_report_id"]

    valid = web.get(f"{card}?metric=tci&report_id={report_key(first)}")
    assert "80 %" in valid.text and "75 %" in valid.text
    assert (
        web.get(f"{card}?metric=tci&report_id={report_key(other)}").status_code == 404
    )
    assert (
        web.get(f"{card}?metric=ru&actor={other.participants[0].actor_id}").status_code
        == 404
    )
