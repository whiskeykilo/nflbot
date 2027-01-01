import sqlite3
import sys
from pathlib import Path

import pytest

# Ensure the application package is importable when tests are run directly.
sys.path.append(str(Path(__file__).resolve().parents[1]))

from app.core import store


def test_save_signal_persists_data_with_negative_odds_and_zero_kelly(tmp_path):
    db_file = tmp_path / "signals.sqlite"
    store.DB_PATH = str(db_file)
    sig = {
        "game_id": "G1",
        "market": "ML",
        "pick": "HOME",
        "odds": -120,  # negative odds edge case
        "p_true": 0.55,
        "edge": 0.05,
        "kelly": 0.0,  # zero kelly edge case
        "stake": 10.0,
    }

    inserted = store.save_signal(sig)
    assert inserted is True

    with sqlite3.connect(store.DB_PATH) as conn:
        row = conn.execute(
            "SELECT game_id, market, pick, odds, kelly FROM signals"
        ).fetchone()
    assert row == ("G1", "ML", "HOME", -120, 0.0)


def test_save_signal_requires_all_fields(tmp_path):
    store.DB_PATH = str(tmp_path / "signals.sqlite")
    bad_sig = {"game_id": "G1"}  # Missing required fields
    with pytest.raises(KeyError):
        store.save_signal(bad_sig)


def test_save_signal_deduplicates_on_unique_key(tmp_path):
    store.DB_PATH = str(tmp_path / "signals.sqlite")
    sig = {
        "game_id": "G1",
        "market": "ML",
        "pick": "HOME",
        "odds": -120,
        "p_true": 0.55,
        "edge": 0.05,
        "kelly": 0.02,
        "stake": 10.0,
    }

    # Insert the same signal twice; unique index should keep one row
    assert store.save_signal(sig) is True
    assert store.save_signal(sig) is False

    with sqlite3.connect(store.DB_PATH) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0]
    assert cnt == 1

    # Changing odds should allow a new row (unique key includes odds)
    sig2 = dict(sig, odds=-115)
    assert store.save_signal(sig2) is True
    with sqlite3.connect(store.DB_PATH) as conn:
        cnt = conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0]
    assert cnt == 2


def _sig(**over):
    base = {
        "game_id": "G1", "market": "ML", "pick": "HOME ML", "odds": 110, "p_true": 0.5,
        "edge": 0.05, "kelly": 0.04, "stake": 10.0,
        "start": "2099-09-07T17:00:00Z", "side": "home", "line": None, "ref_odds": -105,
    }
    base.update(over)
    return base


def test_existing_ledger_is_migrated(tmp_path):
    """A v0.1 ledger gains the new columns and keeps its rows."""
    store.DB_PATH = str(tmp_path / "old.sqlite")
    with sqlite3.connect(store.DB_PATH) as conn:
        conn.executescript(store.DDL)
        conn.execute(
            "INSERT INTO signals(ts,game_id,market,pick,odds,p_true,edge,kelly,stake,status)"
            " VALUES (1,'OLD','ML','X ML',120,0.5,0.1,0.05,5.0,'NEW')"
        )
    assert store.save_signal(_sig()) is True
    with sqlite3.connect(store.DB_PATH) as conn:
        rows = conn.execute("SELECT game_id, side, start_utc FROM signals ORDER BY id").fetchall()
    assert rows == [("OLD", None, None), ("G1", "home", "2099-09-07T17:00:00Z")]
    # Old rows have no side or kickoff: they are never snapshotted or graded.
    assert [s["game_id"] for s in store.open_signals("2000-01-01T00:00:00Z")] == ["G1"]


def test_close_result_and_summary(tmp_path):
    store.DB_PATH = str(tmp_path / "kpi.sqlite")
    store.save_signal(_sig())
    store.save_signal(_sig(odds=115))  # re-alert at a new price: not a second bet
    store.save_signal(_sig(game_id="G2", market="SPREAD", pick="AWAY +3.5", odds=-105, side="away", line=3.5))

    assert store.open_signals("2099-09-07T17:00:01Z") == []
    first, again, spread = sorted(store.open_signals("2099-01-01T00:00:00Z"), key=lambda s: s["id"])

    store.set_close(first["id"], 0.52, None, -115, 0.092)
    store.set_close(spread["id"], None, 3.0, -108, None)  # line moved: no fair price at +3.5
    store.set_result(first["id"], "W", 11.0)
    store.set_result(spread["id"], "L", -10.0)

    assert store.ungraded_signals("2099-01-01T00:00:00Z", "2100-01-01T00:00:00Z")[0]["id"] == again["id"]

    by_market = {r["market"]: r for r in store.summary()}
    assert by_market["ML"]["signals"] == 1 and by_market["ML"]["with_close"] == 1
    assert by_market["ML"]["avg_clv"] == pytest.approx(0.092)
    assert by_market["SPREAD"]["with_close"] == 0 and by_market["SPREAD"]["avg_clv"] is None
    total = by_market["ALL"]
    assert (total["signals"], total["graded"], total["wins"], total["losses"]) == (2, 2, 1, 1)
    assert total["pnl"] == pytest.approx(1.0) and total["staked"] == pytest.approx(20.0)
    assert total["beat_close"] == pytest.approx(1.0)


def test_sports_and_event_markets(tmp_path):
    store.DB_PATH = str(tmp_path / "sports.sqlite")
    store.save_signal(_sig())                                            # no sport: NFL
    store.save_signal(_sig(game_id="N1", pick="BOS ML", sport="basketball_nba"))
    store.save_signal(_sig(game_id="N1", market="player_points", pick="J. Tatum Over 27.5 (points)",
                           side="over", line=27.5, sport="basketball_nba"))

    assert [s["game_id"] for s in store.open_signals("2099-01-01T00:00:00Z")] == ["G1"]
    nba = store.open_signals("2099-01-01T00:00:00Z", "basketball_nba")
    assert [s["market"] for s in nba] == ["ML"]  # props get no closing snapshot

    pending = store.ungraded_signals("2099-01-01T00:00:00Z", "2100-01-01T00:00:00Z")
    assert sorted((s["sport"], s["market"]) for s in pending) == [
        ("americanfootball_nfl", "ML"), ("basketball_nba", "ML"),  # a score cannot grade a prop
    ]
    rows = {(r["sport"], r["market"]) for r in store.summary()}
    assert ("basketball_nba", "player_points") in rows and ("", "ALL") in rows
