"""Price a Hard Rock line against the conservative Pinnacle ladders."""

from __future__ import annotations

from typing import Dict, Optional

from app.core.spreads import map_hr_to_probs


def _line_probs(lo: Dict[float, float], hi: Dict[float, float], signed_line: float, max_gap: Optional[float]):
    # The "favorite" side (negative line) uses the low ladder. The other side
    # uses the high ladder, which gives that side's low probability.
    ladder = lo if signed_line <= 0 else (hi or lo)
    if not ladder:
        return None
    return map_hr_to_probs("", float(signed_line), ladder, max_gap)


def spread_probs(pr: Optional[Dict], line: float, max_gap: Optional[float] = None):
    """Map a spread to conservative (p_win, p_push, p_lose, meta), or None."""
    pr = pr or {}
    return _line_probs(pr.get("fav_ladder") or {}, pr.get("fav_ladder_hi") or {}, float(line), max_gap)


def total_probs(pr: Optional[Dict], side: str, total: float, max_gap: Optional[float] = None):
    """Map an Over/Under at ``total`` to conservative (p_win, p_push, p_lose, meta), or None."""
    pr = pr or {}
    signed = -abs(float(total)) if side == "over" else abs(float(total))
    return _line_probs(pr.get("over_ladder") or {}, pr.get("over_ladder_hi") or {}, signed, max_gap)
