"""Reference probabilities from a sharp source (Pinnacle via The Odds API).

This module reads Pinnacle spread (ATS), moneyline and total prices from the events
that :mod:`app.adapters.odds_api` fetched, then removes the vig to obtain fair
probabilities. Every probability is the conservative one: the lowest value for
that side across the de-vig methods in :mod:`app.core.devig`.

Quotes older than ``max_quote_age_s`` are ignored. There is no fallback to
another book: a game with no usable Pinnacle quote gets no reference.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Dict, List, Optional

from app.adapters.odds_api import REF_KEY, find_bookmaker, is_stale
from app.core.devig import conservative_pair
from app.core.ev import american_to_implied_prob

logger = logging.getLogger(__name__)

BOOKMAKER = REF_KEY


def _to_int(x: Optional[int]) -> Optional[int]:
    try:
        return int(x) if x is not None else None
    except Exception:
        return None


def _fair_pair(price_a: int, price_b: int) -> tuple[float, float]:
    """Conservative fair probabilities for a two-way market."""
    return conservative_pair(american_to_implied_prob(price_a), american_to_implied_prob(price_b))


def _from_external(event: dict, now: datetime, max_quote_age_s: Optional[float]) -> dict | None:
    """Extract conservative fair probabilities for a single event.

    Returns ``None`` if the event has no usable Pinnacle spread, moneyline or total.

    ``fav_ladder`` maps the favorite's spread (negative) to the lowest fair
    probability that the favorite covers. ``fav_ladder_hi`` holds the highest
    such probability: use it to price the underdog side (1 - value).

    ``over_ladder`` / ``over_ladder_hi`` do the same for totals. They map the
    negative total to the probability of the Over, so the spread mapping in
    :mod:`app.core.spreads` prices totals too (Over = line -T, Under = +T).
    """

    bm = find_bookmaker(event, (BOOKMAKER,))
    if not bm:
        return None
    home = event.get("home_team")
    away = event.get("away_team")
    fav_ladder: Dict[float, float] = {}
    fav_ladder_hi: Dict[float, float] = {}
    ladder_home: Dict[float, float] = {}
    ladder_away: Dict[float, float] = {}
    prices_home: Dict[float, int] = {}
    prices_away: Dict[float, int] = {}
    over_ladder: Dict[float, float] = {}
    over_ladder_hi: Dict[float, float] = {}
    prices_over: Dict[float, int] = {}
    prices_under: Dict[float, int] = {}
    ml: Optional[dict] = None

    for m in bm.get("markets", []):
        key = m.get("key")
        if key not in ("spreads", "h2h", "totals"):
            continue
        if is_stale(m, bm, now, max_quote_age_s):
            logger.info(
                "Dropping stale Pinnacle %s quote for %s @ %s (last_update=%s)",
                key, away, home, m.get("last_update") or bm.get("last_update"),
            )
            continue
        outs = {o.get("name"): o for o in m.get("outcomes", [])}
        if key == "totals":
            over, under = outs.get("Over"), outs.get("Under")
            if not over or not under:
                continue
            price_over, price_under = _to_int(over.get("price")), _to_int(under.get("price"))
            try:
                point = float(over.get("point"))
                same_line = point == float(under.get("point"))
            except (TypeError, ValueError):
                continue
            if price_over is None or price_under is None or not same_line:
                continue
            p_over, p_under = _fair_pair(price_over, price_under)
            over_ladder[-point] = p_over
            over_ladder_hi[-point] = 1.0 - p_under
            prices_over[point] = price_over
            prices_under[point] = price_under
            continue
        if home not in outs or away not in outs:
            continue
        price_home = _to_int(outs[home].get("price"))
        price_away = _to_int(outs[away].get("price"))
        if price_home is None or price_away is None:
            continue
        p_h, p_a = _fair_pair(price_home, price_away)
        if key == "h2h":
            ml = {"home": p_h, "away": p_a, "prices": {"home": price_home, "away": price_away}}
            continue
        try:
            line_home = float(outs[home].get("point"))
            line_away = float(outs[away].get("point"))
        except (TypeError, ValueError):
            continue
        ladder_home[line_home] = p_h
        ladder_away[line_away] = p_a
        prices_home[line_home] = price_home
        prices_away[line_away] = price_away
        # Favorite has the negative point; a pick'em line has no favorite.
        if line_home < 0:
            fav_ladder[line_home] = p_h
            fav_ladder_hi[line_home] = 1.0 - p_a
        elif line_away < 0:
            fav_ladder[line_away] = p_a
            fav_ladder_hi[line_away] = 1.0 - p_h

    if not ladder_home and ml is None and not over_ladder:
        return None
    result: dict = {
        "ladder": {"home": ladder_home, "away": ladder_away},
        "prices": {"home": prices_home, "away": prices_away, "over": prices_over, "under": prices_under},
        "fav_ladder": fav_ladder,
        "fav_ladder_hi": fav_ladder_hi,
        "over_ladder": over_ladder,
        "over_ladder_hi": over_ladder_hi,
    }
    if ladder_home and ladder_away:
        ch = min(ladder_home, key=abs)
        ca = min(ladder_away, key=abs)
        result.update({
            "p_home": ladder_home[ch],
            "p_away": ladder_away[ca],
            "line_home": ch,
            "line_away": ca,
        })
    if ml is not None:
        result["ml"] = ml
    return result


def reference_probs_from_events(
    events: List[Dict],
    games: List[Dict],
    now: Optional[datetime] = None,
    max_quote_age_s: Optional[float] = None,
) -> Dict[str, dict]:
    """Return conservative reference probabilities for each game in ``games``.

    Parameters
    ----------
    events:
        Raw events from :func:`app.adapters.odds_api.fetch_odds_events`.
    games:
        Iterable of game dictionaries containing at minimum ``game_id``.
    """

    now = now or datetime.now(timezone.utc)
    index = {e.get("id"): e for e in events or []}
    out: Dict[str, dict] = {}
    for g in games:
        rid = g["game_id"]
        event = index.get(rid)
        if not event:
            continue
        try:
            ref = _from_external(event, now, max_quote_age_s)
        except Exception:
            logger.exception("Could not parse Pinnacle reference for game %s", rid)
            ref = None
        if ref:
            out[rid] = ref
    return out
