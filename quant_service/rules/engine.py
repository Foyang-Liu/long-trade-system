"""Decides what a rule buys and sells. The backtest and the daily scan both use this code."""
import operator
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

import numpy as np
import pandas as pd

from quant_service.rules.factors import FactorData
from quant_service.rules.spec import Condition, ParamRef, Rule

LATE_REPORT_DAYS = 65  # Trading days, about a quarter. A report can be delivered after its filing date.
OPERATORS = {">=": operator.ge, ">": operator.gt, "<": operator.lt, "<=": operator.le}


class Side(StrEnum):
    BUY = "buy"
    SELL = "sell"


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
    qualifies: np.ndarray  # The buy conditions hold, even if the stock is not on the allowed list.
    buy: np.ndarray        # The same, for allowed stocks only.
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
    qualifies = _confirmed(buy, rule.confirm_days) & ~data.panel.suspect
    return Signals(
        days=data.panel.days,
        close=data.panel.close,
        qualifies=qualifies,
        buy=qualifies & data.panel.member,
        sell=_confirmed(sell, rule.confirm_days),
        rank=data.get(rule.rank_by),
        collapsed=data.collapsed,
        suspect=data.panel.suspect,
    )


def warnings_only(data: FactorData) -> Signals:
    """For a stock bought without a rule: nothing but the early warnings."""
    never = np.zeros(data.panel.close.shape, dtype=bool)
    return Signals(data.panel.days, data.panel.close, never, never, never, np.full(never.shape, np.nan),
                   data.collapsed, data.panel.suspect)


def _confirmed(mask: np.ndarray, days: int) -> np.ndarray:
    """True where the mask was true for `days` days in a row, including today."""
    result = mask.copy()
    for back in range(1, days):
        result[back:] &= mask[:-back]
    result[:days - 1] = False
    return result


def why_sell(signals: Signals, day: int, holding: Holding, loss_limit: float, min_holding_months: int) -> SellReason | None:
    """The first reason to sell after the close of one day, if there is one."""
    return next(iter(reasons_to_sell(signals, day, holding, loss_limit, min_holding_months)), None)


def reasons_to_sell(signals: Signals, day: int, holding: Holding, loss_limit: float, min_holding_months: int) -> list[SellReason]:
    """Every reason to sell after the close of one day. The early warnings come first and do not wait for the minimum time."""
    column, reasons = holding.column, []
    # A collapse is marked on the filing date. If the report arrived later, that day was already scanned, so look back.
    first = max(int(signals.days.searchsorted(holding.opened_on)), day + 1 - LATE_REPORT_DAYS)
    if signals.collapsed[first:day + 1, column].any():  # From a report, so it also counts on a day with a suspect price.
        reasons.append(SellReason.FINANCIAL_COLLAPSE)
    if signals.suspect[day, column]:
        return reasons  # Look at the price again tomorrow.
    if signals.close[day, column] <= holding.price * (1 - loss_limit):
        reasons.append(SellReason.LOSS_LIMIT)
    if signals.sell[day, column] and signals.days[day] >= earliest_sale(holding.opened_on, min_holding_months):
        reasons.append(SellReason.RULE)
    return reasons


def earliest_sale(bought_on: pd.Timestamp, min_holding_months: int) -> pd.Timestamp:
    """The first day on which a rule may sell."""
    return bought_on + pd.DateOffset(months=min_holding_months)


def decide(rule: Rule, signals: Signals, day: int, holdings: Sequence[Holding], loss_limit: float) -> Decision:
    """What to do after the close of one day."""
    reasons = {h.column: why_sell(signals, day, h, loss_limit, rule.min_holding_months) for h in holdings}
    sells = {column: reason for column, reason in reasons.items() if reason}
    held = {holding.column for holding in holdings}
    room = rule.max_positions - len(held) + len(sells)
    candidates = [c for c in np.flatnonzero(signals.buy[day] & ~np.isnan(signals.rank[day])) if c not in held]
    candidates.sort(key=lambda c: (-signals.rank[day, c], c))
    return Decision(sells, [int(c) for c in candidates[:room]])
