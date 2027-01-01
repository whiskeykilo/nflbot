"""The Odds API client: the only module that makes odds/scores HTTP calls.

One odds request returns Hard Rock and Pinnacle together. The request cost is
markets x regions, and a short ``bookmakers`` list counts as one region, so a
poll costs 2 credits (spreads + h2h). The cost of each call is logged from the
``x-requests-last`` response header.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from dateutil import parser as dateparser

from app.core.errors import OddsApiQuotaError

logger = logging.getLogger(__name__)

_BASE = "https://api.the-odds-api.com/v4/sports/americanfootball_nfl"
ODDS_URL = _BASE + "/odds"
SCORES_URL = _BASE + "/scores"

HR_KEYS = ("hardrockbet", "hardrock")
REF_KEY = "pinnacle"

ODDS_PARAMS = {
    "regions": "us",
    "markets": "spreads,h2h",
    "bookmakers": ",".join(HR_KEYS + (REF_KEY,)),
    "oddsFormat": "american",
    "dateFormat": "iso",
}

_QUOTA_WORDS = ("no_active_plan", "insufficient", "quota", "rate limit")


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


def _get(url: str, params: Dict[str, str], what: str, timeout: Tuple[float, float]) -> list:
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
        raise RuntimeError(f"Error fetching {what}: {exc}") from exc

    cost = _header(resp, "x-requests-last")
    remaining = _header(resp, "x-requests-remaining")
    if cost is not None or remaining is not None:
        logger.info("The Odds API %s call: cost=%s credits, remaining=%s", what, cost or "?", remaining or "?")
    try:
        data = resp.json()
    except ValueError as exc:
        raise RuntimeError(f"Invalid JSON from The Odds API ({what})") from exc
    return data if isinstance(data, list) else []


def fetch_odds_events(timeout: Tuple[float, float] = (3.0, 15.0)) -> List[Dict]:
    """Fetch NFL events with Hard Rock and Pinnacle spreads + moneylines."""
    return _get(ODDS_URL, ODDS_PARAMS, "odds", timeout)


def fetch_scores(days_from: int = 3, timeout: Tuple[float, float] = (3.0, 15.0)) -> List[Dict]:
    """Fetch NFL scores, with games completed in the last ``days_from`` days (1-3)."""
    days = max(1, min(3, int(days_from)))
    return _get(SCORES_URL, {"daysFrom": str(days), "dateFormat": "iso"}, "scores", timeout)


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
