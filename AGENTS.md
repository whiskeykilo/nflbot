# AGENTS.md — EDGErusher/NFLBot

Short, project-specific notes for working in this repo.

## Core objective (why)
- Find +EV spots at Hard Rock (NFL by default; other sports via `SPORTS`) by comparing to Pinnacle via The Odds API, then notify Discord and log to SQLite (no auto-betting). This keeps the project aligned with its human‑in‑the‑loop, lightweight signal focus.

## Guardrails that matter (why)
- **No auto-execution:** Only recommend, notify, and log. This is a compliance/ethics boundary.
- **API budget is scarce:** Prefer change-detection and optimized schedules to limit The Odds API calls. Anything that adds calls (more sports, event markets) is opt-in and must show in `estimate_monthly_credits()`.
- **Conservative near key numbers:** Increase EV thresholds around whole numbers and 3/7 because mapping risk is higher.
- **Kelly risk cap:** Use fractional Kelly and cap stake by `MAX_UNIT` of bankroll to control drawdowns.
- **Persist signals:** Insert into SQLite with a uniqueness key to avoid duplicate alerts.
- **Conservative de‑vig:** Use the lowest fair probability across methods; a proportional de‑vig alone creates false underdog edges.
- **Measure by CLV:** Every signal gets a closing-line snapshot; judge changes by CLV, not by win/loss.
- **Fail fast on reference errors/quota:** Abort run and optionally notify to avoid acting on stale or partial data.

## Code map (where to look)
- Orchestration + scheduling + decisions: `app/main.py`
- The Odds API client (the only HTTP calls; one odds call for both books; scores): `app/adapters/odds_api.py`
- Hard Rock odds parser: `app/adapters/hardrock_odds.py`
- Pinnacle reference + de‑vig ladder: `app/adapters/reference_probs.py`
- De‑vig methods (conservative = lowest per side): `app/core/devig.py`
- Spread/total mapping/interpolation: `app/core/spreads.py`, `app/core/pricing.py`
- Event markets (alternate lines, props; Pinnacle or consensus reference): `app/core/scan.py`
- Promo pricer: `app/core/promo.py` (math), `app/promo.py` (CLI)
- EV + Kelly math: `app/core/ev.py`
- SQLite store + uniqueness + CLV/result columns: `app/core/store.py`
- Result grading: `app/core/grade.py`
- CLV / results report: `app/report.py`
- Discord notifications: `app/core/notify.py`

## Commands you’ll actually use (how)
- Local run: `RUN_ONCE=1 LOG_LEVEL=INFO python -m app.main`
- Install deps: `pip install -r app/requirements.txt`
- Tests: `pytest`
- CLV / results report: `DB_PATH=./data/bets.sqlite python -m app.report`
- Promo pricer: `python -m app.promo boost --boost 30 --odds +150 --ref=+150/-170`

## Required secrets (why)
- `DISCORD_WEBHOOK_URL`, `THEODDSAPI` must be provided via env vars. Don’t commit or log them.

## Quick debugging cues (why)
- Ladder mapping gaps: check `MAX_INTERP_GAP` usage and logs around reference ladder building.
- No +EV: expected; use `TEST_FORCE_OPPS=1` for Discord formatting checks.
- No matches at all: look for "Dropping stale" log lines and tune `MAX_QUOTE_AGE_MIN`.
- API cost: each call logs `cost=… credits`; a poll must cost 1 per market in `MARKETS` (3 by default).
- `no Pinnacle price at spread …`: the two books have different lines; only `EVENT_MARKETS` alternate lines can price it.
