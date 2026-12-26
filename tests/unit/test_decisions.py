import numpy as np
import pandas as pd
import pytest
from market import make_rule

from quant_service.rules.engine import Holding, SellReason, Signals, _confirmed, decide

DAY = 0
TODAY = pd.Timestamp("2024-06-03")


def signals(close, buy=None, sell=None, rank=None, collapsed=None, suspect=None) -> Signals:
    def row(values, fill):
        return np.array([values if values is not None else [fill] * len(close)])
    return Signals(pd.DatetimeIndex([TODAY]), np.array([close], dtype=float), row(buy, False), row(buy, False), row(sell, False),
                   row(rank, 0.5).astype(float), row(collapsed, False), row(suspect, False))


def held(column, months=0.0, price=100.0) -> Holding:
    return Holding(column, TODAY - pd.DateOffset(days=int(months * 30.5)), price)


def test_sell_rule_waits_for_three_months():
    rule = make_rule()
    today = signals([100.0, 100.0], sell=[True, True])
    young, old = Holding(0, pd.Timestamp("2024-03-04"), 100), Holding(1, pd.Timestamp("2024-03-03"), 100)
    assert decide(rule, today, DAY, [young, old], 0.5).sells == {1: "rule"}


def test_early_warnings_do_not_wait():
    today = signals([50.0, 51.0, 90.0], collapsed=[False, False, True])
    decision = decide(make_rule(), today, DAY, [held(0), held(1), held(2)], 0.5)
    assert decision.sells == {0: "loss_limit", 2: "financial_collapse"}


def test_a_suspect_price_waits_but_bad_news_from_a_report_does_not():
    today = signals([1.0, 1.0], sell=[True, True], collapsed=[False, True], suspect=[True, True])
    assert decide(make_rule(), today, DAY, [held(0, months=6), held(1)], 0.5).sells == {1: SellReason.FINANCIAL_COLLAPSE}


def test_a_stock_without_a_price_today_is_kept():
    assert decide(make_rule(), signals([np.nan]), DAY, [held(0, months=6)], 0.5).sells == {}


def test_buys_the_best_ranked_first_and_only_when_there_is_room():
    today = signals([10.0] * 7, buy=[True] * 6 + [False], rank=[0.1, 0.9, 0.5, 0.8, np.nan, 0.7, 1.0])
    assert decide(make_rule(), today, DAY, [], 0.5).buys == [1, 3, 5, 2, 0]  # No rank, no purchase.
    assert decide(make_rule(), today, DAY, [held(c, price=10) for c in (1, 6, 4)], 0.5).buys == [3, 5]


def test_a_sale_makes_room_for_a_purchase():
    today = signals([10.0] * 6, buy=[False] * 5 + [True], sell=[True] + [False] * 5)
    full = [held(c, months=4, price=10) for c in range(5)]
    decision = decide(make_rule(), today, DAY, full, 0.5)
    assert decision.sells == {0: "rule"} and decision.buys == [5]


@pytest.mark.parametrize("days, expected", [(1, [1, 1, 0, 1, 1, 1]), (3, [0, 0, 0, 0, 0, 1])])
def test_conditions_must_hold_several_days_in_a_row(days, expected):
    mask = np.array([[1], [1], [0], [1], [1], [1]], dtype=bool)
    assert list(_confirmed(mask, days)[:, 0]) == [bool(x) for x in expected]
