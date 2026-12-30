"""Small projections with controlled facts, policies and exact saved rational scores."""

import csv
import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction as F
from io import StringIO
from pathlib import Path

import pytest

from app.db.models import AnalysisRun, MetricResult, ProfileVersion, Snapshot
from app.services.comparison import Saved, compare
from app.services.export import cell, csv_report, html_report, prepare
from app.services.metrics.common import Metric
from app.services.metrics.maturity import aggregate
from app.services.metrics.registry import CATALOG
from app.services.profiles import VERSION


def result(index, *, missing=(), facts=None, targets=None, groups=None):
    config = json.loads(
        (Path(__file__).parents[1] / "migrations/data/mi_v1.json").read_text()
    )
    for code, fields in (targets or {}).items():
        config["metrics"][code].update(fields)
    config["groups"].update(groups or {})
    metrics = {}
    raw = {}
    for code, d in CATALOG.items():
        value = None if code in missing else Decimal((facts or {}).get(code, 1))
        raw[code] = Metric([], value, 1, 1)
        metrics[code] = MetricResult(
            metric_code=code,
            raw_value=value,
            raw_reason="zero_denominator" if value is None else None,
            coverage_status="complete",
            coverage_used=1,
            coverage_total=1,
            calculation_details={
                "formula": d.formula,
                "unit": d.unit,
                "coverage_unit": d.coverage_unit,
                "rules": {"event_kinds": ["review_submitted"]},
            },
        )
    report = aggregate(config, raw)
    report["policy"] = config
    snap = Snapshot(
        id=index,
        repository_id=1,
        repository_full_name="demo/compare",
        target_branch="main",
        origin="fixture",
        period_from=date(2026, index, 1),
        period_to=date(2026, index, 7),
        cutoff_at=datetime(2026, index, 9, tzinfo=UTC),
        selection_rule={},
        selection_kind="period",
    )
    return Saved(
        AnalysisRun(id=index),
        snap,
        ProfileVersion(id=index, display_name="Команда", rules={}),
        metrics,
        json.loads(json.dumps(report, default=str)),
        VERSION,
        1,
        [],
    )


def test_ratio_duration_units_and_interval():
    a = result(
        1, facts={"AR": 3, "TCI": "-1.6", "RU": "-0.77", "BER": 0, "FRT": 115200}
    )
    b = result(2, facts={"AR": 4, "TCI": "-0.8", "RU": "-0.33", "BER": 2, "FRT": 72000})
    d = prepare(a, b)["changes"]
    assert d["AR"]["delta"] > 0 and d["AR"]["score"] < 0
    assert (d["TCI"]["delta"], d["TCI"]["unit"]) == (F("0.8"), "п. п.")
    assert (d["BER"]["delta"], d["BER"]["relative"], d["BER"]["unit"]) == (
        2,
        None,
        "дефекты на 100 PR",
    )
    assert d["RU"]["delta"] == F("0.44")
    assert (d["FRT"]["delta"], d["FRT"]["relative"]) == (-12, F("-37.5"))


def test_weights_targets_and_partial_admission():
    a = result(1)
    b = result(
        2,
        targets={"FRT": {"T": "12"}, "CAR": {"partial": False}},
        groups={"W": "0.3", "C": "0.10", "S": "0.35"},
    )
    c = compare(a, b)
    assert c.rows["FRT"].fact == 0 and c.rows["FRT"].score is None
    assert "CAR" not in c.common and "FRT" not in c.common
    assert c.rows["RR"].score == c.rows["RR"].group == 0
    assert c.rows["RR"].mi is None and "MI" not in c.deltas
    assert "веса" in c.index_limits["MI"]
    for row in c.reports:
        assert row["groups"]["S"]["k"] == F(2, 3)


def test_compatible_seconds_and_hours_and_saved_precision():
    a = result(1, facts={"FRT": "100001.123456789"})
    b = result(
        2,
        facts={"FRT": "100001.123456789"},
        targets={"FRT": {"unit": "seconds", "T": "86400", "U": "691200"}},
    )
    c = compare(a, b)
    assert c.rows["FRT"].score == 0 and c.deltas["MI"] == 0
    assert c.reports[0]["rows"]["FRT"]["score"] == F(a.maturity["rows"]["FRT"]["score"])


