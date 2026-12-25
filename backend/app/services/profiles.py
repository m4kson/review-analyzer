"""Published profiles. Store exact weight fractions and human-editable bounds."""

import itertools
import re
from copy import deepcopy
from fractions import Fraction

from sqlalchemy import func, select

from app.db.models import EvaluationProfile, ProfileVersion
from app.services.metrics.registry import CATALOG, GROUP_NAMES

VERSION = "mi/1.0"
GROUPS = {g: [c for c, m in CATALOG.items() if m.group == g] for g in GROUP_NAMES}
UNITS = {
    "hours": "ч",
    "seconds": "с",
    "percent": "%",
    "percentage_points": "п. п.",
    "defects_per_100_pr": "на 100 PR",
    "ratio": "коэф.",
    "pr_count": "PR",
    "participants_per_pr": "чел. на PR",
}
KINDS = {"increase": "Рост", "decrease": "Снижение", "interval": "Интервал"}
FIELDS = {"increase": "LT", "decrease": "TU", "interval": "LABU"}
THRESHOLDS = {"group": "0.5", "metrics": 2, "model": "0.75", "groups": 3, "full": "1"}


class InvalidProfile(ValueError):
    def __init__(self, errors):
        self.errors = errors
        super().__init__(str(errors))


def number(value):
    # No exponents or unbounded denominators in HTTP input.
    if not isinstance(value, str) or not re.fullmatch(
        r"-?\d{1,15}(?:[.,]\d{1,18}|/\d{1,18})?", value.strip()
    ):
        raise ValueError
    return Fraction(value.strip().replace(",", "."))


def validate(config):
    errors = {}
    if config.get("thresholds") != THRESHOLDS or config.get("version") != VERSION:
        raise ValueError("Unsupported scoring policy")
    levels = config.get("levels")
    if levels is not None:
        edges = [0, *map(number, levels), 1]
        if len(edges) != 6 or any(a >= b for a, b in itertools.pairwise(edges)):
            raise ValueError("Invalid level bounds")
    if set(config["groups"]) != set(GROUPS) or set(config["metrics"]) != set(CATALOG):
        raise ValueError("Incomplete profile")

    def weights(values):
        total = 0
        for key, value in values.items():
            try:
                w = number(value)
                if not 0 < w <= 1:
                    raise ValueError
                total += w
            except (ValueError, ZeroDivisionError):
                errors[key] = "Введите положительную долю до 1."
        if total != 1 and not errors.keys() & values.keys():
            for key in values:
                errors[key] = "Сумма весов должна быть равна 1."

    weights({f"w_{g}": w for g, w in config["groups"].items()})
    for codes in GROUPS.values():
        weights({f"{c}_weight": config["metrics"][c]["weight"] for c in codes})
    for code, rule in config["metrics"].items():
        unit = CATALOG[code].unit
        if rule["unit"] != unit and not (unit == "seconds" and rule["unit"] == "hours"):
            errors[code + "_unit"] = "Единица не соответствует метрике."
        if type(rule["partial"]) is not bool:
            errors[code + "_partial"] = "Выберите правило допуска."
        fields = FIELDS.get(rule["kind"])
        if not fields:
            errors[code + "_kind"] = "Неизвестная функция."
            continue
        limits = {}
        for label in fields:
            try:
                x = number(rule.get(label))
                if (
                    (code not in ("RU", "TCI") and x < 0)
                    or (unit == "percent" and x > 100)
                    or (code == "TCI" and abs(x) > 100)
                    or (code == "RU" and x > 1)
                ):
                    raise ValueError
                limits[label] = x
            except (ValueError, ZeroDivisionError):
                errors[f"{code}_{label}"] = "Введите число в допустимой шкале метрики."
        for a, b in itertools.pairwise(fields):
            if (
                a in limits
                and b in limits
                and (limits[a] > limits[b] or (limits[a] == limits[b] and a != "A"))
            ):
                errors[f"{code}_{b}"] = (
                    "Проверьте границы. Нужно "
                    + {"LT": "L < T", "TU": "T < U", "LABU": "L < A ≤ B < U"}[fields]
                    + "."
                )
    if errors:
        raise InvalidProfile(errors)


def edited(config, fields):
    new = deepcopy(config)
    for group in GROUPS:
        new["groups"][group] = fields.get("w_" + group, "")
    for code, rule in new["metrics"].items():
        for key in ("unit", "kind", "weight", "partial"):
            value = fields.get(f"{code}_{key}", "")
            rule[key] = (
                {"yes": True, "no": False}.get(value) if key == "partial" else value
            )
        for k in "LTUAB":
            rule.pop(k, None)
            if k in FIELDS.get(rule["kind"], ""):
                rule[k] = fields.get(f"{code}_{k}", "")
    validate(new)
    return new


def publish(session, base, config):
    validate(config)
    if base.rules["scoring"] == config:
        return base
    session.get(EvaluationProfile, base.profile_id, with_for_update=True)
    latest = session.scalar(
        select(func.max(ProfileVersion.version_number)).where(
            ProfileVersion.profile_id == base.profile_id
        )
    )
    version = ProfileVersion(
        profile_id=base.profile_id,
        version_number=latest + 1,
        display_name=base.display_name,
        methodology_version=base.methodology_version,
        origin="demonstration",
        origin_details=f"Пользовательские настройки на основе версии №{base.id}. Цели не калиброваны.",
        status="published",
        published_at=func.now(),
        draft_policy=base.draft_policy,
        exclude_author=base.exclude_author,
        exclude_bots=base.exclude_bots,
        general_comment_policy=base.general_comment_policy,
        unknown_actor_policy=base.unknown_actor_policy,
        ru_population=base.ru_population,
        rules={**base.rules, "scoring": config},
    )
    session.add(version)
    session.flush()
    return version
