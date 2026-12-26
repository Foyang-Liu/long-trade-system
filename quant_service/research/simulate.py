"""Plays a rule through history, day by day, with a pretend account."""
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

import numpy as np
import pandas as pd

from quant_service.config import BacktestSettings
from quant_service.data_view import Panel
from quant_service.rules.engine import Decision, Holding, SellReason, Signals, decide
from quant_service.rules.spec import Rule


@dataclass
class Position:
    holding: Holding
    units: float      # Counted in total-return prices, so dividends are reinvested.
    cost: float
    sell_reason: SellReason | None = None


@dataclass(frozen=True)
class Closed:
    """A position that was sold, or settled because the stock was delisted."""
    position: Position
    row: int
    proceeds: float
    reason: SellReason


class Account:
    """A pretend account that follows a rule. For each day: `trade_at_open`, `value_at_close`, then `decide`.

    `delisted` gives the reason for each delisted stock. Shares of a failed company become worthless.
    The account uses it only to settle a holding, never to decide.
    """

    def __init__(self, rule: Rule, panel: Panel, signals: Signals, settings: BacktestSettings,
                 delisted: Mapping[int, str], cash: float):
        self.cash = cash
        self.positions: dict[int, Position] = {}
        self.buys: list[int] = []
        self._rule, self._panel, self._signals, self._settings, self._delisted = rule, panel, signals, settings, delisted
        self._last_price = np.full(len(panel.ids), np.nan)

    def resume(self, row: int, positions: dict[int, Position], buys: list[int]) -> None:
        """Continue an account that was saved after the day before `row`."""
        self.positions, self.buys = positions, buys
        for column in positions:
            prices = self._panel.total_return[:row, column]
            self._last_price[column] = prices[np.isfinite(prices)][-1]

    def trade_at_open(self, row: int) -> list[Closed]:
        """Settle delisted stocks, then sell, then buy."""
        panel, settings, opening = self._panel, self._settings, self._panel.open_with_dividends[row]
        closed = []
        for column, position in list(self.positions.items()):
            if row > panel.last_traded[column] and panel.ids[column] in self._delisted:
                failed = self._delisted[panel.ids[column]] == "failed"
                proceeds, reason = 0.0 if failed else position.units * self._last_price[column], SellReason.DELISTED
            elif position.sell_reason and np.isfinite(opening[column]):
                proceeds, reason = settings.sold(position.units, float(opening[column])), position.sell_reason
            else:
                continue
            self.cash += proceeds
            closed.append(Closed(self.positions.pop(column), row, proceeds, reason))
        account = self.cash + self._in_stocks()
        for column in self.buys:
            price = float(opening[column])
            target = account / self._rule.max_positions
            budget = min(target, self.cash)
            if len(self.positions) >= self._rule.max_positions or not np.isfinite(price) or budget < target / 2:
                continue
            holding = Holding(column, panel.days[row], float(panel.open[row, column]))
            self.positions[column] = Position(holding, settings.bought(budget, price), budget)
            self.cash -= budget
        self.buys = []
        return closed

    def value_at_close(self, row: int) -> tuple[float, float]:
        """The value of the whole account, and of the stocks in it."""
        total = self._panel.total_return[row]
        traded = np.isfinite(total)
        self._last_price[traded] = total[traded]
        in_stocks = self._in_stocks()
        return self.cash + in_stocks, in_stocks

    def decide(self, row: int) -> Decision:
        """Decide what to trade at the next opening price, and remember it."""
        decision = decide(self._rule, self._signals, row, [p.holding for p in self.positions.values()], self._settings.loss_limit)
        for column, reason in decision.sells.items():
            self.positions[column].sell_reason = self.positions[column].sell_reason or reason
        self.buys = decision.buys
        return decision

    def worth(self, column: int) -> float:
        return self.positions[column].units * self._last_price[column]

    def _in_stocks(self) -> float:
        return sum(self.worth(column) for column in self.positions)


@dataclass
class Result:
    values: pd.Series             # Account value after each close.
    invested: pd.Series           # Share of the account in stocks.
    trades: pd.DataFrame


TRADE_COLUMNS = ["instrument_id", "opened_on", "closed_on", "cost", "proceeds", "profit", "reason"]


def simulate(rule: Rule, panel: Panel, signals: Signals, settings: BacktestSettings, start: int,
             delisted: Mapping[int, str] = MappingProxyType({}), end: int | None = None) -> Result:
    """Decide after each close from day `start` up to `end`, and trade at the next opening price."""
    end = len(panel.days) if end is None else end
    account = Account(rule, panel, signals, settings, delisted, settings.starting_cash_usd)
    values, invested, trades = [], [], []

    def add(position: Position, closed_on: pd.Timestamp, proceeds: float, reason: SellReason) -> None:
        trades.append((panel.ids[position.holding.column], position.holding.opened_on, closed_on, position.cost, proceeds,
                       proceeds / position.cost - 1, reason))

    for row in range(start, end):
        for closed in account.trade_at_open(row):
            add(closed.position, panel.days[row], closed.proceeds, closed.reason)
        value, in_stocks = account.value_at_close(row)
        values.append(value)
        invested.append(in_stocks / value)
        account.decide(row)

    for column, position in account.positions.items():
        add(position, pd.NaT, account.worth(column), SellReason.STILL_HELD)
    days = panel.days[start:end]
    return Result(pd.Series(values, index=days), pd.Series(invested, index=days),
                  pd.DataFrame(trades, columns=TRADE_COLUMNS))
