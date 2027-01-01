import os, time, schedule, logging, requests
from typing import List, Dict
from datetime import datetime, timezone, timedelta
from app.adapters.odds_api import (
    fetch_odds_events, fetch_event_odds, fetch_scores, board_signature, save_snapshot,
    install_log_redaction, sport_label, HR_KEYS, REF_KEY, NFL,
)
from app.adapters.hardrock_odds import parse_hr_games
from app.adapters.reference_probs import reference_probs_from_events
from app.core.errors import OddsApiQuotaError
from app.core.ev import expected_value_per_dollar, kelly_fraction, break_even_prob, payout_multiple
from app.core.grade import final_scores, grade_signal
from app.core.pricing import spread_probs, total_probs
from app.core.scan import merge_events, scan_event
from app.core import store
from app.core.store import save_signal
from app.core.notify import push

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
install_log_redaction()  # the API key is a URL parameter: keep it out of the logs
logger = logging.getLogger(__name__)
# Per-sport state for change detection ("banking" a poll).
_LAST_SIG: Dict[str, str] = {}
_SKIP_NEXT: Dict[str, bool] = {}
_QUOTA_NOTIFIED_FOR: tuple[int, int] | None = None
# Event id -> time of the last event-market scan.
_EVENT_SCANNED: Dict[str, float] = {}

BANKROLL        = float(os.getenv("BANKROLL","500"))
def _clamp_edge(value: str, floor: float = 0.03) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return floor
    return parsed if parsed >= floor else floor


def _csv(value: str) -> tuple[str, ...]:
    return tuple(x.strip() for x in (value or "").split(",") if x.strip())


MIN_EDGE        = _clamp_edge(os.getenv("MIN_EDGE", "0.03"))
MIN_EDGE_ML     = _clamp_edge(os.getenv("MIN_EDGE_ML", "0.03"))
KELLY_FRAC      = float(os.getenv("KELLY_FRACTION","0.5"))
MAX_UNIT        = float(os.getenv("MAX_UNIT","0.02"))
MAX_DAYS_AHEAD  = int(os.getenv("MAX_DAYS_AHEAD", "7"))
TEST_FORCE_OPPS = os.getenv("TEST_FORCE_OPPS", "").strip() not in ("", "0", "false", "False")
TEST_FORCE_COUNT = int(os.getenv("TEST_FORCE_COUNT", "3"))
MAX_INTERP_GAP  = float(os.getenv("MAX_INTERP_GAP", "1.0"))
# Ignore quotes whose last_update is older than this many minutes (0 disables).
MAX_QUOTE_AGE_MIN = float(os.getenv("MAX_QUOTE_AGE_MIN", "20"))
# Moneyline edge must survive this much error in the fair win probability.
ML_PROB_MARGIN  = float(os.getenv("ML_PROB_MARGIN", "0.01"))
# Local time of the daily results check (calls the scores API only if needed).
GRADE_RUN_TIME  = os.getenv("GRADE_RUN_TIME", "10:00")

# Sports to scan (The Odds API sport keys). The NFL keeps its weekly schedule;
# every other sport is polled each day at DAILY_POLL_TIMES.
SPORTS          = _csv(os.getenv("SPORTS", NFL)) or (NFL,)
DAILY_POLL_TIMES = _csv(os.getenv("DAILY_POLL_TIMES", "12:00,18:15"))
# Featured markets per poll: 1 credit each.
MARKETS         = tuple(
    m for m in _csv(os.getenv("MARKETS", "h2h,spreads,totals")) if m in ("h2h", "spreads", "totals")
) or ("h2h", "spreads", "totals")
# Credits per month on your Odds API plan; used only for the startup estimate.
MONTHLY_CREDITS = int(os.getenv("MONTHLY_CREDITS", "500"))

# Event markets (alternate lines, player props): off unless EVENT_MARKETS is set.
# Each scanned game costs 1 credit per market.
EVENT_MARKETS   = _csv(os.getenv("EVENT_MARKETS", ""))
EVENT_BOOKS     = _csv(os.getenv(
    "EVENT_BOOKS", "fanduel,draftkings,betmgm,williamhill_us,betrivers,fanatics,betonlineag,bovada"
))
EVENT_SCAN_MAX  = int(os.getenv("EVENT_SCAN_MAX", "2"))          # games per poll
EVENT_SCAN_HOURS = float(os.getenv("EVENT_SCAN_HOURS", "6"))     # only games this close to kickoff
EVENT_SCAN_GAP_MIN = float(os.getenv("EVENT_SCAN_GAP_MIN", "180"))  # min minutes between scans of a game
EVENT_MIN_BOOKS = int(os.getenv("EVENT_MIN_BOOKS", "3"))         # books needed for a consensus price
MIN_EDGE_EVENT  = _clamp_edge(os.getenv("MIN_EDGE_EVENT", "0.05"))  # EV floor against a consensus price

