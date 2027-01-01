import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

# Ensure repo root on path for package imports
sys.path.append(str(Path(__file__).resolve().parents[1]))

from app.adapters.reference_probs import reference_probs_from_events

NOW = datetime(2099, 9, 7, 12, 0, tzinfo=timezone.utc)
GAMES = [{"game_id": "G1", "home": "H", "away": "A"}]


def _events(last_update=None, ml=(-150, 130)):
    book = {
        "key": "pinnacle",
        "markets": [
            {
                "key": "spreads",
                "outcomes": [
                    {"name": "H", "price": -120, "point": -2.5},
                    {"name": "A", "price": 110, "point": 2.5},
                ],
            },
            {
                "key": "h2h",
                "outcomes": [
                    {"name": "H", "price": ml[0]},
                    {"name": "A", "price": ml[1]},
                ],
            },
        ],
    }
    if last_update:
        book["last_update"] = last_update
    return [{"id": "G1", "home_team": "H", "away_team": "A", "bookmakers": [book]}]


def test_reference_probs_are_conservative():
    probs = reference_probs_from_events(_events(), GAMES, now=NOW)

    assert "G1" in probs
    ref = probs["G1"]
    # Favorite: the multiplicative de-vig is the lowest estimate.
    assert ref["p_home"] == pytest.approx(0.5338983050847457, abs=1e-4)
    assert ref["ml"]["home"] == pytest.approx(0.5798319327731092, abs=1e-4)
    # Underdog: lower than the multiplicative value (0.4661 / 0.4202).
    assert ref["p_away"] == pytest.approx(0.4650, abs=1e-4)
    assert ref["ml"]["away"] == pytest.approx(0.4160, abs=1e-4)
    # Both sides are conservative, so they sum to less than 1.
    assert ref["ml"]["home"] + ref["ml"]["away"] < 1.0
    assert ref["ml"]["prices"] == {"home": -150, "away": 130}


def test_reference_ladders_price_each_side_conservatively():
    ref = reference_probs_from_events(_events(), GAMES, now=NOW)["G1"]
    assert ref["fav_ladder"][-2.5] == pytest.approx(ref["p_home"])
    # The high ladder gives the low underdog probability.
    assert 1.0 - ref["fav_ladder_hi"][-2.5] == pytest.approx(ref["p_away"])
    assert ref["fav_ladder_hi"][-2.5] > ref["fav_ladder"][-2.5]


def test_longshot_moneyline_is_not_overstated():
    """-300/+265: proportional de-vig gives the dog 26.8%; conservative gives 25.9%."""
    ref = reference_probs_from_events(_events(ml=(-300, 265)), GAMES, now=NOW)["G1"]
    assert ref["ml"]["away"] == pytest.approx(0.2592, abs=5e-4)
    assert ref["ml"]["home"] == pytest.approx(0.7324, abs=5e-4)


def test_stale_reference_quotes_are_ignored():
    fresh = _events(last_update="2099-09-07T11:50:00Z")
    stale = _events(last_update="2099-09-07T10:00:00Z")
    assert "G1" in reference_probs_from_events(fresh, GAMES, now=NOW, max_quote_age_s=1200)
    assert reference_probs_from_events(stale, GAMES, now=NOW, max_quote_age_s=1200) == {}


def test_reference_missing_without_pinnacle():
    events = _events()
    events[0]["bookmakers"][0]["key"] = "hardrockbet"
    assert reference_probs_from_events(events, GAMES, now=NOW) == {}
    assert reference_probs_from_events([], GAMES, now=NOW) == {}


def test_totals_reference_prices_over_and_under_conservatively():
    from app.core.pricing import total_probs

    events = _events()
    events[0]["bookmakers"][0]["markets"].append({
        "key": "totals",
        "outcomes": [
            {"name": "Over", "price": -120, "point": 44.5},
            {"name": "Under", "price": 110, "point": 44.5},
        ],
    })
    ref = reference_probs_from_events(events, GAMES, now=NOW)["G1"]
    assert ref["prices"]["over"] == {44.5: -120} and ref["prices"]["under"] == {44.5: 110}
    over = total_probs(ref, "over", 44.5)
    under = total_probs(ref, "under", 44.5)
    assert over[0] == pytest.approx(0.5339, abs=1e-4)   # favorite side: multiplicative
    assert under[0] == pytest.approx(0.4650, abs=1e-4)  # other side: lower than 0.4661
    assert total_probs(ref, "over", 45.5) is None       # Pinnacle has no price at this line
