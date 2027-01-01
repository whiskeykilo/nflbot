import os, time, schedule, logging, requests
from typing import List, Dict
from datetime import datetime, timezone, timedelta
from app.adapters.odds_api import fetch_odds_events, fetch_scores, board_signature
from app.adapters.hardrock_odds import parse_hr_games
from app.adapters.reference_probs import reference_probs_from_events
from app.core.errors import OddsApiQuotaError
from app.core.ev import expected_value_per_dollar, kelly_fraction, break_even_prob, payout_multiple
from app.core.grade import final_scores, grade_signal
from app.core.spreads import map_hr_to_probs as map_probs
from app.core import store
from app.core.store import save_signal
from app.core.notify import push

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)
_LAST_SIG: str | None = None
_SKIP_NEXT: bool = False
_QUOTA_NOTIFIED_FOR: tuple[int, int] | None = None

BANKROLL        = float(os.getenv("BANKROLL","500"))
def _clamp_edge(value: str, floor: float = 0.03) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return floor
    return parsed if parsed >= floor else floor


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
TITLE      = "NFL +EV Signals on Hard Rock Bet"

BASE_SPREAD_EDGE = max(MIN_EDGE, 0.03)
BASE_ML_EDGE = max(MIN_EDGE_ML, 0.03)

# When to run scheduled jobs
SUNDAY_RUN_TIME  = os.getenv("SUNDAY_RUN_TIME", "12:00")
WEEKDAY_RUN_TIME = os.getenv("WEEKDAY_RUN_TIME", "09:00")

def clamp(x, lo, hi): return max(lo, min(hi, x))


def _spread_edge_threshold(meta: Dict[str, bool] | None, line: float | int | None) -> float:
    """Return the minimum EV required for a spread opportunity."""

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


def _ml_edge_threshold(odds: int | None) -> float:
    """Return the minimum EV required for a moneyline opportunity.

    An error of ``ML_PROB_MARGIN`` in the fair probability changes EV by that
    margin times the decimal odds, so longer odds need a larger edge.
    """

    thr = BASE_ML_EDGE
    if odds is None:
        return thr
    return max(thr, ML_PROB_MARGIN * (payout_multiple(int(odds)) + 1.0))


def _spread_probs(pr: Dict | None, line: float):
    """Map a Hard Rock spread to conservative (p_win, p_push, p_lose, meta).

    The favorite side uses the low favorite ladder. The underdog side uses the
    high one, which gives the low underdog probability.
    """

    pr = pr or {}
    ladder = pr.get("fav_ladder") or {}
    if line > 0:
        ladder = pr.get("fav_ladder_hi") or ladder
    if not ladder:
        return None
    return map_probs("", float(line), ladder, MAX_INTERP_GAP)


def _utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _update_closing(ref: Dict[str, Dict]) -> None:
    """Snapshot the Pinnacle fair price for every open signal.

    Runs on each poll before new alerts are saved. The last snapshot before
    kickoff is the closing line. CLV is the EV of the alerted price against
    that closing fair probability.
    """

    try:
        signals = store.open_signals(_utc_iso(datetime.now(timezone.utc)))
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

    side = sig["side"]
    if not pr or side not in ("home", "away"):
        return 0
    p = line = ref_odds = clv = None
    if sig["market"] == "ML":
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

    The scores call costs 2 credits. It is made only when a signal is waiting
    for a result and its game started 4 hours to 3 days ago (the scores API
    returns completed games for 3 days).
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
    try:
        events = fetch_scores(days_from=3)
    except OddsApiQuotaError as qe:
        logger.error("Odds API quota/rate limit encountered fetching scores: %s", qe)
        return
    except Exception:
        logger.exception("Failed to fetch scores")
        return
    scores = {e.get("id"): final_scores(e) for e in events}
    tally = {"W": 0, "L": 0, "P": 0}
    for sig in pending:
        score = scores.get(sig["game_id"])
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
            TITLE + " - Results",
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