BASE_SPREAD_EDGE = max(MIN_EDGE, 0.03)
BASE_ML_EDGE = max(MIN_EDGE_ML, 0.03)

# When to run scheduled jobs
SUNDAY_RUN_TIME  = os.getenv("SUNDAY_RUN_TIME", "12:00")
WEEKDAY_RUN_TIME = os.getenv("WEEKDAY_RUN_TIME", "09:00")

MAX_NOTIFICATIONS = 5

# Team abbreviations for cleaner logs/notifications (other sports use full names)
TEAM_ABBR = {
    "Arizona Cardinals":"ARI","Atlanta Falcons":"ATL","Baltimore Ravens":"BAL","Buffalo Bills":"BUF",
    "Carolina Panthers":"CAR","Chicago Bears":"CHI","Cincinnati Bengals":"CIN","Cleveland Browns":"CLE",
    "Dallas Cowboys":"DAL","Denver Broncos":"DEN","Detroit Lions":"DET","Green Bay Packers":"GB",
    "Houston Texans":"HOU","Indianapolis Colts":"IND","Jacksonville Jaguars":"JAX","Kansas City Chiefs":"KC",
    "Las Vegas Raiders":"LV","Los Angeles Chargers":"LAC","Los Angeles Rams":"LAR","Miami Dolphins":"MIA",
    "Minnesota Vikings":"MIN","New England Patriots":"NE","New Orleans Saints":"NO","New York Giants":"NYG",
    "New York Jets":"NYJ","Philadelphia Eagles":"PHI","Pittsburgh Steelers":"PIT","San Francisco 49ers":"SF",
    "Seattle Seahawks":"SEA","Tampa Bay Buccaneers":"TB","Tennessee Titans":"TEN","Washington Commanders":"WAS",
}
def abbr(name: str) -> str: return TEAM_ABBR.get(name, name)

def clamp(x, lo, hi): return max(lo, min(hi, x))


def _title(sport: str) -> str:
    return f"{sport_label(sport)} +EV Signals on Hard Rock Bet"


def _spread_edge_threshold(meta: Dict[str, bool] | None, line: float | int | None) -> float:
    """Return the minimum EV required for a spread or total opportunity."""

    thr = BASE_SPREAD_EDGE
    if line is None:
        return thr
    try:
        abs_line = abs(float(line))
    except (TypeError, ValueError):
        return thr
    meta = meta or {}
    near_key = min(abs(abs_line - 3.0), abs(abs_line - 7.0)) <= 0.5
    if meta.get("whole") or meta.get("interpolated"):
        thr = max(thr, 0.035)
    if meta.get("interpolated") and near_key:
        thr = max(thr, 0.04)
    return thr


def _long_odds_edge(odds: int) -> float:
    """EV needed to survive an error of ML_PROB_MARGIN in the fair probability."""
    return ML_PROB_MARGIN * (payout_multiple(int(odds)) + 1.0)


def _ml_edge_threshold(odds: int | None) -> float:
    """Return the minimum EV required for a moneyline opportunity.

    An error of ``ML_PROB_MARGIN`` in the fair probability changes EV by that
    margin times the decimal odds, so longer odds need a larger edge.
    """

    thr = BASE_ML_EDGE
    if odds is None:
        return thr
    return max(thr, _long_odds_edge(odds))


def _spread_probs(pr: Dict | None, line: float):
    """Map a Hard Rock spread to conservative (p_win, p_push, p_lose, meta)."""
    return spread_probs(pr, line, MAX_INTERP_GAP)


def _total_probs(pr: Dict | None, side: str, total: float):
    """Map a Hard Rock Over/Under to conservative (p_win, p_push, p_lose, meta)."""
    return total_probs(pr, side, total, MAX_INTERP_GAP)


