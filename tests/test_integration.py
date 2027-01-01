from pathlib import Path
import sqlite3

import sys

import pytest

# Ensure repo root on path for package imports
sys.path.append(str(Path(__file__).resolve().parents[1]))

from app.core import store
from app import main as app_main


def test_integration_run_once_pushes_and_persists(monkeypatch, tmp_path):
    # Point ledger at a temp DB
    store.DB_PATH = str(tmp_path / "signals.sqlite")

    # Mock Hard Rock odds: one future game
    games = [
        {
            "game_id": "G1",
            "home": "HOM",
            "away": "AWY",
            "start_utc": "2099-09-07T17:00:00Z",
            "market": "SPREAD",
            "odds_home": -105,
            "odds_away": -115,
            "line_home": -2.5,
            "line_away": 2.5,
        }
    ]

    monkeypatch.setattr(app_main, "fetch_odds_events", lambda: [])
    monkeypatch.setattr(app_main, "parse_hr_games", lambda events, **kw: games)

    # Mock Pinnacle favorite ladder with fair p_fav_cover at -2.5
    ref = {
        "G1": {
            "fav_ladder": { -2.5: 0.53 },
            "ladder": {"home": {-2.5: 0.53}, "away": {2.5: 0.47}},
            "prices": {"home": {-2.5: -110}, "away": {2.5: -110}},
        }
    }
    monkeypatch.setattr(app_main, "reference_probs_from_events", lambda events, gs, **kw: ref)

    pushed = {}

    def fake_push(title, lines):
        pushed["title"] = title
        pushed["lines"] = lines

    monkeypatch.setattr(app_main, "push", fake_push)

    # Configure bankroll/thresholds to ensure inclusion
    monkeypatch.setattr(app_main, "BANKROLL", 100.0)
    monkeypatch.setattr(app_main, "MIN_EDGE", 0.03)
    monkeypatch.setattr(app_main, "KELLY_FRAC", 0.5)
    monkeypatch.setattr(app_main, "MAX_UNIT", 0.02)
    monkeypatch.setattr(app_main, "MAX_INTERP_GAP", 2.0)

    app_main.run_once()

    # Assert Discord push was called with one alert block
    assert pushed.get("title").startswith("NFL +EV Signals")
    assert isinstance(pushed.get("lines"), list) and len(pushed["lines"]) == 1
    block = pushed["lines"][0]
    # Basic content checks for new format
    assert "AWY @ HOM" in block
    assert "* Pick:" in block and "HOM -2.5" in block
    assert "* Stake:" in block

    # Assert row persisted once
    with sqlite3.connect(store.DB_PATH) as conn:
        rows = conn.execute("SELECT game_id, pick, odds, stake FROM signals").fetchall()
    assert rows and rows[0][0] == "G1" and "HOM -2.5" in rows[0][1]


def test_integration_run_once_moneyline(monkeypatch, tmp_path):
    store.DB_PATH = str(tmp_path / "signals_ml.sqlite")
    games = [
        {
            "game_id": "G2",
            "home": "HOM",
            "away": "AWY",
            "start_utc": "2099-09-07T17:00:00Z",
            "market": "BOTH",
            "odds_home": -120,
            "odds_away": 110,
            "line_home": -3.0,
            "line_away": 3.0,
            "ml_home": -105,
            "ml_away": 105,
        }
    ]
    monkeypatch.setattr(app_main, "fetch_odds_events", lambda: [])
    monkeypatch.setattr(app_main, "parse_hr_games", lambda events, **kw: games)
    ref = {
        "G2": {
            "fav_ladder": { -3.0: 0.5 },
            "ladder": {"home": {-3.0: 0.5}, "away": {3.0: 0.5}},
            "prices": {"home": {-3.0: -110}, "away": {3.0: -110}},
            "ml": {"home": 0.55, "away": 0.45},
        }
    }
    monkeypatch.setattr(app_main, "reference_probs_from_events", lambda events, gs, **kw: ref)
    pushed = {}
    monkeypatch.setattr(app_main, "push", lambda title, lines: pushed.update(title=title, lines=lines))
    monkeypatch.setattr(app_main, "BANKROLL", 100.0)
    monkeypatch.setattr(app_main, "MIN_EDGE", 0.03)
    monkeypatch.setattr(app_main, "MIN_EDGE_ML", 0.03)
    monkeypatch.setattr(app_main, "KELLY_FRAC", 0.5)
    monkeypatch.setattr(app_main, "MAX_UNIT", 0.02)
    monkeypatch.setattr(app_main, "MAX_INTERP_GAP", 2.0)
    app_main.run_once()
    assert pushed.get("lines") and "ML" in pushed["lines"][0]
    with sqlite3.connect(store.DB_PATH) as conn:
        rows = conn.execute("SELECT market, pick FROM signals").fetchall()
    assert rows and rows[0][0] == "ML" and "HOM ML" in rows[0][1]


