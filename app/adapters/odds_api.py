"""The Odds API client: the only module that makes odds/scores HTTP calls.

One odds request returns Hard Rock and Pinnacle together. The request cost is
markets x regions, and a ``bookmakers`` list of up to 10 books counts as one
region, so a poll costs 1 credit per market (3 for h2h + spreads + totals).
The cost of each call is logged from the ``x-requests-last`` response header.

Every function takes a sport key (for example ``basketball_nba``), so the same
pipeline serves any sport with two-way markets.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from dateutil import parser as dateparser

from app.core.errors import OddsApiQuotaError

logger = logging.getLogger(__name__)

_BASE = "https://api.the-odds-api.com/v4/sports"
NFL = "americanfootball_nfl"
DEFAULT_MARKETS = ("h2h", "spreads", "totals")

HR_KEYS = ("hardrockbet", "hardrock")
REF_KEY = "pinnacle"

SPORT_LABELS = {
    "americanfootball_nfl": "NFL",
    "americanfootball_ncaaf": "NCAAF",
    "basketball_nba": "NBA",
    "basketball_ncaab": "NCAAB",
    "basketball_wnba": "WNBA",
    "baseball_mlb": "MLB",
    "icehockey_nhl": "NHL",
}


def sport_label(sport: str) -> str:
    return SPORT_LABELS.get(sport) or sport.split("_")[-1].upper()


def _odds_params(markets, bookmakers) -> Dict[str, str]:
    return {
        "regions": "us",
        "markets": ",".join(markets),
        "bookmakers": ",".join(bookmakers),
        "oddsFormat": "american",
        "dateFormat": "iso",
    }

_QUOTA_WORDS = ("no_active_plan", "insufficient", "quota", "rate limit")


def redact(text: object) -> str:
    """Remove the API key from text. The key is a query parameter, so request
    errors and retry warnings carry it in the URL."""
    out = str(text)
    key = os.getenv("THEODDSAPI")
    if key:
        out = out.replace(key, "***")
    return re.sub(r"(apiKey=)[^&\s'\")]+", r"\1***", out)


class RedactKeyFilter(logging.Filter):
    """Logging filter that keeps the API key out of messages and tracebacks."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg, record.args = redact(record.getMessage()), ()
            if record.exc_info and not record.exc_text:
                record.exc_text = logging.Formatter().formatException(record.exc_info)
            if record.exc_text:
                record.exc_text = redact(record.exc_text)
        except Exception:
            pass
        return True


def install_log_redaction() -> None:
    """Attach the redaction filter to every root log handler."""
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, RedactKeyFilter) for f in handler.filters):
            handler.addFilter(RedactKeyFilter())


def _build_retry_session() -> requests.Session:
    session = requests.Session()
    retries = Retry(
        total=3,
        connect=3,
        read=3,
        status=3,
        backoff_factor=0.5,
        status_forcelist=(500, 502, 503, 504),
        allowed_methods=frozenset({"GET"}),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retries)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def _header(resp: requests.Response, name: str) -> Optional[str]:
    headers = getattr(resp, "headers", None) or {}
    for key in (name, name.title()):
        try:
            value = headers.get(key)
        except Exception:
            value = None
        if value is not None:
            return str(value)
    return None


def _looks_like_quota(resp: requests.Response, body_text: str) -> bool:
    lowered = body_text.lower()
    if any(token in lowered for token in ("quota", "rate limit", "plan", "subscription", "insufficient")):
        return True
    remaining = _header(resp, "x-requests-remaining")
    try:
        return remaining is not None and int(float(remaining)) <= 0
    except ValueError:
        return False


def _check_quota_or_raise(resp: requests.Response) -> None:
    if resp.status_code in (402, 429):
        raise OddsApiQuotaError(f"The Odds API quota/rate limit hit (HTTP {resp.status_code})")
    if resp.status_code == 401:
        try:
            data = resp.json()
            body_text = " ".join(str(v) for v in data.values() if v is not None) if isinstance(data, dict) else str(data)
        except ValueError:
            body_text = getattr(resp, "text", "") or ""
        if _looks_like_quota(resp, body_text):
            raise OddsApiQuotaError("The Odds API quota/rate limit hit (HTTP 401)")


