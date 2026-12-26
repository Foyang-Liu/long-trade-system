import numpy as np
import pandas as pd
import pytest
from market import make_panel

from quant_service.config import BacktestSettings
from quant_service.research import metrics


def series(values, start="2020-01-01", freq="D") -> pd.Series:
    return pd.Series(values, index=pd.date_range(start, periods=len(values), freq=freq), dtype=float)


def test_yearly_return():
    assert metrics.yearly_return(series(np.linspace(100, 121, 731))) == pytest.approx(0.1, abs=1e-3)


def test_worst_fall():
    assert metrics.worst_fall(series([100, 120, 90, 110, 60, 130])) == pytest.approx(-0.5)


def test_yearly_table_starts_from_the_first_value():
    values = pd.Series([100.0, 110.0, 121.0], index=pd.to_datetime(["2020-06-01", "2020-12-31", "2021-12-31"]))
    table = metrics.yearly_table(values, values * 0 + 1)
    assert table["rule"].tolist() == pytest.approx([0.1, 0.1]) and table["index"].tolist() == [0, 0]


def test_share_of_periods_ahead():
    fast, slow = series(1.002 ** np.arange(300)), series(1.001 ** np.arange(300))
    assert metrics.share_of_years_ahead(fast, slow) == 1 and metrics.share_of_years_ahead(slow, fast) == 0
    assert metrics.share_of_years_ahead(fast[:100], slow[:100]) is None


FREE = BacktestSettings(1000, slippage=0, broker_fee_usd=0, regulatory_fee_on_sales=0, loss_limit=0.5)


def gains(settings=FREE, delisted=None, last=100):
    """One stock that rises 1 a day from 100 and opens 1 lower than it closes. Bought on days 0 and 60 for 200."""
    close = np.linspace(100, 199, 100)[:, None]
    close[last:] = np.nan
    panel = make_panel(close, open=close - 1)
    trades = pd.DataFrame({"opened_on": panel.days[[0, 60]], "instrument_id": [1, 1], "cost": [200.0, 200.0]})
    return metrics.after_buying(trades, panel, delisted or {}, np.full(100, 50.0), np.full(100, 55.0), settings)


def test_gain_after_buying_counts_from_the_price_paid_and_only_finished_periods():
    result = gains()
    assert result["3 months"] == {"trades": 1, "stock": pytest.approx(163 / 99 - 1), "index": pytest.approx(0.1)}
    assert result["6 months"] == {"trades": 0, "stock": None, "index": None}


def test_gain_after_buying_is_after_costs():
    result = gains(BacktestSettings(1000, slippage=0.01, broker_fee_usd=2, regulatory_fee_on_sales=0.001, loss_limit=0.5))
    units = 198 / (99 * 1.01)
    assert result["3 months"]["stock"] == pytest.approx((units * 163 * 0.99 * 0.999 - 2) / 200 - 1)


@pytest.mark.parametrize("reason, worth", [("failed", 0), ("acquired", 119 / 99)])
def test_gain_after_buying_a_stock_that_is_delisted(reason, worth):
    assert gains(delisted={1: reason}, last=20)["3 months"]["stock"] == pytest.approx(worth - 1)


def test_monthly_lead_over_the_index():
    days = pd.to_datetime(["2020-01-15", "2020-01-31", "2020-02-14", "2020-02-28", "2020-03-31"])
    rule, index = pd.Series([100.0, 110, 90, 121, 121], days), pd.Series([50.0, 51, 60, 51, 51], days)
    assert metrics.monthly_excess(rule, index).tolist() == pytest.approx([0.08, 0.1, 0])


def test_steadiness():
    assert metrics.steadiness(pd.Series([0.01, 0.02, 0.03])) == pytest.approx(2)
    assert metrics.steadiness(pd.Series([0.01, 0.01, 0.01, 0.01])) is None


def test_only_periods_of_about_a_year_or_more_get_a_yearly_rate():
    def shown(days):
        result = metrics.returns(series(np.linspace(100, 110, days)), series(np.linspace(100, 102, days)))
        return metrics.shown_returns(result)
    assert shown(182) == pytest.approx((0.1, 0.02))  # Not 21% a year.
    assert shown(731) == pytest.approx((1.1**0.5 - 1, 1.02**0.5 - 1), abs=1e-3)
