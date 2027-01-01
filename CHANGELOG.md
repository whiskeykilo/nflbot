# Changelog

All notable changes to this project are documented in this file.

## Unreleased

- Security: the Odds API key is removed from error messages, retry warnings and tracebacks in the logs.
- Docker image defaults: alternate spreads on (`EVENT_MARKETS=alternate_spreads`, `EVENT_SCAN_MAX=1`), totals off in the main poll (`MARKETS=h2h,spreads`). Worst case stays at 3 credits per poll.
- Totals: price Hard Rock Over/Under against Pinnacle (`MARKETS`, 3 credits per poll by default).
- Whole-number lines: price a spread or total when Pinnacle quotes the same whole line.
- More sports: `SPORTS` scans any sport with two-way markets; non-NFL sports poll daily at `DAILY_POLL_TIMES`.
- Event markets (opt-in, `EVENT_MARKETS`): alternate lines and player props, priced by Pinnacle or by a consensus of books.
- Promo pricer: `python -m app.promo` for profit boosts, odds boosts, bonus bets, no-sweat bets and parlay boosts.
- Startup log estimates monthly credit use and warns if it is over `MONTHLY_CREDITS`.
- The ledger stores the sport; the report groups by sport and market. One log line per game.
- De‑vig: use the lowest fair probability across the multiplicative, power and Shin methods. This removes false underdog moneyline edges.
- Moneyline EV threshold rises with long odds (`ML_PROB_MARGIN`).
- Ignore stale Hard Rock and Pinnacle quotes (`MAX_QUOTE_AGE_MIN`).
- Fetch Hard Rock and Pinnacle in one API call: 2 credits per poll, down from 4. Each call logs its credit cost.
- Change detection now includes Pinnacle prices, so a poll is not skipped when only Pinnacle moved.
- Hard Rock parser no longer falls back to another bookmaker when Hard Rock is absent.
- Track closing line value (CLV) for every signal; grade results from the scores API; post a Discord recap; add `python -m app.report`.
- SQLite ledger gains CLV and result columns (existing ledgers migrate on open); `DB_PATH` is configurable.

## v0.1.1 — 2026-06-18

- Pre-season maintenance: bump `requests` to 2.34.2 (security fixes), refresh GitHub Actions, add Dependabot config, and run `pip-audit` in CI.

## v0.1.0 — 2025-08-30

- First public release for NFL spreads.
- Hard Rock spreads integration with American odds.
- Pinnacle alt-line reference with de‑vig fair probabilities.
- EV computation (with pushes) and Kelly sizing, unit cap.
- Discord webhook notifications with compact, readable format.
- SQLite signal ledger with de‑duplication.
- Optimized in‑app polling schedule; legacy schedule fallback.
- RUN_ONCE mode and quota handling for The Odds API.