def _utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _update_closing(ref: Dict[str, Dict], sport: str = NFL) -> None:
    """Snapshot the Pinnacle fair price for every open signal of ``sport``.

    Runs on each poll before new alerts are saved. The last snapshot before
    kickoff is the closing line. CLV is the EV of the alerted price against
    that closing fair probability.
    """

    try:
        signals = store.open_signals(_utc_iso(datetime.now(timezone.utc)), sport)
    except Exception:
        logger.exception("Could not read open signals for closing-line update")
        return
    updated = 0
    for sig in signals:
        try:
            updated += _snapshot_close(sig, ref.get(sig["game_id"]))
        except Exception:
            logger.exception("Closing-line update failed for signal %s", sig.get("id"))
    if updated:
        logger.info("Updated closing-line snapshot for %d open signal(s)", updated)


def _snapshot_close(sig: Dict, pr: Dict | None) -> int:
    """Store the current Pinnacle price for one open signal. Returns 1 if stored."""

    side, market = sig["side"], sig["market"]
    if not pr:
        return 0
    p = line = ref_odds = clv = None
    if market == "ML":
        ml = pr.get("ml") or {}
        p = ml.get(side)
        ref_odds = (ml.get("prices") or {}).get(side)
        if p is not None:
            clv = expected_value_per_dollar(p, sig["odds"], 0.0)
    elif sig["line"] is not None:
        prices = (pr.get("prices") or {}).get(side) or {}
        if prices:
            line = min(prices, key=lambda x: abs(x - sig["line"]))
            ref_odds = prices[line]
        if market == "TOTAL":
            mp = _total_probs(pr, side, float(sig["line"]))
        else:
            mp = _spread_probs(pr, float(sig["line"]))
        if mp is not None:
            p, p_push = mp[0], mp[1]
            clv = expected_value_per_dollar(p, sig["odds"], p_push)
    if p is None and line is None:
        return 0
    store.set_close(sig["id"], p, line, ref_odds, clv)
    return 1


def _kpi_lines() -> List[str]:
    """Ledger totals for Discord: CLV and paper results."""

    total = store.summary()[-1]
    lines = [f"Signals: {total['signals']}"]
    if total["with_close"]:
        lines.append(
            f"CLV: {total['avg_clv']*100:+.2f}% average, "
            f"{total['beat_close']*100:.0f}% beat the close ({total['with_close']} with a close)"
        )
    if total["graded"]:
        roi = (total["pnl"] / total["staked"] * 100) if total["staked"] else 0.0
        lines.append(
            f"Paper record: {total['wins']}-{total['losses']}-{total['pushes']}, "
            f"PnL {'-' if total['pnl'] < 0 else '+'}${abs(total['pnl']):.2f} (ROI {roi:+.1f}%)"
        )
    return lines


def grade_results() -> None:
    """Grade signals for finished games and post a short recap to Discord.

    A scores call costs 2 credits per sport. It is made only when a signal is
    waiting for a result and its game started 4 hours to 3 days ago (the
    scores API returns completed games for 3 days).
    """

    now = datetime.now(timezone.utc)
    try:
        pending = store.ungraded_signals(_utc_iso(now - timedelta(days=3)), _utc_iso(now - timedelta(hours=4)))
    except Exception:
        logger.exception("Could not read ungraded signals")
        return
    if not pending:
        logger.info("No signals waiting for results; skipping scores call")
        return
    tally = {"W": 0, "L": 0, "P": 0}
    for sport in sorted({sig["sport"] for sig in pending}):
        try:
            events = fetch_scores(sport, days_from=3)
        except OddsApiQuotaError as qe:
            logger.error("Odds API quota/rate limit encountered fetching scores: %s", qe)
            break
        except Exception:
            logger.exception("Failed to fetch %s scores", sport_label(sport))
            continue
        scores = {e.get("id"): final_scores(e) for e in events}
        for sig in pending:
            score = scores.get(sig["game_id"]) if sig["sport"] == sport else None
            if not score:
                continue
            try:
                result, pnl = grade_signal(sig, *score)
                store.set_result(sig["id"], result, pnl)
            except Exception:
                logger.exception("Could not grade signal %s", sig.get("id"))
                continue
            tally[result] += 1
    graded = sum(tally.values())
    logger.info("Graded %d of %d pending signal(s)", graded, len(pending))
    if graded:
        push(
            "Hard Rock Bet +EV Signals - Results",
            [f"Graded {graded} signal(s): {tally['W']}-{tally['L']}-{tally['P']} (W-L-P)"] + _kpi_lines(),
        )


