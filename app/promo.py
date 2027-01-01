"""Price a Hard Rock promotion: is it +EV, and how much to stake?

Usage:
    python -m app.promo boost   --boost 30 [--max-stake 25] BET   # profit boost
    python -m app.promo price   BET                               # odds boost or any price
    python -m app.promo bonus   --amount 25 BET                   # bonus bet (stake not returned)
    python -m app.promo nosweat --stake 50 [--conversion 0.7] BET # lose -> bonus bet back

BET is one of:
    --team Cowboys [--market ml|spread|total] [--side over|under] [--line -2.5] [--odds -105] [--sport nfl]
        Live lookup. Uses the bot's last odds snapshot if it is fresh, else
        one API call. --odds and --line default to Hard Rock's current quote.
    --odds +150 --ref=+150/-170     sharp price for the pick / for the other side
    --odds +150 --prob 0.41         your own fair win probability
    --leg=+150:+150/-170 --leg=-110:0.52 ...   parlay legs, each HR_ODDS:REF

Write values that start with "-" with "=" (for example --ref=-170/+150).
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import List, Optional, Tuple

from app.adapters import odds_api
from app.adapters.hardrock_odds import parse_hr_games
from app.adapters.reference_probs import reference_probs_from_events
from app.core import promo, store
from app.core.ev import payout_multiple
from app.core.pricing import spread_probs, total_probs

BANKROLL = float(os.getenv("BANKROLL", "500"))
KELLY_FRAC = float(os.getenv("KELLY_FRACTION", "0.5"))
MAX_UNIT = float(os.getenv("MAX_UNIT", "0.02"))
MAX_INTERP_GAP = float(os.getenv("MAX_INTERP_GAP", "1.0"))
MAX_QUOTE_AGE_MIN = float(os.getenv("MAX_QUOTE_AGE_MIN", "20"))


class PromoError(Exception):
    """A problem with the request that the user can fix."""


def _odds(text: str) -> int:
    try:
        value = int(str(text).strip().replace("+", ""))
    except ValueError:
        raise PromoError(f"'{text}' is not American odds (examples: +150, -110)")
    if abs(value) < 100:
        raise PromoError(f"'{text}' is not American odds (must be +100 or more, or -100 or less)")
    return value


def _ref_prob(text: str) -> Tuple[float, str]:
    """Parse a reference: 'PICK/OTHER' sharp prices, or a probability."""
    text = str(text).strip()
    if "/" in text:
        pick, other = (_odds(x) for x in text.split("/", 1))
        return promo.fair_prob_from_prices(pick, other), f"sharp price {pick:+d}/{other:+d}, conservative de-vig"
    try:
        p = float(text)
    except ValueError:
        raise PromoError(f"'{text}' is not a reference (use PICK/OTHER prices or a probability)")
    if p > 1.0:
        p /= 100.0
    if not 0.0 < p < 1.0:
        raise PromoError(f"probability '{text}' must be between 0 and 1")
    return p, "your probability"


def _sport_key(name: Optional[str]) -> str:
    if not name:
        return (os.getenv("SPORTS", odds_api.NFL).split(",")[0] or odds_api.NFL).strip()
    for key, label in odds_api.SPORT_LABELS.items():
        if name.lower() in (key, label.lower()):
            return key
    return name


def _lookup(args) -> Tuple[str, int, float, float, str]:
    """Find the pick in live odds. Returns (label, hr_odds, p_win, p_push, source)."""
    sport = _sport_key(args.sport)
    directory = os.path.dirname(store.DB_PATH) or "."
    events = odds_api.load_snapshot(sport, directory, args.max_age * 60.0)
    source = "saved snapshot"
    if events is None:
        events = odds_api.fetch_odds_events(sport)
        odds_api.save_snapshot(sport, events, directory)
        source = "live call"
    max_age_s = MAX_QUOTE_AGE_MIN * 60.0 if source == "live call" else None
    games = parse_hr_games(events, max_quote_age_s=max_age_s)
    needle = args.team.lower()
    hits = [g for g in games if needle in (g["home"] or "").lower() or needle in (g["away"] or "").lower()]
    if not hits:
        raise PromoError(f"no upcoming {odds_api.sport_label(sport)} game matches '{args.team}'")
    g = hits[0]  # soonest game
    pr = reference_probs_from_events(events, [g], max_quote_age_s=max_age_s).get(g["game_id"])
    if not pr:
        raise PromoError(f"no fresh Pinnacle price for {g['away']} @ {g['home']}")
    side = "home" if needle in (g["home"] or "").lower() else "away"
    team = g[side]
    p_push = 0.0
    if args.market == "ml":
        label, hr_odds, p = f"{team} ML", g.get(f"ml_{side}"), (pr.get("ml") or {}).get(side)
    elif args.market == "spread":
        line = args.line if args.line is not None else g.get(f"line_{side}")
        if line is None:
            raise PromoError("Hard Rock has no spread for this game; give --line")
        mp = spread_probs(pr, float(line), MAX_INTERP_GAP)
        p, p_push = (mp[0], mp[1]) if mp else (None, 0.0)
        hr_odds = g.get(f"odds_{side}") if line == g.get(f"line_{side}") else None
        label = f"{team} {float(line):+.1f}"
    else:
        if args.side not in ("over", "under"):
            raise PromoError("a total needs --side over or --side under")
        line = args.line if args.line is not None else g.get("total")
        if line is None:
            raise PromoError("Hard Rock has no total for this game; give --line")
        mp = total_probs(pr, args.side, float(line), MAX_INTERP_GAP)
        p, p_push = (mp[0], mp[1]) if mp else (None, 0.0)
        hr_odds = g.get(f"odds_{args.side}") if line == g.get("total") else None
        label = f"{g['away']} @ {g['home']} {args.side.title()} {float(line):.1f}"
    if p is None:
        raise PromoError(f"Pinnacle has no price for {label} (its line is different); use --ref or --prob")
    if args.odds is not None:
        hr_odds = _odds(args.odds)
    if hr_odds is None:
        raise PromoError(f"Hard Rock has no price for {label} in the feed; give --odds")
    return label, hr_odds, p, p_push, f"Pinnacle, conservative de-vig; {source}"


def resolve_bet(args) -> Tuple[str, float, float, float, str]:
    """Return (label, b, p_win, p_push, source) for the bet the arguments describe."""
    if args.leg:
        legs: List[Tuple[int, float]] = []
        for leg in args.leg:
            if ":" not in leg:
                raise PromoError(f"leg '{leg}' must be HR_ODDS:REF (example: +150:+150/-170)")
            odds_text, ref_text = leg.split(":", 1)
            legs.append((_odds(odds_text), _ref_prob(ref_text)[0]))
        b, p = promo.combine_legs(legs)
        return f"{len(legs)}-leg parlay", b, p, 0.0, "product of the legs; assumes independent legs"
    if args.team:
        label, hr_odds, p, p_push, source = _lookup(args)
        return label, payout_multiple(hr_odds), p, p_push, source
    if args.odds is None:
        raise PromoError("give the bet: --team, or --odds with --ref or --prob, or --leg")
    if args.ref is None and args.prob is None:
        raise PromoError("give a reference for the pick: --ref=PICK/OTHER or --prob")
    p, source = _ref_prob(args.ref if args.ref is not None else args.prob)
    return "Your bet", payout_multiple(_odds(args.odds)), p, 0.0, source


def _money(x: float) -> str:
    return f"{'-' if x < 0 else '+'}${abs(x):.2f}"


def _stake(p: float, b: float, p_push: float, cap: Optional[float]) -> Tuple[float, str]:
    """Fractional Kelly stake, capped by MAX_UNIT and by the promo's own limit."""
    kelly_stake = BANKROLL * KELLY_FRAC * promo.kelly(p, b, p_push)
    unit_cap = BANKROLL * MAX_UNIT
    stake = min(kelly_stake, unit_cap, cap if cap is not None else float("inf"))
    note = f"{KELLY_FRAC:g} Kelly is ${kelly_stake:.2f}; cap {MAX_UNIT:.0%} of ${BANKROLL:.0f} is ${unit_cap:.2f}"
    if cap is not None:
        note += f"; promo limit ${cap:.2f}"
    return round(stake, 2), note


