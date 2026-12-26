"""The simulated account, checked against numbers worked out by hand."""
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest
from market import make_panel, make_reports, make_rule, random_panel

from quant_service.config import BacktestSettings
from quant_service.research.simulate import simulate
from quant_service.rules.engine import Signals, evaluate
from quant_service.rules.factors import FactorData

FREE = BacktestSettings(starting_cash_usd=1000, slippage=0, broker_fee_usd=0, regulatory_fee_on_sales=0, loss_limit=0.5)


def run(panel, buy=(), sell=(), settings=FREE, delisted=None):
    """`buy` and `sell` list the (day, column) pairs on which the rule's conditions hold."""
    def mask(pairs):
        result = np.zeros(panel.close.shape, dtype=bool)
        for day, column in pairs:
            result[day, column] = True
        return result
    signals = Signals(panel.days, panel.close, mask(buy), mask(buy), mask(sell), np.full(panel.close.shape, 0.5), mask([]), panel.suspect)
    return simulate(make_rule(), panel, signals, settings, 0, delisted or {})


def test_buys_at_the_next_opening_price():
    result = run(make_panel([[10], [12], [12]], open=[[10], [11], [12]]), buy=[(0, 0)])
    # One fifth of 1000 buys 200 / 11 shares at the open of day 1, worth 12 each at the close.
    assert list(result.values) == pytest.approx([1000, 800 + 200 / 11 * 12, 800 + 200 / 11 * 12])
    assert result.trades.reason.tolist() == ["still held"]


def test_costs_of_buying_and_selling():
    settings = BacktestSettings(1000, slippage=0.01, broker_fee_usd=2, regulatory_fee_on_sales=0.001, loss_limit=0.5)
    price = np.full((100, 1), 10.0)
    result = run(make_panel(price), buy=[(0, 0)], sell=[(80, 0)], settings=settings)
    shares = (200 - 2) / 10.1
    assert result.trades.proceeds[0] == pytest.approx(shares * 9.9 * 0.999 - 2)
    assert result.values.iloc[-1] == pytest.approx(800 + shares * 9.9 * 0.999 - 2)


def test_dividends_are_reinvested():
    # The price stays at 10 while a 10% dividend is paid on day 2.
    panel = make_panel([[10], [10], [10]], total_return=[[10], [10], [11]])
    assert run(panel, buy=[(0, 0)]).values.iloc[-1] == pytest.approx(800 + 220)


@pytest.mark.parametrize("reason, worth", [("acquired", 200), ("failed", 0)])
def test_delisted_stocks_are_settled(reason, worth):
    panel = make_panel([[10], [10], [10], [np.nan], [np.nan]])
    result = run(panel, buy=[(0, 0)], delisted={1: reason})
    assert result.trades.reason[0] == "delisted" and result.values.iloc[-1] == pytest.approx(800 + worth)


def test_a_paused_stock_keeps_its_value_and_is_sold_when_trading_resumes():
    price = np.full((90, 1), 10.0)
    price[70:75] = np.nan
    result = run(make_panel(price), buy=[(0, 0)], sell=[(69, 0)])
    assert result.values.iloc[72] == pytest.approx(1000)
    assert result.trades.closed_on[0] == result.values.index[75]


def test_nothing_is_bought_at_a_price_of_zero():
    result = run(make_panel([[10], [10], [10]], open=[[10], [0], [10]]), buy=[(0, 0)])
    assert result.trades.empty and result.values.iloc[-1] == 1000


def test_a_holding_that_leaves_the_list_still_reaches_its_sell_rule():
    """The stock falls after it stops being allowed. Its rank must still trigger the sale."""
    price = np.stack([100 * 1.002 ** np.arange(500), 100 * 1.001 ** np.arange(500), 100 * 1.0005 ** np.arange(500)], axis=1)
    price[300:, 0] = price[299, 0] * 0.997 ** np.arange(1, 201)
    member = np.ones(price.shape, dtype=bool)
    member[300:, 0] = False
    rule = make_rule(rank_by="return_6m_rank", buy_when={"all": [{"factor": "return_6m_rank", "op": ">=", "value": 1}]},
                     sell_when={"any": [{"factor": "return_6m_rank", "op": "<", "value": 0.4}]})
    panel = make_panel(price, member=member)
    trades = simulate(rule, panel, evaluate(rule, {}, FactorData(panel, make_reports())), FREE, 127).trades
    first = trades[trades.instrument_id == 1].iloc[0]
    assert first.reason == "rule" and first.closed_on < panel.days[400]


def test_loss_limit_sells_at_the_next_open():
    result = run(make_panel([[10], [10], [5], [4], [4]]), buy=[(0, 0)])
    assert result.trades.reason[0] == "loss_limit" and result.trades.proceeds[0] == pytest.approx(80)


def test_never_more_positions_than_allowed_and_never_negative_cash():
    result = run(make_panel(np.full((5, 9), 10.0)), buy=[(day, c) for day in range(4) for c in range(9)])
    assert len(result.trades) == 5 and result.invested.max() <= 1 + 1e-9


@pytest.mark.parametrize("seed", range(20))
def test_normal_sales_never_happen_before_three_months(seed):
    """Random prices and random rules: the 3-month limit must always hold."""
    random = np.random.default_rng(seed)
    factor = random.choice(["return_6m", "return_6m_rank", "price_vs_avg_200d", "drawdown_from_high_12m"])
    level = float(random.uniform(-0.2, 0.6))
    rule = make_rule(confirm_days=int(random.integers(1, 6)), min_holding_months=int(random.integers(3, 7)),
                     buy_when={"all": [{"factor": factor, "op": ">", "value": level}]},
                     sell_when={"any": [{"factor": factor, "op": "<", "value": level}]})
    panel = random_panel(700, 12, seed)
    signals = evaluate(rule, {}, FactorData(panel, make_reports()))
    trades = simulate(rule, panel, signals, replace(FREE, loss_limit=0.3), 0).trades
    normal = trades[trades.reason == "rule"]
    assert (normal.closed_on >= normal.opened_on + pd.DateOffset(months=rule.min_holding_months)).all()


def test_the_random_rules_really_trade():
    """Guards the test above: it would prove nothing if no rule ever sold."""
    panel = random_panel(700, 12, 3)
    trades = simulate(make_rule(), panel, evaluate(make_rule(), {}, FactorData(panel, make_reports())), FREE, 0).trades
    assert (trades.reason == "rule").sum() > 10