def _passes_threshold(alert: Dict[str, object]) -> bool:
    """Ensure the alert's computed edge clears its configured threshold."""

    edge = float(alert.get("edge", 0.0) or 0.0)
    thr = alert.get("threshold")
    if isinstance(thr, (int, float)):
        threshold = float(thr)
    else:
        market = alert.get("market")
        if market == "ML":
            threshold = BASE_ML_EDGE
        else:
            threshold = BASE_SPREAD_EDGE
    return edge >= threshold - 1e-9

def _current_month_key(now: datetime | None = None) -> tuple[int, int]:
    now = now or datetime.now(timezone.utc)
    return now.year, now.month


def _reset_quota_notice(now: datetime | None = None) -> None:
    global _QUOTA_NOTIFIED_FOR
    current = _current_month_key(now)
    if _QUOTA_NOTIFIED_FOR and _QUOTA_NOTIFIED_FOR != current:
        logger.info(
            "New calendar month detected; re-enabling quota Discord notifications (previous=%04d-%02d)",
            _QUOTA_NOTIFIED_FOR[0],
            _QUOTA_NOTIFIED_FOR[1],
        )
        _QUOTA_NOTIFIED_FOR = None


def _notify_quota_once(now: datetime | None = None) -> None:
    global _QUOTA_NOTIFIED_FOR
    current = _current_month_key(now)
    if _QUOTA_NOTIFIED_FOR == current:
        logger.info(
            "Quota notice already delivered for %04d-%02d; suppressing duplicate Discord notification",
            current[0],
            current[1],
        )
        return
    push(
        "Hard Rock Bet +EV Signals - Quota",
        [
            "The Odds API credits are exhausted or rate-limited.",
            "Skipping this run to preserve budget.",
        ],
    )
    _QUOTA_NOTIFIED_FOR = current


def _extract_ref_prob_reason(exc: Exception) -> str | None:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, requests.Timeout):
            return "timeout"
        if isinstance(current, requests.HTTPError):
            status = getattr(current.response, "status_code", None)
            return f"HTTP {status}" if status else "HTTP error"
        current = current.__cause__ or current.__context__
    return None


def _candidate(g: Dict, sport: str, market: str, side: str, pick: str, odds: int,
               p_win: float, p_push: float, thr: float, line: float | None,
               ref_odds: int | None, note: str | None = None) -> Dict:
    """Build one priced opportunity (EV, Kelly, stake) for a Hard Rock quote."""

    k = kelly_fraction(p_win, odds, p_push)
    return {
        "game_id": g["game_id"], "sport": sport, "market": market, "pick": pick, "odds": odds,
        "p_true": p_win, "p_be": break_even_prob(odds, p_push), "p_push": p_push,
        "edge": expected_value_per_dollar(p_win, odds, p_push), "kelly": k,
        "stake": round(BANKROLL * clamp(KELLY_FRAC * max(0, k), 0.0, MAX_UNIT), 2),
        "threshold": thr, "side": side, "line": line, "ref_odds": ref_odds, "note": note,
        "event": f"{g['away']} @ {g['home']}", "start": g["start_utc"],
    }


def _candidates(g: Dict, pr: Dict, sport: str) -> List[Dict]:
    """Price every Hard Rock spread, total and moneyline side that has a reference."""

    out: List[Dict] = []
    prices = pr.get("prices") or {}
    for side in ("home", "away"):
        odds, line = g.get(f"odds_{side}"), g.get(f"line_{side}")
        if odds is None or line is None:
            continue
        mp = _spread_probs(pr, float(line))
        if mp is None:
            continue
        p_win, p_push, _, meta = mp
        out.append(_candidate(
            g, sport, "SPREAD", side, f"{g[side]} {float(line):+.1f}", odds, p_win, p_push,
            _spread_edge_threshold(meta, line), float(line), (prices.get(side) or {}).get(float(line)),
        ))
    total = g.get("total")
    for side in ("over", "under"):
        odds = g.get(f"odds_{side}")
        if odds is None or total is None:
            continue
        mp = _total_probs(pr, side, float(total))
        if mp is None:
            continue
        p_win, p_push, _, meta = mp
        # Line 0.0: the 3 and 7 key numbers are for spreads, not totals.
        out.append(_candidate(
            g, sport, "TOTAL", side, f"{side.title()} {float(total):.1f}", odds, p_win, p_push,
            _spread_edge_threshold(meta, 0.0), float(total), (prices.get(side) or {}).get(float(total)),
        ))
    ml = pr.get("ml") or {}
    for side in ("home", "away"):
        odds, p_true = g.get(f"ml_{side}"), ml.get(side)
        if odds is None or p_true is None:
            continue
        out.append(_candidate(
            g, sport, "ML", side, f"{g[side]} ML", odds, p_true, 0.0,
            _ml_edge_threshold(odds), None, (ml.get("prices") or {}).get(side),
        ))
    return out


