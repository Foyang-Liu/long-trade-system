"""Decides what a rule buys and sells. The backtest uses this code, and the daily scan will too."""
import operator
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

import numpy as np
import pandas as pd

from quant_service.rules.factors import FactorData
from quant_service.rules.spec import Condition, ParamRef, Rule

OPERATORS = {">=": operator.ge, ">": operator.gt, "<": operator.lt, "<=": operator.le}


class SellReason(StrEnum):
    RULE = "rule"
    LOSS_LIMIT = "loss_limit"
    FINANCIAL_COLLAPSE = "financial_collapse"
    DELISTED = "delisted"
    STILL_HELD = "still held"  # Not sold when the simulation ended.


@dataclass(frozen=True)
class Signals:
    """For each day and stock: do the rule's conditions hold?"""
    days: pd.DatetimeIndex
    close: np.ndarray
    buy: np.ndarray
    sell: np.ndarray
    rank: np.ndarray
    collapsed: np.ndarray
    suspect: np.ndarray  # Prices that no decision may use.


@dataclass(frozen=True)
class Holding:
    column: int
    opened_on: pd.Timestamp
    price: float  # Average purchase price, adjusted for splits.


@dataclass(frozen=True)
class Decision:
    sells: dict[int, SellReason]  # column -> reason
    buys: list[int]        # columns, best first


def evaluate(rule: Rule, params: dict[str, float], data: FactorData) -> Signals:
    def holds(condition: Condition) -> np.ndarray:
        value = params[condition.value.param] if isinstance(condition.value, ParamRef) else condition.value
        return OPERATORS[condition.op](data.get(condition.factor), np.float32(value))  # Missing values never hold.

    buy = np.logical_and.reduce([holds(c) for c in rule.buy_when.all])
    sell = np.logical_or.reduce([holds(c) for c in rule.sell_when.any])
    return Signals(
        days=data.panel.days,
        close=data.panel.close,
        buy=_confirmed(buy, rule.confirm_days) & data.panel.member & ~data.panel.suspect,
        sell=_confirmed(sell, rule.confirm_days),
        rank=data.get(rule.rank_by),
        collapsed=data.collapsed,
        suspect=data.panel.suspect,
    )


def _confirmed(mask: np.ndarray, days: int) -> np.ndarray:
    """True where the mask was true for `days` days in a row, including today."""
    result = mask.copy()
    for back in range(1, days):
        result[back:] &= mask[:-back]
    result[:days - 1] = False
    return result


def decide(rule: Rule, signals: Signals, day: int, holdings: Sequence[Holding], loss_limit: float) -> Decision:
    """What to do after the close of one day."""
    today = signals.days[day]
    sells: dict[int, SellReason] = {}
    for holding in holdings:
        column = holding.column
        if signals.collapsed[day, column]:  # Known from a report, so it also counts on a day with a suspect price.
            sells[column] = SellReason.FINANCIAL_COLLAPSE
        elif signals.suspect[day, column]:
            continue  # Look again tomorrow.
        elif signals.close[day, column] <= holding.price * (1 - loss_limit):
            sells[column] = SellReason.LOSS_LIMIT
        elif signals.sell[day, column] and today >= holding.opened_on + pd.DateOffset(months=rule.min_holding_months):
            sells[column] = SellReason.RULE

    held = {holding.column for holding in holdings}
    room = rule.max_positions - len(held) + len(sells)
    candidates = [c for c in np.flatnonzero(signals.buy[day] & ~np.isnan(signals.rank[day])) if c not in held]
    candidates.sort(key=lambda c: (-signals.rank[day, c], c))
    return Decision(sells, [int(c) for c in candidates[:room]])
