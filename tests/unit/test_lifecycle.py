import pytest

from quant_service.registry.lifecycle import lowest_expected


def test_the_lowest_normal_lead_by_hand():
    """Mean 1% a month and deviation 2%: over 4 months 4% minus 1.6449 x 2% x 2."""
    months = [0.03, -0.01] * 50
    deviation = 0.02 * (100 / 99) ** 0.5
    assert lowest_expected(months, 4, 0.95) == pytest.approx(0.04 - 1.644854 * deviation * 2, abs=1e-6)


def test_a_short_backtest_predicts_nothing():
    assert lowest_expected([0.01] * 11, 6, 0.95) is None
