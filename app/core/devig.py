"""Remove the bookmaker margin (vig) from a two-way market.

Three standard methods. They agree near even money and differ on lopsided
prices: multiplicative is the kindest to the underdog, power is the harshest.
``conservative_pair`` takes the lowest estimate for each side, so an edge must
hold under every method before the bot reports it.
"""

from __future__ import annotations

import math
from typing import Tuple

Pair = Tuple[float, float]


def multiplicative(q1: float, q2: float) -> Pair:
    """Scale both implied probabilities by the same factor."""
    s = q1 + q2
    return (q1 / s, q2 / s) if s > 0 else (0.5, 0.5)


def _has_margin(q1: float, q2: float) -> bool:
    return 0.0 < q1 < 1.0 and 0.0 < q2 < 1.0 and q1 + q2 > 1.0


def power(q1: float, q2: float) -> Pair:
    """Find k so that q1**k + q2**k == 1. Takes more margin from longshots."""
    if not _has_margin(q1, q2):
        return multiplicative(q1, q2)
    lo, hi = 1.0, 2.0
    while q1 ** hi + q2 ** hi > 1.0 and hi < 64.0:
        hi *= 2.0
    for _ in range(60):
        mid = (lo + hi) / 2.0
        if q1 ** mid + q2 ** mid > 1.0:
            lo = mid
        else:
            hi = mid
    k = (lo + hi) / 2.0
    # Normalize away the last bisection error so the pair sums to exactly 1.
    return multiplicative(q1 ** k, q2 ** k)


def shin(q1: float, q2: float) -> Pair:
    """Shin's insider-trading model (closed form for two outcomes)."""
    if not _has_margin(q1, q2):
        return multiplicative(q1, q2)
    s = q1 + q2
    d2 = (q1 - q2) ** 2
    z = ((s - 1.0) * (d2 - s)) / (s * (d2 - 1.0))

    def _p(q: float) -> float:
        return (math.sqrt(z * z + 4.0 * (1.0 - z) * q * q / s) - z) / (2.0 * (1.0 - z))

    return multiplicative(_p(q1), _p(q2))


METHODS = (multiplicative, power, shin)


def conservative_pair(q1: float, q2: float) -> Pair:
    """Lowest fair probability for each side across all methods.

    The two values sum to less than 1. The gap is the no-bet band.
    """
    pairs = [m(q1, q2) for m in METHODS]
    return min(p[0] for p in pairs), min(p[1] for p in pairs)
