"""Tests for :mod:`app.core.scan` (alternate lines and player props)."""

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))

from app.core.scan import book_quotes, merge_events, scan_event

NOW = datetime(2099, 9, 7, 12, 0, tzinfo=timezone.utc)
HR = ("hardrockbet", "hardrock")


def _spread(key, home_price, away_price, home_point, market="alternate_spreads"):
    return {"key": key, "markets": [{"key": market, "outcomes": [
        {"name": "H", "price": home_price, "point": home_point},
        {"name": "A", "price": away_price, "point": -home_point},
    ]}]}


def _prop(key, over, under, point=275.5, player="Q. Back"):
    return {"key": key, "markets": [{"key": "player_pass_yds", "outcomes": [
        {"name": "Over", "description": player, "price": over, "point": point},
        {"name": "Under", "description": player, "price": under, "point": point},
    ]}]}


def _event(*books):
    return {"id": "G1", "home_team": "H", "away_team": "A", "bookmakers": list(books)}


def test_book_quotes_keys_both_teams_of_a_spread_by_the_home_line():
    quotes = book_quotes(_spread("x", -110, -105, -2.5), "H", "A", NOW)
    assert quotes == {"SPREAD": {("", -2.5): {"home": -110, "away": -105}}}
    quotes = book_quotes(_prop("x", -115, -105), "H", "A", NOW)
    assert quotes == {"player_pass_yds": {("Q. Back", 275.5): {"over": -115, "under": -105}}}


def test_main_line_at_hard_rock_matches_an_alternate_line_at_pinnacle():
    """Hard Rock's main spread is -2.5; Pinnacle's main is -3, with -2.5 as an alternate."""
    featured = _event(_spread("hardrockbet", -108, -112, -2.5, market="spreads"),
                      _spread("pinnacle", -102, -108, -3.0, market="spreads"))
    extra = _event(_spread("pinnacle", -125, 112, -2.5))
    found = scan_event(merge_events(featured, extra), HR, "pinnacle", NOW)
    by_side = {q["side"]: q for q in found}
    assert set(by_side) == {"home", "away"}
    home = by_side["home"]
    assert (home["market"], home["line"], home["odds"], home["source"], home["ref_odds"]) == (
        "SPREAD", -2.5, -108, "pinnacle", -125)
    assert home["p"] == pytest.approx(0.5409, abs=1e-3)  # -125/+112, conservative
    assert by_side["away"]["line"] == 2.5


def test_prop_uses_consensus_when_pinnacle_has_no_quote():
    event = _event(
        _prop("hardrockbet", 105, -135),
        _prop("fanduel", -115, -115), _prop("draftkings", -120, -110), _prop("betmgm", -110, -120),
    )
    found = {q["side"]: q for q in scan_event(event, HR, "pinnacle", NOW, min_books=3)}
    over = found["over"]
    assert (over["market"], over["player"], over["line"], over["source"], over["books"]) == (
        "player_pass_yds", "Q. Back", 275.5, "consensus", 3)
    assert over["p"] == pytest.approx(0.5, abs=0.01)  # median of the three books
    # Fewer books than min_books: no price.
    assert scan_event(event, HR, "pinnacle", NOW, min_books=4) == []


def test_different_lines_and_one_sided_quotes_are_not_priced():
    event = _event(
        _prop("hardrockbet", 105, -135, point=275.5),
        _prop("fanduel", -115, -115, point=280.5), _prop("draftkings", -115, -115, point=280.5),
        _prop("betmgm", -115, -115, point=280.5),
    )
    assert scan_event(event, HR, "pinnacle", NOW, min_books=3) == []
    one_sided = _prop("pinnacle", -115, -115)
    one_sided["markets"][0]["outcomes"].pop()
    assert scan_event(_event(_prop("hardrockbet", 105, -135), one_sided), HR, "pinnacle", NOW) == []
    assert scan_event(_event(_prop("fanduel", 105, -135)), HR, "pinnacle", NOW) == []  # no Hard Rock
