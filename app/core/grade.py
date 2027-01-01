"""Grade a signal against a final score (paper result at the recommended stake)."""

from __future__ import annotations

from typing import Dict, Optional, Tuple

from app.core.ev import payout_multiple


def final_scores(event: Dict) -> Optional[Tuple[int, int]]:
    """Return (home_score, away_score) for a completed scores event, else None."""
    if not event.get("completed"):
        return None
    by_name = {s.get("name"): s.get("score") for s in event.get("scores") or []}
    try:
        return int(by_name[event.get("home_team")]), int(by_name[event.get("away_team")])
    except (KeyError, TypeError, ValueError):
        return None


def grade_signal(sig: Dict, home_score: int, away_score: int) -> Tuple[str, float]:
    """Return (result, pnl): result is 'W', 'L' or 'P'.

    A tied moneyline is a push. A spread is graded on margin plus the line.
    A total is graded on the combined score against the line.
    """
    if sig.get("market") == "TOTAL":
        margin = home_score + away_score - float(sig.get("line") or 0.0)
        if sig.get("side") == "under":
            margin = -margin
    else:
        margin = home_score - away_score
        if sig.get("side") == "away":
            margin = -margin
        if sig.get("market") == "SPREAD":
            margin += float(sig.get("line") or 0.0)
    stake = float(sig.get("stake") or 0.0)
    if margin > 0:
        return "W", round(stake * payout_multiple(int(sig["odds"])), 2)
    if margin < 0:
        return "L", -round(stake, 2)
    return "P", 0.0
