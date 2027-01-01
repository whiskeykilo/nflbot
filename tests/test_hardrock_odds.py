"""Tests for :mod:`app.adapters.hardrock_odds`."""

from datetime import datetime, timezone
from pathlib import Path

# Ensure the application package is importable when tests are run directly.
import sys
sys.path.append(str(Path(__file__).resolve().parents[1]))

from app.adapters.hardrock_odds import parse_hr_games

NOW = datetime(2099, 9, 7, 12, 0, tzinfo=timezone.utc)


def _event(bookmakers, commence="2099-09-07T17:00:00Z"):
    return {
        "id": "game-1",
        "commence_time": commence,
        "home_team": "JAX",
        "away_team": "MIA",
        "bookmakers": bookmakers,
    }


def _book(key, last_update=None, spread=(-110, 100), ml=(-130, 120)):
    book = {
        "key": key,
        "markets": [
            {
                "key": "spreads",
                "outcomes": [
                    {"name": "JAX", "price": spread[0], "point": -2.5},
                    {"name": "MIA", "price": spread[1], "point": 2.5},
                ],
            },
            {
                "key": "h2h",
                "outcomes": [
                    {"name": "JAX", "price": ml[0]},
                    {"name": "MIA", "price": ml[1]},
                ],
            },
        ],
    }
    if last_update:
        book["last_update"] = last_update
    return book


def test_parse_hr_games_parses_response_and_skips_past_games():
    events = [
        _event([_book("hardrock")]),
        {  # This game is in the past and should be filtered out
            "id": "old-game",
            "commence_time": "2000-01-01T00:00:00Z",
            "home_team": "AAA",
            "teams": ["AAA", "BBB"],
            "bookmakers": [],
        },
    ]

    games = parse_hr_games(events, days_from=7, now=NOW)

    assert games == [
        {
            "game_id": "game-1",
            "home": "JAX",
            "away": "MIA",
            "start_utc": "2099-09-07T17:00:00Z",
            "market": "BOTH",
            "odds_home": -110,
            "odds_away": 100,
            "line_home": -2.5,
            "line_away": 2.5,
            "ml_home": -130,
            "ml_away": 120,
            "total": None,
            "odds_over": None,
            "odds_under": None,
        }
    ]


def test_parse_hr_games_skips_games_after_cutoff():
    events = [_event([_book("hardrockbet")], commence="2099-09-20T17:00:00Z")]
    assert parse_hr_games(events, days_from=7, now=NOW) == []


def test_parse_hr_games_never_uses_the_reference_book_as_hard_rock():
    """The shared response lists Pinnacle first; its prices must not leak in."""
    events = [_event([_book("pinnacle", spread=(-105, -105), ml=(-140, 125)), _book("hardrockbet")])]
    game = parse_hr_games(events, now=NOW)[0]
    assert (game["odds_home"], game["ml_home"]) == (-110, -130)

    only_pinnacle = [_event([_book("pinnacle")])]
    game = parse_hr_games(only_pinnacle, now=NOW)[0]
    assert game["odds_home"] is None and game["ml_home"] is None


def test_parse_hr_games_drops_stale_quotes():
    fresh = _event([_book("hardrockbet", last_update="2099-09-07T11:55:00Z")])
    stale = _event([_book("hardrockbet", last_update="2099-09-07T11:00:00Z")])

    game = parse_hr_games([fresh], now=NOW, max_quote_age_s=1200)[0]
    assert game["ml_home"] == -130

    game = parse_hr_games([stale], now=NOW, max_quote_age_s=1200)[0]
    assert game["ml_home"] is None and game["odds_home"] is None

    # Age check off: the old quote is used.
    game = parse_hr_games([stale], now=NOW, max_quote_age_s=0)[0]
    assert game["ml_home"] == -130


def test_parse_hr_games_reads_totals():
    book = _book("hardrockbet")
    book["markets"].append({
        "key": "totals",
        "outcomes": [
            {"name": "Over", "price": -112, "point": 44.5},
            {"name": "Under", "price": -108, "point": 44.5},
        ],
    })
    game = parse_hr_games([_event([book])], now=NOW)[0]
    assert (game["total"], game["odds_over"], game["odds_under"]) == (44.5, -112, -108)