def test_integration_positive_odds_format(monkeypatch, tmp_path):
    """Discord notification should include '+' for positive American odds."""
    store.DB_PATH = str(tmp_path / "signals_pos.sqlite")
    games = [
        {
            "game_id": "G3",
            "home": "HOM",
            "away": "AWY",
            "start_utc": "2099-09-07T17:00:00Z",
            "market": "ML",
            "odds_home": None,
            "odds_away": None,
            "line_home": None,
            "line_away": None,
            "ml_home": -110,
            "ml_away": 120,
        }
    ]
    monkeypatch.setattr(app_main, "fetch_odds_events", lambda: [])
    monkeypatch.setattr(app_main, "parse_hr_games", lambda events, **kw: games)
    ref = {"G3": {"fav_ladder": {}, "ml": {"home": 0.45, "away": 0.55}}}
    monkeypatch.setattr(app_main, "reference_probs_from_events", lambda events, gs, **kw: ref)
    pushed = {}
    monkeypatch.setattr(app_main, "push", lambda title, lines: pushed.update(title=title, lines=lines))
    monkeypatch.setattr(app_main, "BANKROLL", 100.0)
    monkeypatch.setattr(app_main, "MIN_EDGE", 0.03)
    monkeypatch.setattr(app_main, "MIN_EDGE_ML", 0.03)
    monkeypatch.setattr(app_main, "KELLY_FRAC", 0.5)
    monkeypatch.setattr(app_main, "MAX_UNIT", 0.02)
    monkeypatch.setattr(app_main, "MAX_INTERP_GAP", 2.0)
    app_main.run_once()
    assert pushed.get("lines") and "+120" in pushed["lines"][0]


def _ml_game(ml_home, ml_away):
    return {
        "game_id": "G4", "home": "HOM", "away": "AWY", "start_utc": "2099-09-07T17:00:00Z",
        "market": "ML", "odds_home": None, "odds_away": None, "line_home": None, "line_away": None,
        "ml_home": ml_home, "ml_away": ml_away,
    }


def _setup(monkeypatch, games, ref):
    pushed = []
    monkeypatch.setattr(app_main, "fetch_odds_events", lambda: [])
    monkeypatch.setattr(app_main, "parse_hr_games", lambda events, **kw: games)
    monkeypatch.setattr(app_main, "reference_probs_from_events", lambda events, gs, **kw: ref)
    monkeypatch.setattr(app_main, "push", lambda title, lines: pushed.append((title, lines)))
    monkeypatch.setattr(app_main, "BANKROLL", 100.0)
    monkeypatch.setattr(app_main, "KELLY_FRAC", 0.5)
    monkeypatch.setattr(app_main, "MAX_UNIT", 0.02)
    return pushed


def test_integration_longshot_needs_larger_edge(monkeypatch, tmp_path):
    """+400 with a 4% edge fails: the longshot threshold is 1% x 5.0 = 5%."""
    store.DB_PATH = str(tmp_path / "longshot.sqlite")
    ref = {"G4": {"fav_ladder": {}, "ml": {"home": 0.79, "away": 0.208, "prices": {"home": -420, "away": 370}}}}
    pushed = _setup(monkeypatch, [_ml_game(-500, 400)], ref)
    monkeypatch.setattr(app_main, "BANKROLL", 1000.0)
    app_main.run_once()
    assert not any("AWY ML" in str(lines) for _, lines in pushed)

    # The same edge at a 6% level passes.
    ref["G4"]["ml"]["away"] = 0.212
    pushed.clear()
    app_main.run_once()
    assert any("AWY ML" in str(lines) for _, lines in pushed)


def test_integration_clv_and_grading(monkeypatch, tmp_path):
    """A later poll records the closing line; scores grade the signal."""
    store.DB_PATH = str(tmp_path / "clv.sqlite")
    ref = {"G4": {"fav_ladder": {}, "ml": {"home": 0.45, "away": 0.50, "prices": {"home": 118, "away": -125}}}}
    pushed = _setup(monkeypatch, [_ml_game(-115, 110)], ref)

    app_main.run_once()  # alert: AWY ML +110, fair 50% -> +5% EV
    with sqlite3.connect(store.DB_PATH) as conn:
        row = conn.execute("SELECT pick, side, ref_odds, clv, close_ts FROM signals").fetchone()
    assert row == ("AWY ML", "away", -125, None, None)  # no close from the alert's own poll

    ref["G4"]["ml"].update(away=0.52, prices={"home": 125, "away": -135})
    app_main.run_once()  # later poll: Pinnacle moved toward the pick
    with sqlite3.connect(store.DB_PATH) as conn:
        close_p, close_ref, clv = conn.execute("SELECT close_p, close_ref_odds, clv FROM signals").fetchone()
    assert close_p == pytest.approx(0.52) and close_ref == -135
    assert clv == pytest.approx(0.52 * 2.1 - 1)  # +9.2% against the close

    # Kickoff passes; the game ends AWY 24, HOM 20.
    with sqlite3.connect(store.DB_PATH) as conn:
        conn.execute("UPDATE signals SET start_utc = ?", (app_main._utc_iso(
            app_main.datetime.now(app_main.timezone.utc) - app_main.timedelta(hours=6)),))
    scores = [{
        "id": "G4", "completed": True, "home_team": "HOM", "away_team": "AWY",
        "scores": [{"name": "HOM", "score": "20"}, {"name": "AWY", "score": "24"}],
    }]
    calls = []
    monkeypatch.setattr(app_main, "fetch_scores", lambda days_from=3: calls.append(days_from) or scores)
    pushed.clear()
    app_main.grade_results()
    with sqlite3.connect(store.DB_PATH) as conn:
        result, pnl, status, stake = conn.execute("SELECT result, pnl, status, stake FROM signals").fetchone()
    assert (result, status) == ("W", "WON") and pnl == pytest.approx(stake * 1.1, abs=0.01)
    assert pushed and pushed[0][0].endswith("Results") and "1-0-0" in pushed[0][1][0]
    assert any("CLV: +9.20%" in line for line in pushed[0][1])

    # Nothing left to grade: no second scores call.
    app_main.grade_results()
    assert calls == [3]
