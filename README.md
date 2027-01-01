# NFLBot 🏈

Scan Hard Rock NFL spreads and moneylines against a sharp reference (Pinnacle), compute conservative no‑vig probabilities, size via Kelly, and post concise +EV picks to Discord. Then measure each pick against the closing line.

---

## Features

- Markets: Hard Rock spreads (point handicaps) and moneylines with American prices.
- Reference: Pinnacle spreads and moneylines, fetched in the same API call as Hard Rock (2 credits per poll).
- De‑vig: multiplicative, power and Shin methods. The bot uses the lowest fair probability for each side, so an edge must hold under every method. This removes the false underdog edges that a proportional de‑vig creates.
- Stale quotes: a quote whose `last_update` is older than `MAX_QUOTE_AGE_MIN` is ignored.
- Mapping: Price Hard Rock’s spread from Pinnacle’s line when the lines match (or can be interpolated); account for pushes on whole numbers.
- EV: Expected value per $1 stake; the EV threshold rises with mapping risk and with long moneyline odds.
- Sizing: Kelly fraction with push probability; cap by `MAX_UNIT`.
- Persistence: Signals saved to SQLite (`/data/bets.sqlite`).
- Tracking: closing line value (CLV) and paper win/loss for every signal; see [Tracking](#tracking-clv-and-results).
- Scheduling: Optimized in‑app schedule to fit monthly poll budget; no host cron needed.
- Notifications: Discord webhook with readable, compact format.

## Scheduling

By default the bot installs an optimized weekly schedule (~124 polls/month) focused on the highest‑signal windows. Each poll is one API call for both books and costs 2 credits (~250 credits/month). The bot logs the real cost of every call (`cost=… credits, remaining=…`) from the API response headers.

- Sunday 1pm slate: Inactives 11:30–11:45 (4 polls), final 12:30–12:59 (6)
- Sunday 4:25pm slate: Inactives 14:55–15:10 (3), final 16:05–16:25 (2)
- SNF/MNF/TNF: 3 polls each T−75 to T−10
- Sunday night openers: 3 polls 20:00–23:00
- Friday status: 2 polls 15:30–18:30
- Saturday limits rise: 2 polls 18:00–23:30

Behavior:

- Five‑Sunday months: buckets scale ~20% down automatically.
- Banking: if neither the Hard Rock board nor the Pinnacle board has moved since the last sample, skip the next scheduled poll to preserve budget.
- Results: a daily check at `GRADE_RUN_TIME` grades finished games. It calls the scores API (2 credits) only when a signal waits for a result.

Controls:

- `USE_OPT_SCHEDULE=0` switches to a simple legacy schedule with `WEEKDAY_RUN_TIME` and `SUNDAY_RUN_TIME`.

---

## Quick Start

### 1. Use the prebuilt GHCR image (recommended)

Pull the image published by GitHub Actions to GitHub Container Registry (GHCR).

```bash
docker pull ghcr.io/<owner>/<repo>:latest
# Example if your repo is github.com/acme/nflbot
# docker pull ghcr.io/acme/nflbot:latest
```

Then run it as shown below in Step 4, replacing the image name with
`ghcr.io/<owner>/<repo>:<tag>` (e.g., `latest` or a version tag).

Notes:

- Repositories are published to GHCR by the workflow on pushes to `main` and tags `v*.*.*`.
- If the package is private, authenticate first: `echo $GITHUB_TOKEN | docker login ghcr.io -u <your-username> --password-stdin`.

### Or, build the image locally

```bash
docker build -t nflbot:0.1.0 .
```

### 2. Configure the Discord webhook

Set `DISCORD_WEBHOOK_URL` to a Discord webhook before running the bot:

```bash
export DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..."
```

### 3. Configure The Odds API (required for alerts)

Set `THEODDSAPI` with your API key. The bot fetches Hard Rock and Pinnacle prices in one call and removes vig from the Pinnacle prices to compute fair probabilities. If this fetch fails or quota is exhausted, the run exits early (optionally sends a “Quota” notice to Discord) and will resume on the next scheduled poll.

```bash
export THEODDSAPI="<your_api_key>"
```

### 4. Run the container

Mount a host directory for the SQLite ledger at `/data` and pass the webhook
URL (and any tuning variables) as environment variables.

```bash
docker run --name nflbot \
  -e DISCORD_WEBHOOK_URL="$DISCORD_WEBHOOK_URL" \
  -e BANKROLL=500 -e MIN_EDGE=0.03 -e MIN_EDGE_ML=0.03 -e KELLY_FRACTION=0.5 -e MAX_UNIT=0.02 \
  -e USE_OPT_SCHEDULE=1 -e WEEKDAY_RUN_TIME=09:00 -e SUNDAY_RUN_TIME=12:00 \
  -e THEODDSAPI="${THEODDSAPI:-}" \
  -v $(pwd)/data:/data \
  --restart unless-stopped \
  nflbot:0.1.0
```

The bot self-schedules using the `schedule` library and does not require a host
cron or compose setup. Logs print to stdout.

---

## Configuration

- `DISCORD_WEBHOOK_URL`: Discord webhook (required to send alerts).
- `BANKROLL`: Total bankroll in dollars (default `500`).
- `MIN_EDGE`: Base EV threshold (decimal). Default `0.03` (3%). Values below 3% are clamped.
- `MIN_EDGE_ML`: Moneyline EV threshold. Default `0.03` (3%). Values below 3% are clamped.
- `KELLY_FRACTION`: Fractional Kelly to apply (default `0.5`).
- `MAX_UNIT`: Max stake as fraction of bankroll (default `0.02`).
- `MAX_INTERP_GAP`: Max points away for interpolation (default `1.0`).
- `MAX_QUOTE_AGE_MIN`: Ignore quotes older than this many minutes (default `20`; `0` disables the check).
- `ML_PROB_MARGIN`: Moneyline EV must exceed this probability margin times the decimal odds (default `0.01`: +300 needs 4%, +500 needs 6%).
- `GRADE_RUN_TIME`: Time of the daily results check in `HH:MM` (default `10:00`).
- `DB_PATH`: SQLite ledger path (default `/data/bets.sqlite`).
- `USE_OPT_SCHEDULE`: Enable optimized weekly schedule (default `1`).
- `WEEKDAY_RUN_TIME` / `SUNDAY_RUN_TIME`: Legacy schedule times in `HH:MM`.
- `THEODDSAPI`: API key for Pinnacle reference prices.
- `RUN_ONCE`: If truthy, runs once and exits.

Notes:

- Dynamic EV thresholding raises the bar to ~3.5–4.0% in riskier mappings (whole numbers or interpolations near 3/7).
- Signals are de‑duplicated in SQLite via a unique key.

---

## Tracking: CLV and results

Win/loss needs hundreds of bets to show an edge. Closing line value (CLV) shows it much sooner: a pick has positive CLV if the alerted Hard Rock price is still +EV against Pinnacle’s last price before kickoff.

- On every poll, the bot stores the current Pinnacle fair price for each open signal. The last snapshot before kickoff is the close.
- CLV = EV of the alerted price against the closing fair probability. It uses the same conservative de‑vig as the alert.
- A signal from the last poll before kickoff gets no CLV, because a close must come from a later poll.
- A spread gets a CLV only if Pinnacle’s closing line can price the alerted line. If not, only the closing line is stored (`close_line`).
- After games finish, the bot grades each signal (W/L/P) at the recommended stake and posts a recap to Discord. These are paper results: the bot does not know which bets you placed. A tied moneyline counts as a push.

Print the report:

```bash
docker exec nflbot python -m app.report          # KPIs per market
docker exec nflbot python -m app.report --grade  # fetch final scores first
```

How to read it: if the average CLV is positive over 50+ signals, the bot finds real value. If it is at or below zero, the alerts are noise, whatever the win/loss record says.

SQLite ledger is written to `/data/bets.sqlite`. Mount `/data` to persist.

---

## Discord Output

Each alert is a compact three‑line block:

```
SF @ JAX — Sun 13:00 👊 +0.7% EV
* Pick: JAX +7.5 at -115 (Hard Rock)
* Stake: $5.00
```

### De-duplication

Identical signals are de-duplicated in the ledger using a unique key on
`(game_id, market, pick, odds)`. Repeated runs that encounter the same price
for the same side will not create duplicate rows.

---

## Development & Testing

- Install: `pip install -r app/requirements.txt`
- Run once: `RUN_ONCE=1 LOG_LEVEL=INFO python -m app.main`
- Tests: `pytest -q`

Notes:

- Quota handling: if The Odds API returns 402/429 or equivalent, the run exits early and posts a concise “Quota” message to Discord (if configured).
- Logging includes a brief per‑game note when EV is unavailable due to insufficient Pinnacle alt lines within `MAX_INTERP_GAP`.