def _get(url: str, params: Dict[str, str], what: str, timeout: Tuple[float, float]):
    params = dict(params)
    api_key = os.getenv("THEODDSAPI")
    if api_key:
        params["apiKey"] = api_key
    try:
        with _build_retry_session() as session:
            resp = session.get(url, params=params, timeout=timeout)
        _check_quota_or_raise(resp)
        resp.raise_for_status()
    except OddsApiQuotaError:
        raise
    except requests.Timeout as exc:
        raise RuntimeError(f"Timeout fetching {what}") from exc
    except requests.HTTPError as exc:
        status = getattr(exc.response, "status_code", None) or "unknown"
        raise RuntimeError(f"HTTP {status} fetching {what}") from exc
    except requests.RequestException as exc:
        if any(k in str(exc).lower() for k in _QUOTA_WORDS):
            raise OddsApiQuotaError("The Odds API quota/rate limit hit") from exc
        raise RuntimeError(redact(f"Error fetching {what}: {exc}")) from exc

    cost = _header(resp, "x-requests-last")
    remaining = _header(resp, "x-requests-remaining")
    if cost is not None or remaining is not None:
        logger.info("The Odds API %s call: cost=%s credits, remaining=%s", what, cost or "?", remaining or "?")
    try:
        return resp.json()
    except ValueError as exc:
        raise RuntimeError(f"Invalid JSON from The Odds API ({what})") from exc


def fetch_odds_events(
    sport: str = NFL,
    markets=DEFAULT_MARKETS,
    timeout: Tuple[float, float] = (3.0, 15.0),
) -> List[Dict]:
    """Fetch a sport's events with Hard Rock and Pinnacle prices for ``markets``."""
    params = _odds_params(markets, HR_KEYS + (REF_KEY,))
    data = _get(f"{_BASE}/{sport}/odds", params, f"{sport_label(sport)} odds", timeout)
    return data if isinstance(data, list) else []


def fetch_event_odds(
    sport: str,
    event_id: str,
    markets,
    bookmakers,
    timeout: Tuple[float, float] = (3.0, 15.0),
) -> Dict:
    """Fetch one event's odds for extra markets (alternate lines, player props).

    Cost: 1 credit per market returned, when ``bookmakers`` has up to 10 books.
    """
    params = _odds_params(markets, bookmakers)
    data = _get(f"{_BASE}/{sport}/events/{event_id}/odds", params, f"{sport_label(sport)} event odds", timeout)
    return data if isinstance(data, dict) else {}


def fetch_scores(sport: str = NFL, days_from: int = 3, timeout: Tuple[float, float] = (3.0, 15.0)) -> List[Dict]:
    """Fetch scores, with games completed in the last ``days_from`` days (1-3)."""
    days = max(1, min(3, int(days_from)))
    params = {"daysFrom": str(days), "dateFormat": "iso"}
    data = _get(f"{_BASE}/{sport}/scores", params, f"{sport_label(sport)} scores", timeout)
    return data if isinstance(data, list) else []


def _snapshot_path(sport: str, directory: str) -> str:
    return os.path.join(directory, f"odds_{sport}.json")


def save_snapshot(sport: str, events: List[Dict], directory: str) -> None:
    """Keep the last odds response on disk, so the promo tool can price without a new call."""
    try:
        with open(_snapshot_path(sport, directory), "w", encoding="utf-8") as fh:
            json.dump({"ts": time.time(), "events": events}, fh)
    except OSError as exc:
        logger.debug("Could not save odds snapshot: %s", exc)


def load_snapshot(sport: str, directory: str, max_age_s: float) -> Optional[List[Dict]]:
    """Return the saved events if the snapshot is younger than ``max_age_s``, else None."""
    try:
        with open(_snapshot_path(sport, directory), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if time.time() - float(data.get("ts") or 0) > max_age_s:
        return None
    events = data.get("events")
    return events if isinstance(events, list) else None


def find_bookmaker(event: Dict, keys: Tuple[str, ...]) -> Optional[Dict]:
    """Return the first bookmaker in ``event`` that matches one of ``keys``."""
    bookmakers = event.get("bookmakers") or []
    for key in keys:
        for b in bookmakers:
            if b.get("key") == key:
                return b
    return None


def is_stale(market: Dict, bookmaker: Dict, now: datetime, max_age_s: Optional[float]) -> bool:
    """True if the quote's ``last_update`` is older than ``max_age_s`` seconds.

    A quote with no timestamp is not stale: the age is unknown.
    """
    if not max_age_s or max_age_s <= 0:
        return False
    stamp = market.get("last_update") or bookmaker.get("last_update")
    if not stamp:
        return False
    try:
        updated = dateparser.isoparse(stamp)
    except (ValueError, TypeError):
        return False
    if updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)
    return (now - updated).total_seconds() > max_age_s


def board_signature(events: List[Dict]) -> str:
    """Fingerprint of all Hard Rock and Pinnacle prices, for change detection."""
    items = []
    for event in events or []:
        for b in event.get("bookmakers") or []:
            if b.get("key") not in HR_KEYS + (REF_KEY,):
                continue
            for m in b.get("markets") or []:
                for o in m.get("outcomes") or []:
                    items.append((
                        str(event.get("id")), str(b.get("key")), str(m.get("key")),
                        str(o.get("name")), str(o.get("price")), str(o.get("point")),
                    ))
    items.sort()
    return str(items)