def _best_per_market(cands: List[Dict]) -> List[Dict]:
    """Keep the best side of each market if it clears its threshold and a $1 stake."""

    alerts = []
    for market in ("SPREAD", "TOTAL", "ML"):
        sides = [c for c in cands if c["market"] == market]
        if not sides:
            continue
        best = max(sides, key=lambda c: c["edge"])
        if best["edge"] >= best["threshold"] and best["stake"] >= 1.0:
            alerts.append(best)
    return alerts


def _unpriced_lines(g: Dict, cands: List[Dict]) -> List[str]:
    """Hard Rock spread/total lines that no Pinnacle quote could price."""

    priced = {c["market"] for c in cands}
    out = []
    if g.get("line_home") is not None and "SPREAD" not in priced:
        out.append(f"spread {float(g['line_home']):+.1f}")
    if g.get("total") is not None and "TOTAL" not in priced:
        out.append(f"total {float(g['total']):.1f}")
    return out


def _log_game(g: Dict, cands: List[Dict]) -> None:
    parts = []
    for c in cands:
        team = g.get(c["side"])  # None for Over/Under
        pick = c["pick"].replace(team, abbr(team)) if team else c["pick"]
        ref = f" (P {c['ref_odds']:+d})" if c.get("ref_odds") is not None else ""
        parts.append(f"{pick} {c['odds']:+d}{ref} {c['edge']*100:+.1f}%")
    unpriced = _unpriced_lines(g, cands)
    if unpriced:
        parts.append("no Pinnacle price at " + ", ".join(unpriced))
    logger.info(
        "%s @ %s - %s | %s",
        abbr(g.get("away", "")), abbr(g.get("home", "")), g.get("start_utc"),
        " | ".join(parts) if parts else "no Hard Rock quotes",
    )


def _event_pick(g: Dict, q: Dict) -> str:
    """Pick text for an event-market quote, in the same form as the main poll."""

    market, side, line = q["market"], q["side"], q["line"]
    if market == "ML":
        return f"{g[side]} ML"
    if market == "SPREAD":
        return f"{g[side]} {line:+.1f}"
    if market == "TOTAL":
        return f"{side.title()} {line:.1f}"
    label = market.replace("player_", "").replace("_", " ")
    who = f"{q['player']} " if q.get("player") else ""
    point = f" {line:g}" if line is not None else ""
    return f"{who}{side.title()}{point} ({label})"


def _event_candidate(g: Dict, sport: str, q: Dict) -> Dict:
    """Turn a scan result into a priced opportunity with its EV threshold."""

    odds, line, market = q["odds"], q["line"], q["market"]
    whole = line is not None and abs(line - round(line)) < 1e-6
    if q["source"] == "consensus":
        # A consensus of soft books is a weaker reference than Pinnacle.
        thr = max(MIN_EDGE_EVENT, 2.0 * _long_odds_edge(odds))
        note = f"Ref: consensus of {q['books']} books"
    else:
        base = BASE_ML_EDGE if market == "ML" else _spread_edge_threshold({"whole": whole}, 0.0)
        thr = max(base, _long_odds_edge(odds))
        note = "Ref: Pinnacle"
    return _candidate(g, sport, market, q["side"], _event_pick(g, q), odds, q["p"], 0.0, thr, line, q["ref_odds"], note)


def _event_books() -> tuple[str, ...]:
    """Books for an event-odds call. Up to 10 books cost the same as one region."""

    books = (HR_KEYS[0], REF_KEY) + tuple(b for b in EVENT_BOOKS if b not in HR_KEYS + (REF_KEY,))
    if len(books) > 10:
        logger.warning("EVENT_BOOKS gives %d books; more than 10 raises the cost of each event call", len(books))
    return books


