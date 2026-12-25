"""Linear desirability functions. Convert the observation before clipping."""

from fractions import Fraction

from app.services.profiles import FIELDS, number


def normalize(value, rule):
    x = Fraction(value)
    if rule["unit"] == "hours":
        x /= 3600
    limits = [number(rule[k]) for k in FIELDS[rule["kind"]]]
    match rule["kind"]:
        case "increase":
            low, target = limits
            score = (x - low) / (target - low)
        case "decrease":
            target, high = limits
            score = (high - x) / (high - target)
        case "interval":
            low, a, b, high = limits
            score = min((x - low) / (a - low), (high - x) / (high - b))
    return max(Fraction(0), min(Fraction(1), score))
