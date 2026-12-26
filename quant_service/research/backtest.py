"""Runs a rule over the stored history."""
import sqlite3
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import date

import numpy as np
import pandas as pd

from quant_service.config import BacktestSettings, Config
from quant_service.data_view import DataView, Panel
from quant_service.db.queries import last_good_day
from quant_service.research import metrics
from quant_service.research.periods import NotEnoughData, research_end
from quant_service.research.simulate import Result, simulate
from quant_service.rules.engine import Signals, evaluate
from quant_service.rules.factors import FactorData
from quant_service.rules.spec import Rule


@dataclass
class Backtest:
    rule: Rule
    params: dict[str, float]
    values: pd.DataFrame  # Columns: rule, index, invested
    trades: pd.DataFrame
    summary: dict
    warnings: list[str]


class History:
    """Everything a simulation needs."""

    def __init__(self, panel: Panel, reports: pd.DataFrame, index_open: pd.Series, index_total: pd.Series,
                 settings: BacktestSettings, delisted: dict[int, str], symbols: dict[int, str], is_sample: bool = False,
                 price_issues: int = 0):
        self.panel, self.data, self.index_total = panel, FactorData(panel, reports), index_total
        self.index_open, self.price_issues = index_open, price_issues
        self.settings, self.delisted, self.symbols, self.is_sample = settings, delisted, symbols, is_sample

    @classmethod
    def load(cls, conn: sqlite3.Connection, config: Config, as_of: date, also: Iterable[int] = ()) -> "History":
        """Market data as it was known on `as_of`, for every stock that was ever allowed. `also` adds other stocks."""
        view = DataView(conn, as_of)
        panel = view.panel(view.ever_allowed() | set(also))
        index = view.panel([view.index_fund(config.benchmark)])
        index_total = pd.Series(index.total_return[:, 0], index=panel.days, dtype=float).ffill()
        index_open = pd.Series(index.open_with_dividends[:, 0], index=panel.days, dtype=float).fillna(index_total)
        return cls(panel, view.fundamentals(panel.ids, "last_12m"), index_open, index_total, config.backtest,
                   view.delisted(), view.symbols(), config.mode == "sample", view.price_issues(panel.ids))

    def first_row(self, rule: Rule) -> int:
        """The first day on which the rule could decide anything."""
        usable = np.flatnonzero(np.isfinite(self.data.get(rule.rank_by)).any(axis=1))
        if len(usable) < 2 + metrics.HORIZONS["3 months"]:
            raise NotEnoughData("Not enough price history yet for this rule's factors")
        return int(usable[0]) + rule.confirm_days - 1

    def row(self, day: pd.Timestamp) -> int:
        return int(self.panel.days.searchsorted(day))

    def simulate(self, rule: Rule, signals: Signals, start: int, end: int | None = None) -> Result:
        return simulate(rule, self.panel, signals, self.settings, start, self.delisted, end)

    def index_values(self, result: Result) -> pd.Series:
        """The same money in the index fund."""
        prices = self.index_total.loc[result.values.index]
        return prices / prices.iloc[0] * self.settings.starting_cash_usd

    def describe(self, rule: Rule, params: dict[str, float], result: Result) -> Backtest:
        index_values, panel = self.index_values(result), self.panel
        trades = result.trades.sort_values("opened_on", ignore_index=True)
        summary = metrics.summarize(result.values, index_values, result.invested, trades)
        summary["after_buying"] = metrics.after_buying(trades, panel, self.delisted, self.index_open.to_numpy(),
                                                       self.index_total.to_numpy(), self.settings)
        summary["settings"] = asdict(self.settings)
        trades.insert(0, "symbol", trades.pop("instrument_id").map(self.symbols))
        values = pd.DataFrame({"rule": result.values, "index": index_values, "invested": result.invested})
        return Backtest(rule, params, values, trades, summary, self._warnings(summary))

    def _warnings(self, summary: dict) -> list[str]:
        warnings = []
        if self.is_sample:
            warnings.append(f"This uses the free sample: {len(self.panel.ids)} large companies that all survived. The result "
                            "says nothing about whether the rule works. It only shows that the test runs.")
        years = (date.fromisoformat(summary["end"]) - date.fromisoformat(summary["start"])).days / 365.25
        if years < 10:
            warnings.append(f"Only {years:.1f} years were tested. At least 10 are needed to see good and bad markets.")
        if summary["average_invested"] < 0.5:
            warnings.append(f"On average only {summary['average_invested']:.0%} of the money was invested, "
                            "because few stocks qualified.")
        if summary["closed_trades"] < 100:
            warnings.append(f"Only {summary['closed_trades']} trades were closed. The design asks for at least 100.")
        if self.price_issues:
            warnings.append(f"{self.price_issues} daily prices looked wrong, so no decision used them. "
                            "The status page lists the newest ones.")
        return warnings


def run_backtest(conn: sqlite3.Connection, config: Config, rule: Rule, params: dict[str, float] | None = None,
                 as_of: date | None = None) -> Backtest:
    """One run with fixed parameter values over the history up to `as_of`.

    With the paid data it always ends before the reserved years. Only the final test may use those.
    """
    params, newest = params or rule.defaults(), last_day(conn, config.mode)
    until = min(as_of or newest, newest)
    if config.mode == "full":
        until = min(until, research_end(newest, config.training["full"]))
    history = History.load(conn, config, until)
    start = history.first_row(rule)
    return history.describe(rule, params, history.simulate(rule, evaluate(rule, params, history.data), start))


def last_day(conn: sqlite3.Connection, mode: str) -> date:
    last = last_good_day(conn, mode)
    if last is None:
        raise NotEnoughData("No market data yet. Run: quant update")
    return date.fromisoformat(last)
