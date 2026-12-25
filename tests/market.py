"""Small made-up markets for testing rules without a database."""
import numpy as np
import pandas as pd

from quant_service.data_view import Panel
from quant_service.rules.spec import Rule, parse_rule

REPORT_COLUMNS = ["instrument_id", "known_at", "period_end", "revenue", "gross_profit", "net_income", "operating_cash_flow",
                  "capital_spending", "total_assets", "total_equity", "total_debt", "shares_outstanding"]


def make_panel(close, open=None, total_return=None, member=None, suspect=None, start="2020-01-02") -> Panel:
    """One row per day, one column per stock. Stock ids are 1, 2, 3 and so on."""
    close = np.asarray(close, dtype="float32")
    return Panel(days=pd.bdate_range(start, periods=len(close)), ids=np.arange(1, close.shape[1] + 1),
                 open=close if open is None else np.asarray(open, dtype="float32"), close=close,
                 total_return=close if total_return is None else np.asarray(total_return, dtype="float32"),
                 member=np.ones(close.shape, dtype=bool) if member is None else np.asarray(member),
                 suspect=np.zeros(close.shape, dtype=bool) if suspect is None else np.asarray(suspect))


def random_panel(days: int, stocks: int, seed: int) -> Panel:
    steps = np.random.default_rng(seed).normal(0.0003, 0.03, (days, stocks))
    return make_panel(50 * np.exp(np.cumsum(steps, axis=0)))


def make_reports(*rows: dict) -> pd.DataFrame:
    defaults = {"revenue": 1000, "gross_profit": 600, "net_income": 100, "operating_cash_flow": 150, "capital_spending": 40,
                "total_assets": 5000, "total_equity": 2000, "total_debt": 700, "shares_outstanding": 10}
    return pd.DataFrame([{**defaults, **row} for row in rows], columns=REPORT_COLUMNS)


def make_rule(**changes) -> Rule:
    text = """
strategy: test-rule
market: US
idea: Only used in tests
min_holding_months: 3
max_positions: 5
confirm_days: 1
rank_by: return_6m
buy_when: {all: [{factor: return_6m, op: ">", value: 0}]}
sell_when: {any: [{factor: return_6m, op: "<", value: 0}]}
"""
    rule = parse_rule(text)
    return Rule.model_validate({**rule.model_dump(), **changes})
