import sys
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))

from app.core.grade import final_scores, grade_signal


def _sig(market, side, odds, line=None, stake=10.0):
    return {"market": market, "side": side, "odds": odds, "line": line, "stake": stake}


def test_final_scores_needs_a_completed_game():
    event = {
        "completed": True, "home_team": "H", "away_team": "A",
        "scores": [{"name": "A", "score": "17"}, {"name": "H", "score": "24"}],
    }
    assert final_scores(event) == (24, 17)
    assert final_scores(dict(event, completed=False)) is None
    assert final_scores(dict(event, scores=None)) is None


def test_moneyline_grading():
    assert grade_signal(_sig("ML", "home", -150), 24, 17) == ("W", pytest.approx(6.67))
    assert grade_signal(_sig("ML", "away", 130), 24, 17) == ("L", -10.0)
    assert grade_signal(_sig("ML", "away", 130), 17, 24) == ("W", pytest.approx(13.0))
    assert grade_signal(_sig("ML", "home", -150), 20, 20) == ("P", 0.0)


def test_spread_grading():
    # Home wins by 7.
    assert grade_signal(_sig("SPREAD", "home", -110, line=-6.5), 24, 17)[0] == "W"
    assert grade_signal(_sig("SPREAD", "home", -110, line=-7.0), 24, 17)[0] == "P"
    assert grade_signal(_sig("SPREAD", "home", -110, line=-7.5), 24, 17)[0] == "L"
    assert grade_signal(_sig("SPREAD", "away", -110, line=7.5), 24, 17)[0] == "W"
    assert grade_signal(_sig("SPREAD", "away", -110, line=6.5), 24, 17)[0] == "L"


def test_total_grading():
    # Final 24-17: 41 points.
    assert grade_signal(_sig("TOTAL", "over", -110, line=40.5), 24, 17)[0] == "W"
    assert grade_signal(_sig("TOTAL", "under", -110, line=40.5), 24, 17)[0] == "L"
    assert grade_signal(_sig("TOTAL", "over", -110, line=41.0), 24, 17)[0] == "P"
    assert grade_signal(_sig("TOTAL", "under", -110, line=44.5), 24, 17)[0] == "W"
