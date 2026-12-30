"""Exact weighted aggregation. All rational audit fields serialize as fractions."""

from decimal import Decimal
from fractions import Fraction as F

from app.services.metrics.normalization import normalize
from app.services.profiles import GROUPS, number, validate


def decimal(x):
    return None if x is None else Decimal(x.numerator) / x.denominator


def assessment(k, b, count, minimum, required):
    reasons = []
    if k == 1:
        status = "full"
    elif not k:
        status = "empty"
    else:
        if k < number(minimum):
            reasons.append("weight")
        if count < required:
            reasons.append("count")
        status = "insufficient" if reasons else "partial"
    value = b / k if status in ("full", "partial") else None
    return {
        "status": status,
        "reasons": reasons,
        "k": k,
        "low": b,
        "high": b + 1 - k,
        "value": value,
    }


def aggregate(config, metrics, supplied=None):
    validate(config)
    return _aggregate(config, metrics, supplied)


def common_scores(report: dict, codes: list[str]):
    """Reapply the thresholds frozen at publication, without parsing form input."""
    scores = {
        code: F(row["score"]) if code in codes and row["admitted"] else None
        for code, row in report["rows"].items()
    }
    return _aggregate(report["policy"], {}, scores)


def _aggregate(config, metrics, supplied):
    thresholds = config["thresholds"]
    if supplied is not None and set(supplied) != set(config["metrics"]):
        raise ValueError("Incomplete educational input")
    groups, rows = {}, {}
    k = b = F(0)
    for group, codes in GROUPS.items():
        w = number(config["groups"][group])
        kg = bg = F(0)
        count = 0
        for code in codes:
            rule = config["metrics"][code]
            a = number(rule["weight"])
            if supplied is not None:
                # Saved scores may have larger denominators than profile form inputs.
                score = supplied[code]
                if score is not None and not isinstance(score, F):
                    score = number(score)
                if score is not None and not 0 <= score <= 1:
                    raise ValueError("Invalid supplied score")
                reason = "supplied" if score is not None else "withheld"
            else:
                metric = metrics[code]
                score = (
                    normalize(metric.value, rule) if metric.value is not None else None
                )
                reason = "measured"
                if score is None:
                    reason = "missing"
                elif metric.coverage_status == "partial":
                    reason = (
                        "partial_allowed" if rule["partial"] else "partial_excluded"
                    )
                elif code == "RB" and metric.total == 0 and metric.value == 0:
                    # An exhaustively observed empty queue has no PR denominator.
                    reason = "empty_queue"
                elif metric.coverage_status != "complete":
                    reason = "unknown_coverage"
            admitted = reason in (
                "measured",
                "supplied",
                "partial_allowed",
                "empty_queue",
            )
            if admitted:
                kg += a
                bg += a * score
                count += 1
            rows[code] = {
                "group": group,
                "score": score,
                "admitted": admitted,
                "reason": reason,
                "normalization": "missing_raw"
                if score is None
                else "supplied"
                if supplied is not None
                else "computed",
                "weight": a,
                "mi_weight": w * a,
                "known": a * score if admitted else None,
            }
        groups[group] = dict(
            **assessment(kg, bg, count, thresholds["group"], thresholds["metrics"]),
            count=count,
            total=len(codes),
            weight=w,
            known=w * bg,
        )
        k += w * kg
        b += w * bg

    available = sum(r["admitted"] for r in rows.values())
    published = sum(g["value"] is not None for g in groups.values())
    model = assessment(k, b, published, thresholds["model"], thresholds["groups"])
    model.update(count=available, published=published, width=1 - k)
    for g in groups.values():
        g["contribution"] = g["known"] / k if model["value"] is not None else None
    for row in rows.values():
        g = groups[row["group"]]
        for prefix, original, summary in [
            ("group", row["weight"], g),
            ("mi", row["mi_weight"], model),
        ]:
            weight = (
                original / summary["k"]
                if row["admitted"] and summary["value"] is not None
                else None
            )
            row[prefix + "_effective"] = weight
            row[prefix + "_contribution"] = (
                weight * row["score"] if weight is not None else None
            )
    if config.get("levels"):
        model["levels"] = [
            1 + sum(model[key] >= number(t) for t in config["levels"])
            for key in ("low", "high")
        ]
    return {"model": model, "groups": groups, "rows": rows}
