"""Plays a rule through history, day by day, with a pretend account."""
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

import numpy as np
import pandas as pd

from quant_service.config import BacktestSettings
from quant_service.data_view import Panel
from quant_service.rules.engine import Holding, SellReason, Signals, decide
from quant_service.rules.spec import Rule


@dataclass
class _Position:
    holding: Holding
    units: float      # Counted in total-return prices, so dividends are reinvested.
    cost: float
    sell_reason: SellReason | None = None


@dataclass
class Result:
    values: pd.Series             # Account value after each close.
    invested: pd.Series           # Share of the account in stocks.
    trades: pd.DataFrame


TRADE_COLUMNS = ["instrument_id", "opened_on", "closed_on", "cost", "proceeds", "profit", "reason"]


def simulate(rule: Rule, panel: Panel, signals: Signals, settings: BacktestSettings, start: int,
             delisted: Mapping[int, str] = MappingProxyType({}), end: int | None = None) -> Result:
    """Decide after each close from day `start` up to `end`, and trade at the next opening price.

    `delisted` gives the reason for each delisted stock. Shares of a failed company become worthless.
    The simulation uses it only to settle a holding, never to decide.
    """
    total, open_total, last_row = panel.total_return, panel.open_with_dividends, panel.last_traded
    end = len(panel.days) if end is None else end
    last_price = np.full(total.shape[1], np.nan)

    cash = settings.starting_cash_usd
    positions: dict[int, _Position] = {}
    buys: list[int] = []
    values, invested, trades = [], [], []

    def close_position(column: int, row: int, proceeds: float, reason: SellReason) -> None:
        nonlocal cash
        position = positions.pop(column)
        cash += proceeds
        trades.append((panel.ids[column], position.holding.opened_on, panel.days[row], position.cost, proceeds,
                       proceeds / position.cost - 1, reason))

    for row in range(start, end):
        # 1. At the open: settle delisted stocks, then sell, then buy.
        for column, position in list(positions.items()):
            if row > last_row[column] and panel.ids[column] in delisted:
                worth = 0.0 if delisted[panel.ids[column]] == "failed" else position.units * last_price[column]
                close_position(column, row, worth, SellReason.DELISTED)
            elif position.sell_reason and np.isfinite(open_total[row, column]):
                close_position(column, row, settings.sold(position.units, float(open_total[row, column])), position.sell_reason)
        account = cash + sum(p.units * last_price[c] for c, p in positions.items())
        for column in buys:
            price = float(open_total[row, column])
            target = account / rule.max_positions
            budget = min(target, cash)
            if len(positions) >= rule.max_positions or not np.isfinite(price) or budget < target / 2:
                continue
            holding = Holding(column, panel.days[row], float(panel.open[row, column]))
            positions[column] = _Position(holding, settings.bought(budget, price), budget)
            cash -= budget

        # 2. At the close: value the account and decide for tomorrow.
        traded = np.isfinite(total[row])
        last_price[traded] = total[row, traded]
        in_stocks = sum(p.units * last_price[c] for c, p in positions.items())
        values.append(cash + in_stocks)
        invested.append(in_stocks / (cash + in_stocks))
        decision = decide(rule, signals, row, [p.holding for p in positions.values()], settings.loss_limit)
        for column, reason in decision.sells.items():
            positions[column].sell_reason = positions[column].sell_reason or reason
        buys = decision.buys

    for column, position in positions.items():
        worth = position.units * last_price[column]
        trades.append((panel.ids[column], position.holding.opened_on, pd.NaT, position.cost, worth,
                       worth / position.cost - 1, SellReason.STILL_HELD))
    days = panel.days[start:end]
    return Result(pd.Series(values, index=days), pd.Series(invested, index=days),
                  pd.DataFrame(trades, columns=TRADE_COLUMNS))

