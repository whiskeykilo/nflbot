"""SQLite ledger: signals, closing-line snapshots and graded results."""

import os
import sqlite3
import time
from typing import Dict, List, Optional

DB_PATH = os.getenv("DB_PATH", "/data/bets.sqlite")
DDL = """
CREATE TABLE IF NOT EXISTS signals(
  id INTEGER PRIMARY KEY,
  ts INTEGER, game_id TEXT, market TEXT, pick TEXT,
  odds INTEGER, p_true REAL, edge REAL, kelly REAL, stake REAL, status TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS signals_unique
  ON signals(game_id, market, pick, odds);
"""
# Columns added after v0.1; applied to existing ledgers on open.
EXTRA_COLUMNS = {
    "sport": "TEXT",              # The Odds API sport key; NULL means NFL (older rows)
    "start_utc": "TEXT",          # kickoff, ISO8601 UTC
    "side": "TEXT",               # 'home', 'away', 'over' or 'under'
    "line": "REAL",               # spread or total for the pick; NULL for moneylines
    "ref_odds": "INTEGER",        # Pinnacle price for the pick at alert time
    "close_ts": "INTEGER",        # time of the last pre-kickoff snapshot
    "close_p": "REAL",            # fair win probability at that snapshot
    "close_line": "REAL",         # Pinnacle spread for the pick's side at that snapshot
    "close_ref_odds": "INTEGER",  # Pinnacle price for the pick at that snapshot
    "clv": "REAL",                # EV of the alert price against the closing fair probability
    "result": "TEXT",             # 'W', 'L' or 'P'
    "pnl": "REAL",                # paper profit at the recommended stake
    "graded_ts": "INTEGER",
}
NFL = "americanfootball_nfl"
# Markets that a final score can grade and the main poll can snapshot.
# Player props and other event markets are stored but stay ungraded.
GAME_MARKETS = ("ML", "SPREAD", "TOTAL")
_GAME_MARKET_SQL = "market IN ('ML','SPREAD','TOTAL')"
_SPORT_SQL = f"COALESCE(sport, '{NFL}')"
# Report on the first alert per pick: a re-alert at a new price is not a second bet.
_FIRST_ALERTS = "id IN (SELECT MIN(id) FROM signals GROUP BY game_id, market, pick)"


def db():
    c = sqlite3.connect(DB_PATH)
    c.executescript(DDL)
    have = {row[1] for row in c.execute("PRAGMA table_info(signals)")}
    for name, kind in EXTRA_COLUMNS.items():
        if name not in have:
            c.execute(f"ALTER TABLE signals ADD COLUMN {name} {kind}")
    c.row_factory = sqlite3.Row
    return c


def save_signal(sig: dict) -> bool:
    with db() as c:
        cur = c.execute(
            """INSERT OR IGNORE INTO signals(ts,game_id,market,pick,odds,p_true,edge,kelly,stake,status,
                                             start_utc,side,line,ref_odds,sport)
                     VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                int(time.time()),
                sig["game_id"],
                sig["market"],
                sig["pick"],
                sig["odds"],
                sig["p_true"],
                sig["edge"],
                sig["kelly"],
                sig["stake"],
                "NEW",
                sig.get("start"),
                sig.get("side"),
                sig.get("line"),
                sig.get("ref_odds"),
                sig.get("sport"),
            ),
        )
        return bool(cur.rowcount)


def open_signals(now_iso: str, sport: str = NFL) -> List[Dict]:
    """A sport's game-market signals for games that have not started."""
    with db() as c:
        rows = c.execute(
            f"SELECT * FROM signals WHERE side IS NOT NULL AND {_GAME_MARKET_SQL}"
            f" AND {_SPORT_SQL} = ? AND start_utc > ?",
            (sport, now_iso),
        ).fetchall()
    return [dict(r) for r in rows]


def set_close(
    signal_id: int,
    p: Optional[float],
    line: Optional[float],
    ref_odds: Optional[int],
    clv: Optional[float],
) -> None:
    """Record the latest pre-kickoff Pinnacle snapshot. The last one is the close."""
    with db() as c:
        c.execute(
            "UPDATE signals SET close_ts=?, close_p=?, close_line=?, close_ref_odds=?, clv=? WHERE id=?",
            (int(time.time()), p, line, ref_odds, clv, signal_id),
        )


def ungraded_signals(after_iso: str, before_iso: str) -> List[Dict]:
    """Ungraded game-market signals with kickoff between the two ISO timestamps.

    Each row's ``sport`` is filled in (older rows without one are NFL).
    """
    with db() as c:
        rows = c.execute(
            f"SELECT *, {_SPORT_SQL} AS sport_key FROM signals"
            f" WHERE side IS NOT NULL AND result IS NULL AND {_GAME_MARKET_SQL}"
            " AND start_utc > ? AND start_utc < ?",
            (after_iso, before_iso),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["sport"] = d.pop("sport_key")
        out.append(d)
    return out


def set_result(signal_id: int, result: str, pnl: float) -> None:
    status = {"W": "WON", "L": "LOST", "P": "PUSH"}.get(result, "NEW")
    with db() as c:
        c.execute(
            "UPDATE signals SET result=?, pnl=?, graded_ts=?, status=? WHERE id=?",
            (result, pnl, int(time.time()), status, signal_id),
        )


def summary() -> List[Dict]:
    """KPI rows per sport and market plus an ALL row, over the first alert per pick."""
    cols = """
        COUNT(*) AS signals,
        COUNT(clv) AS with_close,
        AVG(clv) AS avg_clv,
        AVG(CASE WHEN clv IS NULL THEN NULL WHEN clv > 0 THEN 1.0 ELSE 0.0 END) AS beat_close,
        AVG(edge) AS avg_edge,
        COUNT(result) AS graded,
        COALESCE(SUM(result = 'W'), 0) AS wins,
        COALESCE(SUM(result = 'L'), 0) AS losses,
        COALESCE(SUM(result = 'P'), 0) AS pushes,
        COALESCE(SUM(pnl), 0.0) AS pnl,
        COALESCE(SUM(CASE WHEN result IS NOT NULL THEN stake END), 0.0) AS staked
    """
    with db() as c:
        rows = c.execute(
            f"SELECT {_SPORT_SQL} AS sport, market, {cols} FROM signals WHERE {_FIRST_ALERTS}"
            " GROUP BY 1, market ORDER BY 1, market"
        ).fetchall()
        total = c.execute(
            f"SELECT '' AS sport, 'ALL' AS market, {cols} FROM signals WHERE {_FIRST_ALERTS}"
        ).fetchone()
    return [dict(r) for r in rows] + [dict(total)]
