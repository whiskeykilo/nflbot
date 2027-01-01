"""Price Hard Rock's extra markets (alternate lines, player props) for one event.

The Odds API's event-odds endpoint returns many books for one game. For each
two-way Hard Rock quote, this module looks for the same line at other books:

- If Pinnacle quotes it, Pinnacle's conservative fair probability is used.
- If not, the median conservative probability of at least ``min_books`` other
  books is used ("consensus"). This reference is weaker than Pinnacle.

Only exact line matches are priced. A price at a whole-number line is the win
probability given no push (push probability is taken as 0).
"""

from __future__ import annotations

from datetime import datetime
from statistics import median
from typing import Dict, List, Optional, Tuple

from app.adapters.odds_api import is_stale
from app.core.devig import conservative_pair
from app.core.ev import american_to_implied_prob

# Market key -> family. Markets in one family are merged per book, so a main
# line at one book can match an alternate line at another.
FAMILIES = {
    "h2h": "ML",
    "spreads": "SPREAD",
    "alternate_spreads": "SPREAD",
    "totals": "TOTAL",
    "alternate_totals": "TOTAL",
}
_OPPOSITE = {"home": "away", "away": "home", "over": "under", "under": "over"}

Key = Tuple[str, Optional[float]]  # (player or "", line)


def family_of(market_key: str) -> str:
    return FAMILIES.get(market_key, market_key)


def book_quotes(
    bookmaker: Dict, home: str, away: str, now: datetime, max_age_s: Optional[float] = None
) -> Dict[str, Dict[Key, Dict[str, int]]]:
    """Return {family: {(player, line): {side: american_odds}}} for one bookmaker.

    Sides are 'home'/'away' or 'over'/'under'. A spread key holds the home
    team's line, so both teams of one line share a key.
    """
    out: Dict[str, Dict[Key, Dict[str, int]]] = {}
    for m in bookmaker.get("markets") or []:
        if is_stale(m, bookmaker, now, max_age_s):
            continue
        fam = out.setdefault(family_of(str(m.get("key"))), {})
        for o in m.get("outcomes") or []:
            try:
                price = int(o["price"])
                point = float(o["point"]) if o.get("point") is not None else None
            except (KeyError, TypeError, ValueError):
                continue
            name = o.get("name")
            if name in ("Over", "Under"):
                key, side = (str(o.get("description") or ""), point), name.lower()
            elif name == home:
                key, side = ("", point), "home"
            elif name == away:
                key, side = ("", -point if point is not None else None), "away"
            else:
                continue  # draws, yes/no and other outcomes are not two-way lines
            fam.setdefault(key, {}).setdefault(side, price)
    return out


def merge_events(featured: Dict, extra: Dict) -> Dict:
    """Join the markets of two responses for one event, bookmaker by bookmaker.

    ``featured`` is the event from the main poll (main lines). ``extra`` is the
    event-odds response (alternate lines, props).
    """
    # Event fields (teams, kickoff) come from the main poll when both have them.
    merged = {**(extra or {}), **(featured or {})}
    books: Dict[str, Dict] = {}
    for source in (featured or {}, extra or {}):
        for b in source.get("bookmakers") or []:
            entry = books.setdefault(b.get("key"), {**b, "markets": []})
            entry["markets"] = entry["markets"] + list(b.get("markets") or [])
    merged["bookmakers"] = list(books.values())
    return merged


def _fair(sides: Dict[str, int], side: str) -> Optional[float]:
    other = _OPPOSITE[side]
    if side not in sides or other not in sides:
        return None
    return conservative_pair(american_to_implied_prob(sides[side]), american_to_implied_prob(sides[other]))[0]


def scan_event(
    event: Dict,
    hr_keys: Tuple[str, ...],
    ref_key: str,
    now: datetime,
    min_books: int = 3,
    max_age_s: Optional[float] = None,
) -> List[Dict]:
    """Return every Hard Rock two-way quote that has a reference price.

    Each item: market (family), player, line (for the pick's side), side,
    odds, p (conservative fair win probability), source ('pinnacle' or
    'consensus'), books (number of books behind the reference), ref_odds.
    """
    home, away = event.get("home_team"), event.get("away_team")
    quotes = {
        b.get("key"): book_quotes(b, home, away, now, max_age_s)
        for b in event.get("bookmakers") or []
    }
    hr = next((quotes[k] for k in hr_keys if k in quotes), None)
    if not hr:
        return []
    others = {k: q for k, q in quotes.items() if k not in hr_keys}
    found: List[Dict] = []
    for fam, keys in hr.items():
        for key, sides in keys.items():
            for side, odds in sides.items():
                ref_sides = (others.get(ref_key) or {}).get(fam, {}).get(key) or {}
                p = _fair(ref_sides, side)
                source, books, ref_odds = "pinnacle", 1, ref_sides.get(side)
                if p is None:
                    probs = [
                        _fair(q.get(fam, {}).get(key) or {}, side)
                        for k, q in others.items() if k != ref_key
                    ]
                    probs = [x for x in probs if x is not None]
                    if len(probs) < max(1, min_books):
                        continue
                    p, source, books, ref_odds = median(probs), "consensus", len(probs), None
                player, point = key
                line = point if side != "away" or point is None else -point
                found.append({
                    "market": fam, "player": player, "line": line, "side": side, "odds": odds,
                    "p": p, "source": source, "books": books, "ref_odds": ref_odds,
                })
    return found