def test_rules_specific_to_a_metric():
    a, b = result(1), result(2)
    b.metrics["FRT"].calculation_details["rules"]["event_kinds"] = []
    b.metrics["CAR"].calculation_details["formula"] = "different"
    b.metrics["RU"].calculation_details["unit"] = "percent"
    c = compare(a, b)
    assert set(CATALOG) - set(c.common) == {"FRT", "CAR", "RU"}
    assert c.rows["FRT"].fact is None and c.rows["RCT"].fact == 0
    assert "виды событий" in c.rows["FRT"].fact_limits[0]


@pytest.mark.parametrize(
    "field,value",
    [
        ("repository_id", 2),
        ("target_branch", "release"),
        ("selection_kind", "explicit_prs"),
        ("selector_version", "v2"),
        ("selection_rule", {"branch_at": "creation"}),
    ],
)
def test_selection_blockers(field, value):
    a, b = result(1), result(2)
    setattr(b.snapshot, field, value)
    c = compare(a, b)
    assert c.blockers and not c.common and not c.deltas
    assert all(r.fact is None for r in c.rows.values())


def test_explicit_and_horizon():
    a, b = result(1), result(2)
    a.snapshot.selection_kind = b.snapshot.selection_kind = "explicit_prs"
    a.snapshot.requested_pr_numbers = [1, 2]
    b.snapshot.requested_pr_numbers = [2, 1]
    b.snapshot.cutoff_at -= timedelta(days=2)
    c = compare(a, b)
    assert len(c.common) == 12 and any("горизонт" in t for t in c.warnings)
    b.snapshot.requested_pr_numbers = [3, 4]
    assert not compare(a, b).common


def test_disjoint_intervals_and_gaps():
    a, b = result(1, missing=["TTM"]), result(2, missing=["TTM"])
    for side, score in ((a, "0"), (b, "1")):
        for row in side.maturity["rows"].values():
            if row["admitted"]:
                row["score"] = score
    assert "Рост MI" in compare(a, b).direction
    assert "Снижение MI" in compare(b, a).direction
    assert (
        "пересекаются"
        in compare(a, result(2, missing=["RCT", "FRT", "TTM", "RR", "DDR"])).direction
    )
    assert not compare(a, result(2, missing=CATALOG)).deltas


def test_legacy_and_hostile_text_roundtrip():
    a, b = result(1, facts={"TCI": "-1.2"}), result(2, missing=["DDR"])
    name = '  =1+1;"цитата"\n<script>alert(1)</script>'
    a.profile.display_name = name
    doc = prepare(a, b)
    html = html_report(doc).decode()
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "B · Нет подтверждённых дефектов" in html
    data = csv_report(doc)
    assert data.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(StringIO(data.decode("utf-8-sig")), delimiter=";"))
    assert rows[0]["Профиль"] == "'" + name
    assert next(r for r in rows if r["Код"] == "TCI")["Факт"] == "-1,2"
    assert any("B · Нет подтверждённых дефектов" in r["Исключение"] for r in rows)
    b.metrics = {"FRT": b.metrics["FRT"]}
    b.maturity = None
    doc = prepare(a, b)
    assert not doc["cmp"].common and "Не входила" in html_report(doc).decode()
    assert csv_report(doc)


@pytest.mark.parametrize("text", ["-3", "+4", "@cmd", " \t=2+2", "\n+5", "\r=4", "＝1"])
def test_csv_text_is_neutralized(text):
    assert cell(text) == "'" + text
    assert cell(Decimal("-3.45")) == "-3,45"


def test_saved_publication_policy_and_weight_changes():
    a, b = result(1, missing=["RCT"]), result(2, missing=["FRT"])
    for side in (a, b):
        side.policy["thresholds"]["model"] = "0.7"
    c = compare(a, b)
    assert c.reports[0]["model"]["k"] == F("0.7") and "MI" in c.deltas
    b.policy["thresholds"]["model"] = "0.71"
    assert not compare(a, b).deltas
    a, b = result(1), result(2, groups={"S": "0.4", "Q": "0.3"})
    doc = prepare(a, b)
    assert doc["cmp"].reports[0]["model"] is None
    assert "Различаются веса групп" in html_report(doc).decode()
    assert "Различаются веса групп" in csv_report(doc).decode("utf-8-sig")


def test_shift_from_original_and_null_score():
    a, b = result(1), result(2, missing=["TTM"])
    a.maturity["rows"]["TTM"]["score"] = "0"
    a.maturity["groups"]["S"]["value"] = "2/3"
    c = compare(a, b)
    assert c.deltas["S"] == 0 and c.shifts["S"] == (F(1, 3), 0)
    assert "+0,333 к исходному" in html_report(prepare(a, b)).decode()
