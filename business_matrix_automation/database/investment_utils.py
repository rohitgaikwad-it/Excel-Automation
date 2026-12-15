"""Shared investment range parsing and bucket matching utilities."""

from __future__ import annotations

import re
from typing import Dict, Iterable, List, Optional, Tuple

INVESTMENT_RANGE_BOUNDS: Dict[str, Tuple[float, Optional[float]]] = {
    "range:0_50000": (0.0, 50_000.0),
    "range:51000_100000": (0.0, 100_000.0),
    "range:100001_500000": (0.0, 500_000.0),
    "range:500001_1000000": (0.0, 1_000_000.0),
    "range:1000001_2500000": (0.0, 2_500_000.0),
    "range:2500001_5000000": (0.0, 5_000_000.0),
    "range:5000001_10000000": (0.0, 10_000_000.0),
    "range:10000001_50000000": (0.0, 50_000_000.0),
    "range:50000001_plus": (50_000_001.0, None),
}

_AMOUNT_RE = re.compile(
    r"(?:(rs\.?|inr|usd|eur|gbp|jpy|₹|\$|€|£|¥)\s*)?"
    r"(\d[\d,]*(?:\.\d+)?)"
    r"\s*(crores?|cr\.?|lakhs?|lacs?|l\b|thousands?|k\b)?",
    re.IGNORECASE,
)

_PAREN_RANGE_RE = re.compile(r"\(([^)]*(?:lakh|lac|cr|crore|thousand|k|₹)[^)]*)\)", re.IGNORECASE)


def _unit_multiplier(unit: str, currency: str) -> float:
    u = (unit or "").strip().lower().rstrip(".")
    c = (currency or "").strip().lower()
    if u in {"cr", "crore", "crores"}:
        return 10_000_000.0
    if u in {"l", "lakh", "lakhs", "lac", "lacs"}:
        return 100_000.0
    if u in {"k", "thousand", "thousands"}:
        return 1_000.0
    if c in {"usd", "$"}:
        return 85.0
    if c in {"eur", "€"}:
        return 92.0
    if c in {"gbp", "£"}:
        return 107.0
    if c in {"jpy", "¥"}:
        return 0.56
    return 1.0


def parse_investment_inr_range(text: object) -> Optional[Tuple[float, float]]:
    """Parse an investment text string into a (min_inr, max_inr) tuple."""
    raw = str(text or "").strip()
    if not raw or "not verified" in raw.lower() or raw.lower() in {"n/a", "na", "none"}:
        return None

    # Prefer explicit parenthetical summary e.g. "(₹12.00 Lakhs - ₹28.00 Lakhs)" if present
    paren_match = _PAREN_RANGE_RE.search(raw)
    target = paren_match.group(1) if paren_match else raw

    raw_matches = _AMOUNT_RE.findall(target)
    if not raw_matches and paren_match:
        raw_matches = _AMOUNT_RE.findall(raw)

    parsed_items: List[Tuple[str, float, str, float]] = []
    for curr, num_str, unit in raw_matches:
        try:
            num = float(num_str.replace(",", ""))
        except ValueError:
            continue
        if num <= 0:
            continue
        mult = _unit_multiplier(unit, curr)
        parsed_items.append((curr, num, unit, mult))
        if len(parsed_items) >= 2:
            break

    if not parsed_items:
        return None
    if len(parsed_items) == 1:
        v = parsed_items[0][1] * parsed_items[0][3]
        return (v, v)

    c1, n1, u1, m1 = parsed_items[0]
    _c2, n2, u2, m2 = parsed_items[1]
    if not u1 and u2 and n1 < 1000 and c1.strip().lower() in {"", "₹", "rs", "rs.", "inr"}:
        m1 = m2
    lo, hi = n1 * m1, n2 * m2
    return (min(lo, hi), max(lo, hi))


def matching_investment_strings(distinct_values: Iterable[str], range_key: str) -> List[str]:
    """Return strings from `distinct_values` whose upper INR requirement fits within `range_key`."""
    bounds = INVESTMENT_RANGE_BOUNDS.get(range_key)
    if bounds is None:
        return []
    b_min, b_max = bounds
    matched: List[str] = []
    for val in distinct_values:
        parsed = parse_investment_inr_range(val)
        if parsed is None:
            continue
        _r_min, r_max = parsed
        if b_max is None:
            if r_max >= b_min:
                matched.append(val)
        elif b_min <= r_max <= b_max:
            matched.append(val)
    return matched


STANDARD_INVESTMENT_BUCKETS: Tuple[str, ...] = (
    "< ₹5L",
    "₹5L–₹10L",
    "₹10L–₹25L",
    "₹25L–₹50L",
    "₹50L–₹1Cr",
    "> ₹1Cr",
)


def summarize_investment_counts(counts_by_text: Iterable[Tuple[str, int]]) -> Dict[str, object]:
    """Compute weighted min/max/average INR and standardized bracket histogram."""
    buckets: Dict[str, int] = {label: 0 for label in STANDARD_INVESTMENT_BUCKETS}
    min_inr: Optional[float] = None
    max_inr: Optional[float] = None
    weighted_sum = 0.0
    parsed_count = 0

    for raw_text, raw_count in counts_by_text:
        cnt = int(raw_count or 0)
        if cnt <= 0:
            continue
        parsed = parse_investment_inr_range(raw_text)
        if parsed is None:
            continue
        lo, hi = parsed
        if hi <= 0:
            continue
        mid = (lo + hi) / 2.0
        min_inr = lo if min_inr is None else min(min_inr, lo)
        max_inr = hi if max_inr is None else max(max_inr, hi)
        weighted_sum += mid * cnt
        parsed_count += cnt

        if mid < 500_000.0:
            buckets["< ₹5L"] += cnt
        elif mid < 1_000_000.0:
            buckets["₹5L–₹10L"] += cnt
        elif mid < 2_500_000.0:
            buckets["₹10L–₹25L"] += cnt
        elif mid < 5_000_000.0:
            buckets["₹25L–₹50L"] += cnt
        elif mid < 10_000_000.0:
            buckets["₹50L–₹1Cr"] += cnt
        else:
            buckets["> ₹1Cr"] += cnt

    avg_inr = round(weighted_sum / parsed_count, 2) if parsed_count > 0 else 0.0
    return {
        "min_inr": round(min_inr, 2) if min_inr is not None else 0.0,
        "max_inr": round(max_inr, 2) if max_inr is not None else 0.0,
        "avg_inr": avg_inr,
        "parsed_count": parsed_count,
        "buckets": buckets,
    }
