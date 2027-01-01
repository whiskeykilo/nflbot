"""Tests for the promo pricer (:mod:`app.core.promo`, :mod:`app.promo`)."""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))

from app import promo as cli
from app.adapters import odds_api
from app.core import promo, store


def test_promo_math():
    assert promo.b_to_american(1.5) == 150 and promo.b_to_american(0.5) == -200
    assert promo.boosted_b(1.5, 30) == pytest.approx(1.95)
    assert promo.ev_cash(0.4, 1.5) == pytest.approx(0.0)
    assert promo.ev_cash(0.4, 1.95) == pytest.approx(0.18)
    assert promo.ev_bonus_bet(0.25, 3.0) == pytest.approx(0.75)
    # -110 coin flip: -4.5% alone; a 70% refund of the losing half adds 35%.
    assert promo.ev_no_sweat(0.5, 100 / 110, 0.70) == pytest.approx(-0.04545 + 0.35, abs=1e-4)
    assert promo.kelly(0.4, 1.5) == pytest.approx(0.0) and promo.kelly(0.3, 1.5) == 0.0 and promo.kelly(0.5, 1.5) == pytest.approx(1 / 6)
    b, p = promo.combine_legs([(150, 0.4), (-110, 0.5)])
    assert b == pytest.approx(2.5 * (1 + 100 / 110) - 1) and p == pytest.approx(0.2)
    # The pick's side of +150/-170 is the underdog: below the proportional 38.9%.
    assert promo.fair_prob_from_prices(150, -170) == pytest.approx(0.384, abs=2e-3)


def _run(argv):
    return "\n".join(cli.evaluate(cli.build_parser().parse_args(argv)))


def test_cli_profit_boost_with_reference_prices(monkeypatch):
    # Fixed sizing inputs: the test must not depend on the environment's BANKROLL.
    monkeypatch.setattr(cli, "BANKROLL", 500.0)
    monkeypatch.setattr(cli, "KELLY_FRAC", 0.5)
    monkeypatch.setattr(cli, "MAX_UNIT", 0.02)
    out = _run(["boost", "--boost", "30", "--odds", "+150", "--ref=+150/-170", "--max-stake", "25"])
    assert "30% -> +195" in out
    assert "EV without boost:  -4.1%" in out and "EV with boost:     +13.2%" in out
    assert "Stake:             $10.00" in out  # capped by MAX_UNIT (2% of $500)
    assert "Verdict:           +EV" in out


def test_cli_bonus_nosweat_parlay_and_errors():
    assert "75.0% of face value" in _run(["bonus", "--amount", "20", "--odds", "+300", "--prob", "0.25"])
    assert "EV with refund:    +30.5%" in _run(["nosweat", "--stake", "50", "--odds=-110", "--prob", "50"])
    out = _run(["price", "--leg=+150:0.4", "--leg=-110:0.5"])
    assert "2-leg parlay at +377" in out and "Verdict:           -EV, skip" in out
    with pytest.raises(cli.PromoError):
        _run(["price", "--odds", "+120"])           # no reference
    with pytest.raises(cli.PromoError):
        _run(["price", "--odds", "50", "--prob", "0.5"])  # not American odds
    assert cli.main(["price", "--odds", "+120"]) == 2


def _snapshot(tmp_path):
    start = (datetime.now(timezone.utc) + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def book(key, ml, spread, total):
        return {"key": key, "markets": [
            {"key": "h2h", "outcomes": [{"name": "Dallas Cowboys", "price": ml[0]},
                                        {"name": "New York Giants", "price": ml[1]}]},
            {"key": "spreads", "outcomes": [{"name": "Dallas Cowboys", "price": spread[0], "point": -2.5},
                                            {"name": "New York Giants", "price": spread[1], "point": 2.5}]},
            {"key": "totals", "outcomes": [{"name": "Over", "price": total[0], "point": 44.5},
                                           {"name": "Under", "price": total[1], "point": 44.5}]},
        ]}

    events = [{
        "id": "G1", "commence_time": start, "home_team": "Dallas Cowboys", "away_team": "New York Giants",
        "bookmakers": [book("hardrockbet", (-105, -115), (-110, -110), (-112, -108)),
                       book("pinnacle", (-125, 114), (-108, -102), (-105, -105))],
    }]
    store.DB_PATH = str(tmp_path / "bets.sqlite")
    odds_api.save_snapshot(odds_api.NFL, events, str(tmp_path))


def test_cli_live_lookup_uses_the_saved_snapshot(monkeypatch, tmp_path):
    _snapshot(tmp_path)
    monkeypatch.setattr(odds_api, "fetch_odds_events", lambda *a, **k: pytest.fail("no API call expected"))

    out = _run(["boost", "--boost", "25", "--team", "cowboys"])
    assert "Dallas Cowboys ML at -105" in out            # Hard Rock's price from the feed
    assert "Fair probability:  54.3%" in out and "saved snapshot" in out
    assert "25% -> +119" in out and "Verdict:           +EV" in out

    out = _run(["price", "--team", "giants", "--market", "spread"])
    assert "New York Giants +2.5 at -110" in out and "Verdict:           -EV, skip" in out

    out = _run(["price", "--team", "cowboys", "--market", "total", "--side", "under"])
    assert "Under 44.5 at -108" in out and "Fair probability:  50.0%" in out

    with pytest.raises(cli.PromoError, match="its line is different"):
        _run(["price", "--team", "cowboys", "--market", "spread", "--line=-4.5", "--odds", "+150"])
    with pytest.raises(cli.PromoError, match="no upcoming NFL game"):
        _run(["price", "--team", "packers"])


def test_cli_live_lookup_calls_the_api_when_the_snapshot_is_old(monkeypatch, tmp_path):
    _snapshot(tmp_path)
    saved = odds_api.load_snapshot(odds_api.NFL, str(tmp_path), 3600)
    calls = []
    monkeypatch.setattr(odds_api, "fetch_odds_events", lambda sport, *a, **k: calls.append(sport) or saved)
    out = _run(["price", "--team", "cowboys", "--max-age", "0"])
    assert calls == [odds_api.NFL] and "live call" in out