def _scan_event_markets(sport: str, events: List[Dict], games: List[Dict],
                        alerted: set, unpriced: set, max_age_s: float) -> List[Dict]:
    """Price Hard Rock's event markets for the next few games (opt-in, costs credits).

    ``alerted`` holds (game_id, market) pairs the main poll already alerted;
    those markets are skipped to avoid a second, correlated alert. Games in
    ``unpriced`` (a main line that Pinnacle's main line could not price) go
    first: alternate lines help them the most.
    """

    now = datetime.now(timezone.utc)
    horizon = _utc_iso(now + timedelta(hours=EVENT_SCAN_HOURS))
    due = [
        g for g in games
        if g["start_utc"] <= horizon
        and time.time() - _EVENT_SCANNED.get(g["game_id"], 0.0) >= EVENT_SCAN_GAP_MIN * 60.0
    ]
    due.sort(key=lambda g: (g["game_id"] not in unpriced, g["start_utc"]))
    featured = {e.get("id"): e for e in events}
    alerts: List[Dict] = []
    for g in due[:max(0, EVENT_SCAN_MAX)]:
        try:
            extra = fetch_event_odds(sport, g["game_id"], EVENT_MARKETS, _event_books())
        except OddsApiQuotaError as qe:
            logger.error("Odds API quota/rate limit encountered fetching event odds: %s", qe)
            break
        except Exception:
            logger.exception("Failed to fetch event odds for %s @ %s", g["away"], g["home"])
            continue
        _EVENT_SCANNED[g["game_id"]] = time.time()
        if extra.get("id") != g["game_id"]:
            logger.warning("Event odds for %s @ %s came back empty or for another game; skipped", g["away"], g["home"])
            continue
        merged = merge_events(featured.get(g["game_id"]) or {}, extra)
        quotes = scan_event(merged, HR_KEYS, REF_KEY, now, EVENT_MIN_BOOKS, max_age_s)
        best: Dict[tuple, Dict] = {}
        for q in quotes:
            if (g["game_id"], q["market"]) in alerted:
                continue
            cand = _event_candidate(g, sport, q)
            if cand["edge"] < cand["threshold"] or cand["stake"] < 1.0:
                continue
            key = (q["market"], q.get("player") or "")
            if key not in best or cand["edge"] > best[key]["edge"]:
                best[key] = cand
        logger.info(
            "Event scan %s @ %s: %d Hard Rock quote(s) priced, %d above threshold",
            abbr(g["away"]), abbr(g["home"]), len(quotes), len(best),
        )
        alerts.extend(best.values())
    return alerts


