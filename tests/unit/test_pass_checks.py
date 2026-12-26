import numpy as np
import pandas as pd
import pytest

from quant_service.config import PassMarks
from quant_service.registry import checks

MARKS = PassMarks(0.02, 0.6, 1.2, 100, 0.9, 3)
GOOD = {"yearly_return": 0.13, "index_yearly_return": 0.1, "worst_fall": -0.36, "index_worst_fall": -0.3,
        "share_of_12_month_periods_ahead": 0.6, "closed_trades": 100, "is_short": False}


def failed(changes=None, nearby=(0.01, 0.02), luck=0.95) -> list[str]:
    return [c.name for c in checks.training_checks({**GOOD, **(changes or {})}, nearby, luck, MARKS) if not c.passed]


def test_a_good_rule_passes_everything():
    assert failed() == [] and failed(nearby=()) == []


@pytest.mark.parametrize("arguments, name", [
    ({"changes": {"yearly_return": 0.119}}, checks.RETURN),
    ({"changes": {"share_of_12_month_periods_ahead": 0.59}}, checks.PERIODS),
    ({"changes": {"share_of_12_month_periods_ahead": None}}, checks.PERIODS),
    ({"changes": {"worst_fall": -0.37}}, checks.FALL),
    ({"changes": {"closed_trades": 99}}, checks.TRADES),
    ({"nearby": (0.05, -0.001)}, checks.NEARBY),
    ({"luck": 0.89}, checks.LUCK),
    ({"luck": None}, checks.LUCK),
])
def test_each_check_can_fail_alone(arguments, name):
    assert failed(**arguments) == [name]


def test_reserved_years():
    assert checks.reserved_check(GOOD).passed
    assert not checks.reserved_check({**GOOD, "yearly_return": 0.1}).passed


def test_reserved_period_under_a_year_shows_the_plain_result():
    short = {**GOOD, "is_short": True, "total_return": -0.03, "index_total_return": 0.01}
    result = checks.reserved_check(short)
    assert result.value == pytest.approx(-0.04) and not result.passed


def test_luck_matches_the_published_example():
    """Bailey and López de Prado (2014): 5 years of daily returns, the best of 100 tries, result 0.9004."""
    result = checks.deflated_sharpe(2.5 / 250**0.5, 1250, skew=-3, kurtosis=10, count=100, spread=(0.5 / 250) ** 0.5)
    assert result == pytest.approx(0.9004, abs=0.0005)


def test_more_tries_make_the_same_result_less_convincing():
    months = pd.Series(np.random.default_rng(0).normal(0.004, 0.02, 192))
    few, many = [0.1, 0.2], [0.1, 0.2] * 50
    assert checks.confidence_not_luck(months, few) > checks.confidence_not_luck(months, many)
    assert checks.confidence_not_luck(months[:11], few) is None
