import sys
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))

from app.core import devig
from app.core.ev import american_to_implied_prob as implied


@pytest.mark.parametrize("prices", [(-110, -110), (-150, 130), (-300, 265), (-1000, 650)])
def test_each_method_sums_to_one(prices):
    q1, q2 = implied(prices[0]), implied(prices[1])
    for method in devig.METHODS:
        p1, p2 = method(q1, q2)
        assert p1 + p2 == pytest.approx(1.0, abs=1e-9)
        assert 0.0 < p2 <= p1 < 1.0


def test_methods_agree_at_even_money():
    q = implied(-110)
    for method in devig.METHODS:
        assert method(q, q) == pytest.approx((0.5, 0.5))


def test_power_and_shin_give_the_longshot_less_than_multiplicative():
    q_fav, q_dog = implied(-300), implied(265)
    mult = devig.multiplicative(q_fav, q_dog)[1]
    shin = devig.shin(q_fav, q_dog)[1]
    power = devig.power(q_fav, q_dog)[1]
    assert mult == pytest.approx(0.2676, abs=1e-4)
    assert shin == pytest.approx(0.2620, abs=1e-4)
    assert power == pytest.approx(0.2592, abs=1e-4)


def test_conservative_pair_takes_the_lowest_value_per_side():
    q_fav, q_dog = implied(-300), implied(265)
    p_fav, p_dog = devig.conservative_pair(q_fav, q_dog)
    assert p_fav == pytest.approx(devig.multiplicative(q_fav, q_dog)[0])
    assert p_dog == pytest.approx(devig.power(q_fav, q_dog)[1])
    assert p_fav + p_dog < 1.0


def test_no_margin_falls_back_to_multiplicative():
    assert devig.power(0.5, 0.45) == pytest.approx(devig.multiplicative(0.5, 0.45))
    assert devig.shin(0.5, 0.45) == pytest.approx(devig.multiplicative(0.5, 0.45))