def run_once(sport: str | None = None):
    sport = sport or SPORTS[0]
    title = _title(sport)
    _reset_quota_notice()
    # One call returns Hard Rock and Pinnacle together (same cost as one book).
    try:
        events = fetch_odds_events(sport, MARKETS)
    except OddsApiQuotaError as qe:
        logger.error("Odds API quota/rate limit encountered fetching odds: %s", qe)
        _notify_quota_once()
        return
    except Exception as exc:
        logger.exception("Failed to fetch odds: %s", exc)
        reason = _extract_ref_prob_reason(exc)
        message = "Failed to fetch Hard Rock and Pinnacle odds; aborting."
        if reason:
            message = f"Failed to fetch Hard Rock and Pinnacle odds ({reason}); aborting."
        push(title + " - Error", [message])
        return
    save_snapshot(sport, events, os.path.dirname(store.DB_PATH) or ".")
    max_age_s = MAX_QUOTE_AGE_MIN * 60.0
    games = parse_hr_games(events, days_from=MAX_DAYS_AHEAD, max_quote_age_s=max_age_s)
    logger.info("Fetched %d upcoming %s games from Hard Rock", len(games), sport_label(sport))
    if not games:
        logger.info("No upcoming Hard Rock %s games found; skipping notifications.", sport_label(sport))
        return
    # Change detection: bank next poll if nothing moved at either book
    sig = board_signature(events)
    if _LAST_SIG.get(sport) is not None and sig == _LAST_SIG[sport]:
        logger.debug("No movement since last sample; will skip next scheduled poll to bank budget")
        _SKIP_NEXT[sport] = True
    _LAST_SIG[sport] = sig
    ref = reference_probs_from_events(events, games, max_quote_age_s=max_age_s)
    # Only consider games that have Pinnacle reference probabilities
    games = [g for g in games if g["game_id"] in ref]
    logger.info("%d games matched to Pinnacle references", len(games))
    if not games:
        logger.info("No upcoming games matched Pinnacle references; skipping notifications.")
        return
    _update_closing(ref, sport)

    alerts: List[Dict] = []
    candidates: List[Dict] = []
    unpriced: set = set()
    for g in games:
        cands = _candidates(g, ref[g["game_id"]], sport)
        _log_game(g, cands)
        if _unpriced_lines(g, cands):
            unpriced.add(g["game_id"])
        candidates.extend(cands)
        alerts.extend(_best_per_market(cands))
    alerts = [a for a in alerts if _passes_threshold(a)]

    if EVENT_MARKETS:
        alerted = {(a["game_id"], a["market"]) for a in alerts}
        alerts.extend(_scan_event_markets(sport, events, games, alerted, unpriced, max_age_s))

    forced = False
    if not alerts and TEST_FORCE_OPPS:
        logger.info("Test mode: forcing %d opportunity/ies for notification", TEST_FORCE_COUNT)
        # Ensure we have a visible stake in test mode
        forced_cands = [dict(c, stake=max(1.0, c["stake"])) for c in candidates]
        forced_cands.sort(key=lambda a: a["edge"], reverse=True)
        alerts = forced_cands[:max(0, TEST_FORCE_COUNT)]
        forced = True

    if not alerts:
        logger.info("No +EV opportunities found above threshold")
        # Allow testing Discord notifications even when no picks are available
        test_notify = os.getenv("TEST_NOTIFY", "").strip() not in ("", "0", "false", "False")
        # If invoked in RUN_ONCE mode, also post a concise empty message to Discord
        run_once_flag = os.getenv("RUN_ONCE", "").strip() not in ("", "0", "false", "False")
        if test_notify:
            push(title + " - Test", ["No +EV opportunities found above threshold."])
        elif run_once_flag:
            push(title, ["No +EV opportunities found above threshold."])
        return
    alerts.sort(key=lambda a:a["edge"], reverse=True)
    lines=[]
    def _fmt_kickoff_local(iso_utc: str) -> str:
        try:
            ts = iso_utc.replace("Z","+00:00")
            dt = datetime.fromisoformat(ts)
            local = dt.astimezone()
            return local.strftime("%a %H:%M")
        except Exception:
            return iso_utc

    sent = 0
    for a in alerts:
        if sent >= MAX_NOTIFICATIONS:
            break
        inserted = True
        if not forced:
            inserted = save_signal(a)
        if not inserted:
            logger.info(
                "Skipping duplicate alert for %s (%s at %s) — already notified",
                a.get("event"),
                a.get("pick"),
                a.get("odds"),
            )
            continue
        # Discord: minimal, readable, with emojis
        away, home = a['event'].split(' @ ')
        title_line = f"{abbr(away)} @ {abbr(home)} — {_fmt_kickoff_local(a['start'])} 👊 {a['edge']*100:+.1f}% EV"
        # Ensure American odds include a '+' sign for positive values
        pick_line = f"* Pick: {a['pick']} at {a['odds']:+d}"
        stake_line = f"* Stake: ${a['stake']:.2f}"
        note_line = f"\n* {a['note']}" if a.get("note") else ""
        lines.append(f"\n{title_line}\n{pick_line}\n{stake_line}{note_line}")
        sent += 1

    if not lines:
        logger.info("All candidate alerts already notified; skipping Discord push")
        return

    logger.info("Pushing %d alert(s) to Discord%s", len(lines), " (test)" if forced else "")
    push(title + (" - Test" if forced else ""), lines)

