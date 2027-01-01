"""Price Hard Rock promotions against a fair win probability.

All functions work with ``b``, the net payout per $1 staked (American +150 is
1.5). A parlay is a list of legs: its payout and its win probability are the
products of the legs (this assumes the legs are independent).
"""

from __future__ import annotations

from typing import List, Tuple

from app.core.devig import conservative_pair
from app.core.ev import american_to_implied_prob, payout_multiple


def b_to_american(b: float) -> int:
    """Net payout per $1 as American odds (rounded)."""
    return int(round(b * 100)) if b >= 1.0 else int(round(-100.0 / b))


def fair_prob_from_prices(price_pick: int, price_other: int) -> float:
    """Conservative fair probability of the pick from a sharp two-way price."""
    return conservative_pair(american_to_implied_prob(price_pick), american_to_implied_prob(price_other))[0]


def combine_legs(legs: List[Tuple[int, float]]) -> Tuple[float, float]:
    """Return (b, p) for a bet made of ``legs``: each is (american_odds, fair_prob)."""
    decimal, p = 1.0, 1.0
    for odds, prob in legs:
        decimal *= payout_multiple(odds) + 1.0
        p *= prob
    return decimal - 1.0, p


def ev_cash(p: float, b: float, p_push: float = 0.0) -> float:
    """EV per $1 of a normal cash bet."""
    return p * b - (1.0 - p - p_push)


def kelly(p: float, b: float, p_push: float = 0.0) -> float:
    """Kelly fraction of bankroll (0 if the bet is not +EV)."""
    return max(0.0, (b * p - (1.0 - p - p_push)) / b) if b > 0 else 0.0


def boosted_b(b: float, boost_pct: float) -> float:
    """Net payout after a profit boost of ``boost_pct`` percent."""
    return b * (1.0 + boost_pct / 100.0)


def ev_bonus_bet(p: float, b: float) -> float:
    """Value per $1 of a bonus bet (the stake is not returned on a win)."""
    return p * b


def ev_no_sweat(p: float, b: float, conversion: float, p_push: float = 0.0) -> float:
    """EV per $1 of a cash bet that returns a bonus bet if it loses.

    ``conversion`` is the cash value of $1 of bonus bet (see ``ev_bonus_bet``).
    """
    return ev_cash(p, b, p_push) + (1.0 - p - p_push) * conversion
