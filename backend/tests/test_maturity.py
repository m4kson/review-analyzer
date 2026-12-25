import json
from fractions import Fraction as F
from pathlib import Path

import pytest

from app.cli.seed_maturity import MISSING, SCORES
from app.services.metrics.common import Metric
from app.services.metrics.maturity import aggregate
from app.services.metrics.normalization import normalize
from app.services.profiles import InvalidProfile, validate


@pytest.fixture
def policy():
    return json.loads(
        (Path(__file__).parents[1] / "migrations/data/mi_v1.json").read_text()
    )


def check(p, scores):
    r = aggregate(p, {}, scores)
    mi = r["model"]
    for a in [mi, *r["groups"].values()]:
        assert 0 <= a["low"] <= a["high"] <= 1
        assert a["high"] - a["low"] == 1 - a["k"]
        if a["value"] is not None:
            assert a["low"] <= a["value"] <= a["high"]
    if mi["value"] is not None:
        assert sum(row["mi_effective"] or 0 for row in r["rows"].values()) == 1
        assert (
            sum(row["mi_contribution"] or 0 for row in r["rows"].values())
            == mi["value"]
        )
    return r


def test_article(policy):
    r = check(policy, SCORES)
    assert [g["value"] for g in r["groups"].values()] == [
        F(5, 12),
        F(3, 4),
        F(17, 30),
        F(71, 100),
    ]
    m = r["model"]
    assert m["status"] == "full" and m["value"] == m["low"] == m["high"] == F(839, 1500)
    assert m["value"] == sum(g["weight"] * g["value"] for g in r["groups"].values())


def test_artificial_gaps(policy):
    r = check(policy, SCORES | dict.fromkeys(MISSING))
    s, q, w, c = r["groups"].values()
    assert (
        s["value"] == F(5, 12) and q["value"] == F("0.675") and w["value"] == F("0.725")
    )
    assert q["k"] == c["k"] == F(1, 2) and w["k"] == F(2, 3)
    assert c["value"] is None and c["reasons"] == ["count"]
    assert (c["low"], c["high"]) == (F(".335"), F(".835"))
    assert r["rows"]["TCI"]["mi_contribution"] > 0
    m = r["model"]
    assert m["count"] == 8 and m["status"] == "partial" and m["k"] == F(91, 120)
    assert [round(float(m[k]), 3) for k in ("value", "low", "high", "width")] == [
        0.530,
        0.402,
        0.644,
        0.242,
    ]


@pytest.mark.parametrize(
    ("code", "points"),
    [
        ("FRT", {0: 1, 24: 1, 108: F(1, 2), 192: 0, 193: 0}),
        ("AR", {0: 0, 1: 0, F("1.5"): F(1, 2), 2: 1, 3: 1, 4: F(1, 2), 5: 0, 6: 0}),
        ("TCI", {-3: 0, -2: 0, -1: F(1, 2), 0: 1, 1: 1}),
        ("RU", {-1: 0, 0: 0, F(".5"): F(1, 2), 1: 1}),
    ],
)
def test_functions(policy, code, points):
    for x, expected in points.items():
        assert (
            normalize(x * 3600 if code == "FRT" else x, policy["metrics"][code])
            == expected
        )


def test_partial_frt_and_zero(policy):
    metrics = {c: Metric([], None, 0, 2) for c in SCORES}
    for c, x in {"FRT": 678776, "RR": 0, "RU": -1, "TCI": -1}.items():
        metrics[c] = Metric([], x, 1, 2)
    metrics["RB"] = Metric([], 0, 0, 0)
    rows = aggregate(policy, metrics)["rows"]
    assert rows["RB"]["score"] == 1 and rows["RB"]["admitted"]
    assert rows["BER"]["score"] is None and not rows["BER"]["admitted"]
    assert rows["FRT"]["score"] == F(1553, 75600)
    assert rows["FRT"]["known"] == F(1553, 226800)
    assert rows["RU"]["score"] == 0 and rows["RU"]["admitted"]
    assert rows["RR"]["score"] == 1 and rows["CAR"]["score"] is None
    assert rows["TCI"]["score"] == F(1, 2) and metrics["TCI"].value == -1
    policy["metrics"]["FRT"]["partial"] = False
    excluded = aggregate(policy, metrics)["rows"]["FRT"]
    assert not excluded["admitted"] and excluded["score"] == rows["FRT"]["score"]


@pytest.mark.parametrize(
    ("first", "second", "status"),
    [
        ("0.25", "0.25", "partial"),
        ("0.25000000001", "0.24999999999", "insufficient"),
        ("0.35", "0.15", "insufficient"),
    ],
)
def test_group_threshold(policy, first, second, status):
    for c, v in zip(("DDR", "BER", "RR", "CAR"), (first, first, second, second)):
        policy["metrics"][c]["weight"] = v
    assert (
        check(policy, SCORES | dict.fromkeys(("DDR", "BER")))["groups"]["Q"]["status"]
        == status
    )


def test_model_thresholds(policy):
    scores = SCORES | dict.fromkeys(("DDR", "BER", "RR", "CAR"))
    policy["levels"] = ["0.3", "0.6", "0.8", "0.95"]
    r = check(policy, scores)
    assert r["groups"]["Q"]["status"] == "empty"
    assert r["model"]["k"] == F(".75") and r["model"]["status"] == "partial"
    policy["groups"].update(Q="0.25000000001", W="0.19999999999")
    assert check(policy, scores)["model"]["reasons"] == ["weight"]
    policy["groups"].update(Q="0.2", W="0.25")
    policy["metrics"]["TCI"]["weight"] = "0.9"
    policy["metrics"]["RC"]["weight"] = "0.1"
    r = check(policy, scores | {"RC": None})
    assert r["model"]["k"] > F(".75") and r["model"]["reasons"] == ["count"]
    assert r["groups"]["C"]["status"] == "insufficient"
    m = check(policy, dict.fromkeys(SCORES))["model"]
    assert m["status"] == "empty" and m["value"] is None and m["levels"] == [1, 5]


@pytest.mark.parametrize(
    ("code", "key", "value"),
    [
        ("FRT", "T", "192"),
        ("FRT", "weight", "0"),
        ("TCI", "unit", "percent"),
        ("AR", "B", "1"),
        ("RU", "weight", "1/2"),
        ("DDR", "T", "101"),
        ("RR", "U", "NaN"),
    ],
)
def test_validation(policy, code, key, value):
    policy["metrics"][code][key] = value
    with pytest.raises(InvalidProfile):
        validate(policy)
    policy["groups"]["Q"] = "0.3"
    with pytest.raises(InvalidProfile) as exc:
        validate(policy)
    assert "w_Q" in exc.value.errors