def _alloc_times(start: str, end: str, count: int) -> list[str]:
    from datetime import datetime as _dt
    fmt = "%H:%M"
    s = _dt.strptime(start, fmt)
    e = _dt.strptime(end, fmt)
    total = int((e - s).total_seconds() // 60)
    if total <= 0 or count <= 0:
        return []
    if count == 1:
        return [start]
    step = max(1, round(total / (count - 1)))
    times = []
    for i in range(count):
        m = min(total, i * step)
        t = (s.replace()) + timedelta(minutes=int(m))
        times.append(t.strftime(fmt))
    return sorted(list(dict.fromkeys(times)))

def _schedule_at(day: str, times: list[str], tag: str):
    for t in times:
        getattr(schedule.every(), day).at(t).do(_scheduled_job, tag, NFL).tag("poll", tag)

def _scheduled_job(tag: str, sport: str = NFL):
    if _SKIP_NEXT.get(sport):
        logger.info("Skipping poll (banked) — tag=%s", tag)
        _SKIP_NEXT[sport] = False
        return
    run_once(sport)

def _schedule_nfl():
    use_opt = os.getenv("USE_OPT_SCHEDULE", "1").strip() not in ("", "0", "false", "False")
    if not use_opt:
        schedule.every().sunday.at(SUNDAY_RUN_TIME).do(run_once, NFL).tag("poll", "sun")
        schedule.every().day.at(WEEKDAY_RUN_TIME).do(run_once, NFL).tag("poll", "wk")
        return

    # Scale down in 5-Sunday months (~20%)
    from datetime import date
    import calendar
    today = date.today()
    _, days_in_month = calendar.monthrange(today.year, today.month)
    sundays = sum(1 for d in range(1, days_in_month + 1) if date(today.year, today.month, d).weekday() == 6)
    scale = 0.8 if sundays >= 5 else 1.0
    def sc(n: int) -> int:
        return max(1, int(round(n * scale)))

    # Sunday 1pm slate (halve polls to preserve Odds API credits)
    _schedule_at("sunday", _alloc_times("11:30", "11:45", sc(4)), "sun_1p_inactives")
    _schedule_at("sunday", _alloc_times("12:30", "12:59", sc(6)), "sun_1p_final")

    # Sunday 4:25pm slate
    _schedule_at("sunday", _alloc_times("14:55", "15:10", sc(3)), "sun_425_inactives")
    _schedule_at("sunday", _alloc_times("16:05", "16:25", sc(2)), "sun_425_final")

    # SNF (approx 20:20): T−75 to T−10
    _schedule_at("sunday", _alloc_times("19:05", "20:10", sc(3)), "snf")

    # MNF (approx 20:15)
    _schedule_at("monday", _alloc_times("19:00", "20:05", sc(3)), "mnf")

    # TNF (approx 20:15)
    _schedule_at("thursday", _alloc_times("19:00", "20:05", sc(3)), "tnf")

    # Sunday night openers for next week
    _schedule_at("sunday", _alloc_times("20:00", "23:00", sc(3)), "sun_openers")

    # Friday game-status window
    _schedule_at("friday", _alloc_times("15:30", "18:30", sc(2)), "fri_status")

    # Saturday limits rise
    _schedule_at("saturday", _alloc_times("18:00", "23:30", sc(2)), "sat_limits")

    logger.info("Optimized NFL poll schedule installed (scale=%.2f).", scale)


def estimate_monthly_credits() -> float:
    """Worst-case Odds API credits per month for the installed poll schedule."""

    per_poll = len(MARKETS) + (max(0, EVENT_SCAN_MAX) * len(EVENT_MARKETS) if EVENT_MARKETS else 0)
    polls_per_week = sum(1 if job.start_day else 7 for job in schedule.get_jobs("poll"))
    return polls_per_week * per_poll * 30.4 / 7.0


def schedule_jobs():
    schedule.every().day.at(GRADE_RUN_TIME).do(grade_results).tag("grade")
    for sport in SPORTS:
        if sport == NFL:
            _schedule_nfl()
            continue
        # Other sports play most days: poll each day at fixed times.
        for t in DAILY_POLL_TIMES:
            schedule.every().day.at(t).do(_scheduled_job, f"{sport}@{t}", sport).tag("poll", sport)
        logger.info("%s polls daily at %s", sport_label(sport), ", ".join(DAILY_POLL_TIMES))

    credits = estimate_monthly_credits()
    over = credits > MONTHLY_CREDITS
    (logger.warning if over else logger.info)(
        "Estimated Odds API use: up to ~%.0f credits/month for polls (MONTHLY_CREDITS=%d)%s",
        credits, MONTHLY_CREDITS,
        " — over budget: reduce SPORTS, DAILY_POLL_TIMES, MARKETS or EVENT_MARKETS" if over else "",
    )
    logger.info("Schedule installed. First run firing now.")
    for sport in SPORTS:
        run_once(sport)
    # TODO(one-shot): Consider skipping immediate run when in strict schedule-only mode

if __name__=="__main__":
    # Simple startup: run once or start scheduler (no Discord listener)
    if os.getenv("RUN_ONCE", "").strip() not in ("", "0", "false", "False"):
        for _sport in SPORTS:
            run_once(_sport)
    else:
        schedule_jobs()
        while True:
            schedule.run_pending()
            idle = schedule.idle_seconds()
            if idle is None:
                time.sleep(1)
            elif idle <= 0:
                # Overdue or clock skew; avoid a tight loop but retry soon.
                time.sleep(1)
            else:
                # Cap wake-ups at 5m so clock skew or schedule changes are picked up promptly.
                time.sleep(min(idle, 300.0))