def evaluate(args) -> List[str]:
    label, b, p, p_push, source = resolve_bet(args)
    lines = [
        f"Bet:               {label} at {promo.b_to_american(b):+d}",
        f"Fair probability:  {p:.1%}  ({source})",
    ]
    cash_ev = promo.ev_cash(p, b, p_push)
    if args.kind == "boost":
        bb = promo.boosted_b(b, args.boost)
        ev = promo.ev_cash(p, bb, p_push)
        stake, note = _stake(p, bb, p_push, args.max_stake)
        lines += [
            f"Profit boost:      {args.boost:g}% -> {promo.b_to_american(bb):+d}",
            f"EV without boost:  {cash_ev:+.1%}",
            f"EV with boost:     {ev:+.1%} per $1",
            f"Stake:             ${stake:.2f}  ({note})",
            f"Expected profit:   {_money(stake * ev)}",
        ]
    elif args.kind == "price":
        stake, note = _stake(p, b, p_push, args.max_stake)
        ev = cash_ev
        lines += [
            f"EV:                {ev:+.1%} per $1",
            f"Stake:             ${stake:.2f}  ({note})",
            f"Expected profit:   {_money(stake * ev)}",
        ]
    elif args.kind == "bonus":
        ev = promo.ev_bonus_bet(p, b)
        lines += [
            f"Bonus bet value:   {ev:.1%} of face value",
            f"Expected profit:   ${args.amount * ev:.2f} from a ${args.amount:.2f} bonus bet",
            "Longer odds convert more of a bonus bet, with more variance.",
        ]
        return lines
    else:  # nosweat
        ev = promo.ev_no_sweat(p, b, args.conversion, p_push)
        lines += [
            f"EV without promo:  {cash_ev:+.1%}",
            f"EV with refund:    {ev:+.1%} per $1  (bonus bet valued at {args.conversion:.0%})",
            f"Expected profit:   {_money(args.stake * ev)} on a ${args.stake:.2f} stake",
        ]
    lines.append("Verdict:           +EV" if ev > 0 else "Verdict:           -EV, skip")
    return lines


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.promo", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="kind", required=True)
    kinds = {
        "boost": "profit boost (percent added to winnings)",
        "price": "a fixed price: odds boost or any normal bet",
        "bonus": "bonus bet (stake not returned)",
        "nosweat": "cash bet that returns a bonus bet if it loses",
    }
    for kind, text in kinds.items():
        p = sub.add_parser(kind, help=text)
        p.add_argument("--odds", help="Hard Rock American odds for the pick")
        p.add_argument("--ref", help="sharp two-way price: PICK/OTHER (example: +150/-170)")
        p.add_argument("--prob", help="fair win probability (0.41 or 41)")
        p.add_argument("--leg", action="append", help="parlay leg HR_ODDS:REF; repeat for each leg")
        p.add_argument("--team", help="team name (part of it) for a live Pinnacle lookup")
        p.add_argument("--market", choices=("ml", "spread", "total"), default="ml")
        p.add_argument("--side", choices=("over", "under"), help="side of a total")
        p.add_argument("--line", type=float, help="spread or total (default: Hard Rock's line)")
        p.add_argument("--sport", help="sport key or label (default: first of SPORTS)")
        p.add_argument("--max-age", type=float, default=30.0, help="use a saved snapshot up to this many minutes old")
        if kind in ("boost", "price"):
            p.add_argument("--max-stake", type=float, help="the promo's stake limit")
        if kind == "boost":
            p.add_argument("--boost", type=float, required=True, help="profit boost in percent")
        if kind == "bonus":
            p.add_argument("--amount", type=float, required=True, help="bonus bet face value")
        if kind == "nosweat":
            p.add_argument("--stake", type=float, required=True, help="cash stake")
            p.add_argument("--conversion", type=float, default=0.70, help="cash value of $1 of bonus bet (default 0.70)")
    return parser


def main(argv: List[str]) -> int:
    args = build_parser().parse_args(argv)
    try:
        print("\n".join(evaluate(args)))
    except (PromoError, RuntimeError) as exc:  # RuntimeError: The Odds API call failed
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
