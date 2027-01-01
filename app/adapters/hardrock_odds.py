"""Parse Hard Rock spread, moneyline and total odds from The Odds API events.

The Hard Rock sportsbook does not provide an officially documented public
API, but their odds are available through `the-odds-api.com`. The HTTP call
lives in :mod:`app.adapters.odds_api`; this module converts its events into a
simplified dictionary structure used by the rest of the project.

Only the fields required by :mod:`app.main` are exposed:

``game_id``
    Identifier for the event.
``home`` / ``away``
    Team abbreviations.
``start_utc``
    Kick off time as an ISO8601 string in UTC.
``odds_home`` / ``odds_away``
    American odds for each side against the spread.
``line_home`` / ``line_away``
    The spread (handicap) in points for each team.
``ml_home`` / ``ml_away``
    American moneyline odds for each team.
``total`` / ``odds_over`` / ``odds_under``
    The game total in points and the American odds for each side.

Quotes older than ``max_quote_age_s`` are dropped (fields stay ``None``).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone, timedelta
from typing import List, Dict, Optional

from dateutil import parser as dateparser

from app.adapters.odds_api import HR_KEYS, find_bookmaker, is_stale

logger = logging.getLogger(__name__)


def _to_int(x: Optional[int]) -> Optional[int]:
    try:
        return int(x) if x is not None else None
    except Exception:
        return None


def _to_utc(dt_str: str) -> datetime:
    """Parse a datetime string and return an aware UTC ``datetime``."""

    dt = dateparser.isoparse(dt_str)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_hr_games(
    events: List[Dict],
    days_from: int = 7,
    now: Optional[datetime] = None,
    max_quote_age_s: Optional[float] = None,
) -> List[Dict]:
    """Convert The Odds API events into upcoming Hard Rock games.

    Games that have started, or that start after ``days_from`` days, are
    skipped. Only a Hard Rock bookmaker entry is used: there is no fallback to
    another book, because the same response also carries the reference book.
    """

    now = now or datetime.now(timezone.utc)
    cutoff = now + timedelta(days=max(1, int(days_from)))
    games: List[Dict] = []

    for event in events or []:
        commence = event.get("commence_time")
        if not commence:
            continue
        start_dt = _to_utc(commence)
        if start_dt < now:
            continue  # ignore games that have already started
        if start_dt > cutoff:
            continue  # focus on the current week

        game_id = event.get("id")
        home_team = event.get("home_team")
        # Prefer explicit away_team if provided by API, otherwise infer from "teams"
        away_team = event.get("away_team")
        if not away_team:
            teams = event.get("teams", [])
            away_team = next((t for t in teams if t != home_team), None)

        odds_home = odds_away = None
        line_home = line_away = None
        ml_home = ml_away = None
        total = odds_over = odds_under = None
        bm = find_bookmaker(event, HR_KEYS)
        if bm:
            markets = {}
            for m in bm.get("markets", []):
                if is_stale(m, bm, now, max_quote_age_s):
                    logger.info(
                        "Dropping stale Hard Rock %s quote for %s @ %s (last_update=%s)",
                        m.get("key"), away_team, home_team, m.get("last_update") or bm.get("last_update"),
                    )
                    continue
                markets.setdefault(m.get("key"), m)
            market_spread = markets.get("spreads")
            if market_spread:
                outcomes = {o.get("name"): o for o in market_spread.get("outcomes", [])}
                if home_team is not None and home_team in outcomes:
                    oh = outcomes[home_team]
                    odds_home = _to_int(oh.get("price"))
                    line_home = oh.get("point")
                if away_team is not None and away_team in outcomes:
                    oa = outcomes[away_team]
                    odds_away = _to_int(oa.get("price"))
                    line_away = oa.get("point")
            market_ml = markets.get("h2h")
            if market_ml:
                outcomes = {o.get("name"): o for o in market_ml.get("outcomes", [])}
                if home_team is not None and home_team in outcomes:
                    ml_home = _to_int(outcomes[home_team].get("price"))
                if away_team is not None and away_team in outcomes:
                    ml_away = _to_int(outcomes[away_team].get("price"))
            market_total = markets.get("totals")
            if market_total:
                outcomes = {o.get("name"): o for o in market_total.get("outcomes", [])}
                over, under = outcomes.get("Over"), outcomes.get("Under")
                if over and under and over.get("point") is not None and over.get("point") == under.get("point"):
                    total = over.get("point")
                    odds_over = _to_int(over.get("price"))
                    odds_under = _to_int(under.get("price"))

        games.append(
            {
                "game_id": game_id,
                "home": home_team,
                "away": away_team,
                "start_utc": start_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "market": "BOTH",
                "odds_home": odds_home,
                "odds_away": odds_away,
                "line_home": line_home,
                "line_away": line_away,
                "ml_home": ml_home,
                "ml_away": ml_away,
                "total": total,
                "odds_over": odds_over,
                "odds_under": odds_under,
            }
        )

    games.sort(key=lambda g: g["start_utc"])  # deterministic ordering for cron jobs
    return games