def _hr_signature(games: list[dict]) -> str:
    try:
        items = []
        for g in games:
            items.append((
                g.get("game_id"),
                g.get("line_home"), g.get("line_away"),
                g.get("odds_home"), g.get("odds_away"),
                g.get("ml_home"), g.get("ml_away"),
            ))
        items.sort()
        return str(items)
    except Exception:
        return ""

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
        TITLE + " - Quota",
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


def run_once():
    _reset_quota_notice()
    # One call returns Hard Rock and Pinnacle together (same cost as one book).
    try:
        events = fetch_odds_events()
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
        push(TITLE + " - Error", [message])
        return
    max_age_s = MAX_QUOTE_AGE_MIN * 60.0
    games = parse_hr_games(events, days_from=MAX_DAYS_AHEAD, max_quote_age_s=max_age_s)
    logger.info("Fetched %d upcoming games from Hard Rock (spreads & MLs)", len(games))
    if not games:
        logger.info("No upcoming Hard Rock NFL games found; skipping notifications.")
        return
    # Change detection: bank next poll if nothing moved
    global _LAST_SIG, _SKIP_NEXT
    sig = board_signature(events) + _hr_signature(games)
    if _LAST_SIG is not None and sig == _LAST_SIG:
        logger.debug("No movement since last sample; will skip next scheduled poll to bank budget")
        _SKIP_NEXT = True
    _LAST_SIG = sig
    ref = reference_probs_from_events(events, games, max_quote_age_s=max_age_s)
    # Only consider games that have Pinnacle reference probabilities
    games = [g for g in games if g["game_id"] in ref]
    logger.info("%d games matched to Pinnacle references", len(games))
    if not games:
        logger.info("No upcoming games matched Pinnacle references; skipping notifications.")
        return
    _update_closing(ref)
    def _interp_prob(side_map: Dict[float, float], target: float) -> float | None:
        if target in side_map:
            return side_map[target]
        if not side_map:
            return None
        xs = sorted(side_map.keys())
        # find neighbors
        lo = None
        hi = None
        for x in xs:
            if x <= target:
                lo = x
            if x >= target and hi is None:
                hi = x
        if lo is None or hi is None:
            return None
        if lo == hi:
            return side_map[lo]
        p_lo = side_map[lo]
        p_hi = side_map[hi]
        t = (target - lo) / (hi - lo)
        return p_lo + t * (p_hi - p_lo)

    def _push_prob(side_map: Dict[float, float], line: float) -> float:
        # Pushes occur on whole numbers only; approximate mass between +/- 0.5
        if line is None:
            return 0.0
        if abs(line - round(line)) > 1e-6:
            return 0.0
        p_m = _interp_prob(side_map, line - 0.5)
        p_p = _interp_prob(side_map, line + 0.5)
        if p_m is None or p_p is None:
            return 0.0
        return max(0.0, abs(p_m - p_p))

    # Team abbreviations for cleaner logs/notifications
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
    def abbr(name:str)->str: return TEAM_ABBR.get(name, name)

    # Log concise matched games; only include EV when calculable via ladder
    for g in games:
        rid = g["game_id"]
        pr = ref.get(rid, {})
        oh = g.get("odds_home")
        oa = g.get("odds_away")
        lh = g.get("line_home")
        la = g.get("line_away")
        ladder = (pr or {}).get("ladder", {})
        ladder_h = ladder.get("home", {})
        ladder_a = ladder.get("away", {})
        fav_ladder = (pr or {}).get("fav_ladder", {})
        prices = (pr or {}).get("prices", {})
        prices_h = prices.get("home", {})
        prices_a = prices.get("away", {})
        ml_ref = (pr or {}).get("ml", {})
        ml_ref_prices = ml_ref.get("prices", {})
        ml_ph = ml_ref.get("home")
        ml_pa = ml_ref.get("away")

        ev_h = ev_a = None
        ev_mlh = ev_mla = None
        skip_parts = []
        if oh is not None and lh is not None and fav_ladder:
            mp = _spread_probs(pr, float(lh))
            if mp is not None:
                p_win, p_push, _, _meta = mp
                ev_h = expected_value_per_dollar(p_win, oh, p_push)
            else:
                skip_parts.append(f"H {float(lh):+0.1f}")
        if oa is not None and la is not None and fav_ladder:
            mp = _spread_probs(pr, float(la))
            if mp is not None:
                p_win, p_push, _, _meta = mp
                ev_a = expected_value_per_dollar(p_win, oa, p_push)
            else:
                skip_parts.append(f"A {float(la):+0.1f}")

        mlh = g.get("ml_home")
        mla = g.get("ml_away")
        if mlh is not None and ml_ph is not None:
            ev_mlh = expected_value_per_dollar(ml_ph, mlh, 0.0)
        if mla is not None and ml_pa is not None:
            ev_mla = expected_value_per_dollar(ml_pa, mla, 0.0)

        # Choose nearest Pinnacle display prices to HR lines for log context
        def nearest_price(pr_map:Dict[float,int], target:float):
            if not pr_map:
                return None, None
            key = min(pr_map.keys(), key=lambda x: abs(x-target))
            return pr_map.get(key), key

        ph, ph_line = (nearest_price(prices_h, float(lh)) if lh is not None else (None, None))
        pa, pa_line = (nearest_price(prices_a, float(la)) if la is not None else (None, None))
        mph = ml_ref_prices.get("home") if ml_ref_prices else None
        mpa = ml_ref_prices.get("away") if ml_ref_prices else None

        # Log even if EV not available, but keep concise
        logger.info(
            "%s @ %s - %s | HR: H %s(%s) A %s(%s) | P: H %s(%s) A %s(%s)%s",
            abbr(g.get("away","")), abbr(g.get("home","")), g.get("start_utc"),
            oh, (f"{lh:+.1f}" if lh is not None else "-"),
            oa, (f"{la:+.1f}" if la is not None else "-"),
            (ph if ph is not None else "-"), (f"{ph_line:+.1f}" if ph_line is not None else "-"),
            (pa if pa is not None else "-"), (f"{pa_line:+.1f}" if pa_line is not None else "-"),
            (" | EV " + " ".join(filter(None,[f"H {ev_h*100:+.1f}%" if ev_h is not None else None, f"A {ev_a*100:+.1f}%" if ev_a is not None else None]))) if (ev_h is not None or ev_a is not None) else "",
        )
        if mlh is not None or mla is not None:
            logger.info(
                "%s @ %s - %s | HR ML: H %s A %s | P ML: H %s A %s%s",
                abbr(g.get("away","")), abbr(g.get("home","")), g.get("start_utc"),
                mlh if mlh is not None else "-", mla if mla is not None else "-",
                mph if mph is not None else "-", mpa if mpa is not None else "-",
                (" | EV " + " ".join(filter(None,[f"H {ev_mlh*100:+.1f}%" if ev_mlh is not None else None, f"A {ev_mla*100:+.1f}%" if ev_mla is not None else None]))) if (ev_mlh is not None or ev_mla is not None) else "",
            )
        if skip_parts:
            logger.debug(
                "EV unavailable (no nearby Pinnacle alt lines <= %.2f): %s @ %s — %s",
                MAX_INTERP_GAP,
                abbr(g.get("away","")),
                abbr(g.get("home","")),
                ", ".join(skip_parts),
            )
    if not games:
        logger.warning("No Pinnacle reference odds matched upcoming games")
        push(TITLE + " - Error", ["No Pinnacle odds found for upcoming games; aborting."])
        return
    alerts=[]
    for g in games:
        rid=g["game_id"]; pr=ref.get(rid)
        if not pr: continue
        fav_ladder = (pr or {}).get("fav_ladder", {})
        # ----- Spreads -----
        evals=[]
        for side in ("home","away"):
            odds=g.get(f"odds_{side}")
            line=g.get(f"line_{side}")
            if odds is None or line is None:
                continue
            if not fav_ladder:
                continue
            mp = _spread_probs(pr, float(line))
            if mp is None:
                continue
            p_win, p_push, _, meta = mp
            ev=expected_value_per_dollar(p_win, odds, p_push)
            k=kelly_fraction(p_win, odds, p_push)
            stake=round(BANKROLL*clamp(KELLY_FRAC*max(0,k),0.0,MAX_UNIT),2)
            thr = _spread_edge_threshold(meta, line)
            evals.append((ev,side,odds,p_win,k,stake,line,p_push,thr))
        if evals:
            ev,side,odds,p_true,k,stake,line,p_push,thr=max(evals,key=lambda x:x[0])
            if ev>=thr and stake>=1.0:
                team=g["home"] if side=="home" else g["away"]
                pick=f"{team} {line:+.1f}"
                p_be = break_even_prob(odds, p_push)
                ref_odds = ((pr.get("prices") or {}).get(side) or {}).get(float(line))
                a={"game_id":rid,"market":"SPREAD","pick":pick,"odds":odds,
                   "p_true":p_true,"p_be":p_be,"p_push":p_push,
                   "edge":ev,"kelly":k,"stake":stake,
                   "threshold":thr,
                   "side":side,"line":float(line),"ref_odds":ref_odds,
                   "event":f"{g['away']} @ {g['home']}","start":g["start_utc"]}
                alerts.append(a)
        # ----- Moneylines -----
        ml = (pr or {}).get("ml", {})
        ml_evals=[]
        for side in ("home","away"):
            odds = g.get(f"ml_{side}")
            p_true = ml.get(side)
            if odds is None or p_true is None:
                continue
            ev = expected_value_per_dollar(p_true, odds, 0.0)
            k = kelly_fraction(p_true, odds, 0.0)
            stake = round(BANKROLL*clamp(KELLY_FRAC*max(0,k),0.0,MAX_UNIT),2)
            ml_evals.append((ev, side, odds, p_true, k, stake))
        if ml_evals:
            ev, side, odds, p_true, k, stake = max(ml_evals, key=lambda x:x[0])
            thr_ml = _ml_edge_threshold(odds)
            if ev >= thr_ml and stake >= 1.0:
                team = g["home"] if side == "home" else g["away"]
                pick = f"{team} ML"
                p_be = break_even_prob(odds, 0.0)
                a={"game_id":rid,"market":"ML","pick":pick,"odds":odds,
                   "p_true":p_true,"p_be":p_be,"p_push":0.0,
                   "edge":ev,"kelly":k,"stake":stake,
                   "threshold":thr_ml,
                   "side":side,"line":None,"ref_odds":(ml.get("prices") or {}).get(side),
                   "event":f"{g['away']} @ {g['home']}","start":g["start_utc"]}
                alerts.append(a)

    alerts = [a for a in alerts if _passes_threshold(a)]

    forced = False
    if not alerts and TEST_FORCE_OPPS:
        logger.info("Test mode: forcing %d opportunity/ies for notification", TEST_FORCE_COUNT)
        candidates=[]
        for g in games:
            rid = g["game_id"]; pr = ref.get(rid)
            if not pr:
                continue
            fav_ladder = (pr or {}).get("fav_ladder", {})
            evals=[]
            for side in ("home","away"):
                odds = g.get(f"odds_{side}")
                line = g.get(f"line_{side}")
                if odds is None or line is None:
                    continue
                if not fav_ladder:
                    continue
                mp = _spread_probs(pr, float(line))
                if mp is None:
                    continue
                p_win, p_push, _, _meta = mp
                ev = expected_value_per_dollar(p_win, odds, p_push)
                k = kelly_fraction(p_win, odds, p_push)
                stake = round(BANKROLL*clamp(KELLY_FRAC*max(0,k),0.0,MAX_UNIT),2)
                # Ensure we have a visible stake in test mode
                stake = max(1.0, stake)
                p_be = break_even_prob(odds, p_push)
                candidates.append({
                    "game_id": rid,
                    "market": "SPREAD",
                    "pick": f"{g['home'] if side=='home' else g['away']} {line:+.1f}",
                    "odds": odds,
                    "p_true": p_win,
                    "p_be": p_be,
                    "p_push": p_push,
                    "edge": ev,
                    "kelly": k,
                    "stake": stake,
                    "event": f"{g['away']} @ {g['home']}",
                    "start": g["start_utc"],
                })
            ml = (pr or {}).get("ml", {})
            for side in ("home","away"):
                odds = g.get(f"ml_{side}")
                p_true = ml.get(side)
                if odds is None or p_true is None:
                    continue
                ev = expected_value_per_dollar(p_true, odds, 0.0)
                k = kelly_fraction(p_true, odds, 0.0)
                stake = round(BANKROLL*clamp(KELLY_FRAC*max(0,k),0.0,MAX_UNIT),2)
                stake = max(1.0, stake)
                p_be = break_even_prob(odds, 0.0)
                candidates.append({
                    "game_id": rid,
                    "market": "ML",
                    "pick": f"{g['home'] if side=='home' else g['away']} ML",
                    "odds": odds,
                    "p_true": p_true,
                    "p_be": p_be,
                    "p_push": 0.0,
                    "edge": ev,
                    "kelly": k,
                    "stake": stake,
                    "event": f"{g['away']} @ {g['home']}",
                    "start": g["start_utc"],
                })
        candidates.sort(key=lambda a:a["edge"], reverse=True)
        alerts = candidates[:max(0, TEST_FORCE_COUNT)]
        forced = True

    if not alerts:
        logger.info("No +EV opportunities found above threshold")
        # Allow testing Discord notifications even when no picks are available
        test_notify = os.getenv("TEST_NOTIFY", "").strip() not in ("", "0", "false", "False")
        # If invoked in RUN_ONCE mode, also post a concise empty message to Discord
        run_once_flag = os.getenv("RUN_ONCE", "").strip() not in ("", "0", "false", "False")
        if test_notify:
            push(TITLE + " - Test", ["No +EV opportunities found above threshold."])
        elif run_once_flag:
            push(TITLE, ["No +EV opportunities found above threshold."])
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
    MAX_NOTIFICATIONS = 5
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
        lines.append(f"\n{title_line}\n{pick_line}\n{stake_line}")
        sent += 1

    if not lines:
        logger.info("All candidate alerts already notified; skipping Discord push")
        return

    logger.info("Pushing %d alert(s) to Discord%s", len(lines), " (test)" if forced else "")
    push(TITLE + (" - Test" if forced else ""), lines)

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
        getattr(schedule.every(), day).at(t).do(_scheduled_job, tag).tag(tag)

def _scheduled_job(tag: str):
    global _SKIP_NEXT
    if _SKIP_NEXT:
        logger.info("Skipping poll (banked) — tag=%s", tag)
        _SKIP_NEXT = False
        return
    run_once()

def schedule_jobs():
    use_opt = os.getenv("USE_OPT_SCHEDULE", "1").strip() not in ("", "0", "false", "False")
    schedule.every().day.at(GRADE_RUN_TIME).do(grade_results).tag("grade")
    if not use_opt:
        schedule.every().sunday.at(SUNDAY_RUN_TIME).do(run_once).tag("sun")
        schedule.every().day.at(WEEKDAY_RUN_TIME).do(run_once).tag("wk")
        run_once()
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

    logger.info("Optimized poll schedule installed (scale=%.2f). First run firing now.", scale)
    run_once()
    # TODO(one-shot): Consider skipping immediate run when in strict schedule-only mode

if __name__=="__main__":
    # Simple startup: run once or start scheduler (no Discord listener)
    if os.getenv("RUN_ONCE", "").strip() not in ("", "0", "false", "False"):
        run_once()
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
