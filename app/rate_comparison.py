"""Input and output contract shared by the local tool and its consumer."""

from decimal import Decimal
import re


RATE_PAIR = r"adrs-metrics:compare_rates ([0-9]{1,12})/([0-9]{1,12}) ([0-9]{1,12})/([0-9]{1,12})"


def compare(query: str) -> dict:
    match = re.fullmatch(RATE_PAIR, query)
    if not match:
        raise ValueError("two_count_pairs_required")
    a, b, c, d = map(int, match.groups())
    if not b or not d or a > b or c > d:
        raise ValueError("invalid_counts")
    before, after = Decimal(a) / b, Decimal(c) / d
    return {
        "basis": "user_supplied_counts_not_independently_verified",
        "baseline": {"events": a, "total": b},
        "current": {"events": c, "total": d},
        "percentage_points": float(round((after - before) * 100, 8)),
        "relative_change_percent": float(round((after - before) / before * 100, 8)) if a else None,
    }
