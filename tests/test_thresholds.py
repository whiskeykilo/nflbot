import sys
from pathlib import Path

import pytest

# Ensure the application package is importable when tests are run directly.
sys.path.append(str(Path(__file__).resolve().parents[1]))

from app import main


def test_spread_threshold_defaults_to_three_percent_floor():
    assert main._spread_edge_threshold({}, 2.5) == pytest.approx(0.03, abs=1e-9)


def test_spread_threshold_increases_near_key_numbers_when_interpolated():
    meta = {"interpolated": True}
    assert main._spread_edge_threshold(meta, 3.0) == pytest.approx(0.04, abs=1e-9)


def test_spread_threshold_increases_for_whole_number_lines():
    meta = {"whole": True}
    assert main._spread_edge_threshold(meta, -6.0) == pytest.approx(0.035, abs=1e-9)


def test_alert_must_clear_threshold():
    thr = main._spread_edge_threshold({}, 2.5)
    low_edge = {"market": "SPREAD", "edge": 0.029, "threshold": thr}
    high_edge = {"market": "SPREAD", "edge": 0.031, "threshold": thr}
    assert not main._passes_threshold(low_edge)
    assert main._passes_threshold(high_edge)


def test_moneyline_threshold_uses_three_percent_floor():
    alert = {"market": "ML", "edge": 0.025, "threshold": main.BASE_ML_EDGE}
    assert not main._passes_threshold(alert)
    alert["edge"] = 0.031
    assert main._passes_threshold(alert)


def test_moneyline_threshold_rises_with_long_odds():
    # 1 point of probability error x decimal odds.
    assert main._ml_edge_threshold(-150) == pytest.approx(0.03)
    assert main._ml_edge_threshold(200) == pytest.approx(0.03)
    assert main._ml_edge_threshold(300) == pytest.approx(0.04)
    assert main._ml_edge_threshold(500) == pytest.approx(0.06)
    assert main._ml_edge_threshold(None) == pytest.approx(0.03)


def test_spread_probs_use_the_conservative_ladder_for_each_side():
    pr = {"fav_ladder": {-2.5: 0.53}, "fav_ladder_hi": {-2.5: 0.54}}
    assert main._spread_probs(pr, -2.5)[0] == pytest.approx(0.53)
    assert main._spread_probs(pr, 2.5)[0] == pytest.approx(0.46)
    assert main._spread_probs({}, 2.5) is None


def test_total_probs_and_monthly_credit_estimate(monkeypatch):
    pr = {"over_ladder": {-44.5: 0.51}, "over_ladder_hi": {-44.5: 0.52}}
    assert main._total_probs(pr, "over", 44.5)[0] == pytest.approx(0.51)
    assert main._total_probs(pr, "under", 44.5)[0] == pytest.approx(0.48)

    main.schedule.clear()
    monkeypatch.setattr(main, "MARKETS", ("h2h", "spreads", "totals"))
    monkeypatch.setattr(main, "EVENT_MARKETS", ())
    main.schedule.every().sunday.at("12:00").do(lambda: None).tag("poll")   # 1 per week
    main.schedule.every().day.at("18:15").do(lambda: None).tag("poll")      # 7 per week
    main.schedule.every().day.at("10:00").do(lambda: None).tag("grade")     # not a poll
    assert main.estimate_monthly_credits() == pytest.approx(8 * 3 * 30.4 / 7)
    # Event scans add 1 credit per market per scanned game.
    monkeypatch.setattr(main, "EVENT_MARKETS", ("alternate_spreads", "alternate_totals"))
    monkeypatch.setattr(main, "EVENT_SCAN_MAX", 2)
    assert main.estimate_monthly_credits() == pytest.approx(8 * 7 * 30.4 / 7)
    main.schedule.clear()
