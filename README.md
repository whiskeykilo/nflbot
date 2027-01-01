# NFLBot 🏈

Scan Hard Rock spreads, totals and moneylines against a sharp reference (Pinnacle), compute conservative no‑vig probabilities, size via Kelly, and post concise +EV picks to Discord. Then measure each pick against the closing line. The NFL is the default; other sports, alternate lines, player props and a promo pricer are options.

---

## Features

- Markets: Hard Rock spreads (point handicaps), totals and moneylines with American prices.
- Reference: Pinnacle prices for the same markets, fetched in the same API call as Hard Rock (1 credit per market: 3 per poll).
- Sports: any sport with two-way markets on The Odds API (`SPORTS`); see [More sports](#more-sports).
- Event markets (optional): alternate lines and player props; see [Event markets](#event-markets-alternate-lines-and-player-props).
- Promos: price a profit boost, odds boost, bonus bet or no-sweat bet; see [Promo pricer](#promo-pricer).
- De‑vig: multiplicative, power and Shin methods. The bot uses the lowest fair probability for each side, so an edge must hold under every method. This removes the false underdog edges that a proportional de‑vig creates.
- Stale quotes: a quote whose `last_update` is older than `MAX_QUOTE_AGE_MIN` is ignored.
- Mapping: Price Hard Rock’s spread or total from Pinnacle’s line when the lines match (or can be interpolated); account for pushes on whole numbers. If the two books have different lines, the main poll has no price for that market (the log says `no Pinnacle price at …`).
- EV: Expected value per $1 stake; the EV threshold rises with mapping risk and with long moneyline odds.
- Sizing: Kelly fraction with push probability; cap by `MAX_UNIT`.
- Persistence: Signals saved to SQLite (`/data/bets.sqlite`).
- Tracking: closing line value (CLV) and paper win/loss for every signal; see [Tracking](#tracking-clv-and-results).
- Scheduling: Optimized in‑app schedule to fit monthly poll budget; no host cron needed.
- Notifications: Discord webhook with readable, compact format.

## Scheduling

By default the bot installs an optimized weekly NFL schedule (about 31 polls a week) focused on the highest‑signal windows. Each poll is one API call for both books and costs 1 credit per market: 3 credits with the default `MARKETS`, about 400 credits a month before banking. Set `MARKETS=h2h,spreads` to go back to 2 credits per poll.

The Docker image sets `MARKETS=h2h,spreads`, `EVENT_MARKETS=alternate_spreads` and `EVENT_SCAN_MAX=1`: 2 credits per poll plus at most 1 for an alternate-spread scan. The worst case is the same 3 credits per poll.

At startup the bot logs its estimate (`Estimated Odds API use: up to ~N credits/month`) and warns if it is over `MONTHLY_CREDITS`. It also logs the real cost of every call (`cost=… credits, remaining=…`) from the API response headers.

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
- `MARKETS`: Featured markets per poll, 1 credit each (default `h2h,spreads,totals`; the Docker image sets `h2h,spreads`).
- `SPORTS`: The Odds API sport keys to scan (default `americanfootball_nfl`).
- `DAILY_POLL_TIMES`: Poll times for every sport except the NFL, in `HH:MM` (default `12:00,18:15`).
- `MONTHLY_CREDITS`: Credits in your Odds API plan, for the startup estimate (default `500`).
- `EVENT_MARKETS`: Event markets to scan, 1 credit per market per game (default empty: off; the Docker image sets `alternate_spreads`).
- `EVENT_SCAN_MAX` / `EVENT_SCAN_HOURS` / `EVENT_SCAN_GAP_MIN`: Games per poll (default `2`; the Docker image sets `1`), only games this many hours from kickoff (`6`), minutes between scans of one game (`180`).
- `EVENT_BOOKS`: Books for the consensus price (default: 8 US books; Hard Rock and Pinnacle are always added; keep the total at 10 or less).
- `EVENT_MIN_BOOKS`: Books needed for a consensus price (default `3`).
- `MIN_EDGE_EVENT`: EV threshold against a consensus price (default `0.05`).
- `USE_OPT_SCHEDULE`: Enable optimized weekly schedule (default `1`).
- `WEEKDAY_RUN_TIME` / `SUNDAY_RUN_TIME`: Legacy schedule times in `HH:MM`.
- `THEODDSAPI`: API key for Pinnacle reference prices.
- `RUN_ONCE`: If truthy, runs once and exits.

Notes:

- Dynamic EV thresholding raises the bar to ~3.5–4.0% in riskier mappings (whole numbers or interpolations near 3/7).
- Signals are de‑duplicated in SQLite via a unique key.

---

## More sports

Set `SPORTS` to a list of [The Odds API sport keys](https://the-odds-api.com/sports-odds-data/sports-apis.html):

```bash
-e SPORTS=americanfootball_nfl,basketball_nba,icehockey_nhl
```

- The NFL keeps its weekly schedule. Every other sport is polled each day at `DAILY_POLL_TIMES`.
- Each poll of a sport costs 3 credits. A sport at 2 polls a day costs about 180 credits a month; at 1 poll a day, about 90.
- CLV needs 2 polls before a game starts: the alert, then a later snapshot. With 1 poll a day, most signals get no CLV.
- Only two-way markets are priced. A sport with a draw in its moneyline (soccer) gets no moneyline price.
- Alerts, the ledger, grading and the report carry the sport. Team abbreviations are NFL only.

---

## Event markets: alternate lines and player props

Off by default in the code. The Docker image turns on alternate spreads (see its `ENV` defaults); set `-e EVENT_MARKETS=` to turn the scan off, and `-e MARKETS=h2h,spreads,totals` to put totals back in the main poll.

The main poll can only price a Hard Rock line if Pinnacle’s main line is the same. Event markets fill that gap, at a cost:

```bash
-e EVENT_MARKETS=alternate_spreads,alternate_totals          # Pinnacle alternate lines
-e EVENT_MARKETS=alternate_spreads,player_pass_yds           # add a player prop
```

- After each poll, the bot scans up to `EVENT_SCAN_MAX` games that start in the next `EVENT_SCAN_HOURS` hours. Games with a line the main poll could not price go first. A game is scanned again only after `EVENT_SCAN_GAP_MIN` minutes.
- Cost: 1 credit per market per scanned game. Defaults with 2 markets: up to 4 more credits per poll. Check the startup estimate.
- Only exact line matches are priced. Hard Rock’s main line can match an alternate line at another book.
- Reference: Pinnacle if it quotes the line (`Ref: Pinnacle` in the alert). If not, the median of at least `EVENT_MIN_BOOKS` other books (`Ref: consensus of N books`). A consensus of soft books is a weaker reference, so it needs `MIN_EDGE_EVENT` (5%).
- Alternate spreads and totals are stored as `SPREAD` / `TOTAL` and are graded. Player props are stored but get no CLV and no grade.
- Checked against the live API (January 2027): an event call with 10 books costs 1 credit per market; Hard Rock and Pinnacle both return alternate spreads and `player_points`. Coverage can change; the log line `Event scan …: N Hard Rock quote(s) priced` shows what the bot found.

---

## Promo pricer

Promotions are often the best value at one book. The pricer tells you if a promo is +EV against the fair price and how much to stake. It only prints a result; it places no bet.

```bash
# 30% profit boost on the Cowboys moneyline, promo limit $25 (live Pinnacle lookup)
docker exec nflbot python -m app.promo boost --boost 30 --team cowboys --max-stake 25

# Spread or total, another sport
docker exec nflbot python -m app.promo boost --boost 25 --team celtics --market spread --sport nba
docker exec nflbot python -m app.promo price --team cowboys --market total --side under

# Odds boost with prices you typed: Hard Rock +180; sharp price +150 for the pick, -170 for the other side
docker exec nflbot python -m app.promo price --odds +180 --ref=+150/-170

# Bonus bet and no-sweat bet
docker exec nflbot python -m app.promo bonus --amount 25 --odds +300 --ref=+290/-350
docker exec nflbot python -m app.promo nosweat --stake 50 --odds=-110 --prob 0.5

# Parlay boost: each leg is HR_ODDS:REF (REF is PICK/OTHER prices or a probability)
docker exec nflbot python -m app.promo boost --boost 50 --leg=+150:+150/-170 --leg=-110:-108/-102
```

- `--team` uses the bot’s last odds snapshot if it is less than `--max-age` minutes old (default 30). If not, it makes one API call (3 credits).
- `--odds` and `--line` default to Hard Rock’s current quote.
- Write a value that starts with `-` with `=` (`--odds=-110`).
- The stake is fractional Kelly, capped by `MAX_UNIT` and by `--max-stake`.
- A parlay price assumes independent legs. Do not use it for legs from the same game.
- A no-sweat bet values the refund at `--conversion` (default 0.70 of face value).

---

## Tracking: CLV and results

Win/loss needs hundreds of bets to show an edge. Closing line value (CLV) shows it much sooner: a pick has positive CLV if the alerted Hard Rock price is still +EV against Pinnacle’s last price before kickoff.

- On every poll, the bot stores the current Pinnacle fair price for each open signal. The last snapshot before kickoff is the close.
- CLV = EV of the alerted price against the closing fair probability. It uses the same conservative de‑vig as the alert.
- A signal from the last poll before kickoff gets no CLV, because a close must come from a later poll.
- A spread gets a CLV only if Pinnacle’s closing line can price the alerted line. If not, only the closing line is stored (`close_line`).
- After games finish, the bot grades each spread, total and moneyline signal (W/L/P) at the recommended stake and posts a recap to Discord. These are paper results: the bot does not know which bets you placed. A tied moneyline counts as a push.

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

An alert from an event market adds a fourth line with its reference: `* Ref: Pinnacle` or `* Ref: consensus of 5 books`.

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
