"""The model portfolio of a version: a simulated account that follows its rule exactly, one day at a time.

It uses the backtest's own account, so both make the same trades.
"""
import sqlite3
from dataclasses import dataclass

import numpy as np
import pandas as pd

from quant_service.research.backtest import History
from quant_service.research.simulate import Account, Position
from quant_service.rules.engine import Decision, Holding, SellReason, Signals
from quant_service.rules.spec import Rule


def advance(conn: sqlite3.Connection, version_id: int, rule: Rule, history: History, signals: Signals) -> Decision:
    """Trade at the open of the newest day, value the account at its close, and decide for tomorrow.

    Runs inside the caller's transaction. The first call opens the account.
    """
    panel, row = history.panel, len(history.panel.days) - 1
    day = _iso(panel.days[row])
    before = conn.execute("SELECT * FROM model_values WHERE version_id = ? ORDER BY date DESC LIMIT 1", (version_id,)).fetchone()
    cash = before["cash"] if before else history.settings.starting_cash_usd
    account = Account(rule, panel, signals, history.settings, history.delisted, cash)
    if before:
        account.resume(row, *_load(conn, version_id, history))
        for closed in account.trade_at_open(row):
            conn.execute("UPDATE model_positions SET closed_on = ?, proceeds = ?, close_reason = ? "
                         "WHERE version_id = ? AND instrument_id = ? AND closed_on IS NULL",
                         (day, closed.proceeds, closed.reason, version_id, int(panel.ids[closed.position.holding.column])))
        conn.executemany(
            "INSERT INTO model_positions (version_id, instrument_id, opened_on, open_price, shares, cost) VALUES (?, ?, ?, ?, ?, ?)",
            [(version_id, int(panel.ids[column]), day, float(panel.open_with_dividends[row, column]), position.units, position.cost)
             for column, position in account.positions.items() if position.holding.opened_on == panel.days[row]])
    value, _ = account.value_at_close(row)
    decision = account.decide(row)
    conn.execute("INSERT INTO model_values VALUES (?, ?, ?, ?, ?)",
                 (version_id, day, value, account.cash, _index_value(conn, version_id, history, row)))
    conn.executemany("UPDATE model_positions SET sell_reason = ? WHERE version_id = ? AND instrument_id = ? AND closed_on IS NULL",
                     [(position.sell_reason, version_id, int(panel.ids[column])) for column, position in account.positions.items()])
    conn.execute("DELETE FROM model_buys WHERE version_id = ?", (version_id,))
    conn.executemany("INSERT INTO model_buys VALUES (?, ?, ?)",
                     [(version_id, place, int(panel.ids[column])) for place, column in enumerate(account.buys)])
    return decision


def _load(conn: sqlite3.Connection, version_id: int, history: History) -> tuple[dict[int, Position], list[int]]:
    """Saved shares and prices are from the day of purchase. Splits and dividends since then change their scale."""
    panel = history.panel
    column_of = {int(instrument_id): column for column, instrument_id in enumerate(panel.ids)}
    positions = {}
    for saved in conn.execute("SELECT * FROM model_positions WHERE version_id = ? AND closed_on IS NULL ORDER BY id", (version_id,)):
        column, opened_on = column_of[saved["instrument_id"]], pd.Timestamp(saved["opened_on"])
        row = history.row(opened_on)
        # Normally the opening price of that day. If the provider removed it since, the next price it does have.
        bought_at = panel.open_with_dividends[row, column]
        price = panel.open[row, column]
        if not np.isfinite(bought_at):
            row += int(np.flatnonzero(np.isfinite(panel.total_return[row:, column]))[0])
            bought_at, price = panel.total_return[row, column], panel.close[row, column]
        units = saved["shares"] * saved["open_price"] / float(bought_at)
        reason = SellReason(saved["sell_reason"]) if saved["sell_reason"] else None
        positions[column] = Position(Holding(column, opened_on, float(price)), units, saved["cost"], reason)
    buys = [column_of[row["instrument_id"]]
            for row in conn.execute("SELECT instrument_id FROM model_buys WHERE version_id = ? ORDER BY place", (version_id,))]
    return positions, buys


def _index_value(conn: sqlite3.Connection, version_id: int, history: History, row: int) -> float:
    """The same money in the index fund since the account was opened."""
    first = conn.execute("SELECT MIN(date) FROM model_values WHERE version_id = ?", (version_id,)).fetchone()[0]
    start = history.row(pd.Timestamp(first)) if first else row
    return float(history.settings.starting_cash_usd * history.index_total.iloc[row] / history.index_total.iloc[start])


@dataclass(frozen=True)
class Performance:
    values: pd.DataFrame  # By day: value, cash, index_value
    positions: list[dict]

    @property
    def held(self) -> list[int]:
        return [p["instrument_id"] for p in self.positions if p["closed_on"] is None]


def performance(conn: sqlite3.Connection, version_id: int) -> Performance | None:
    """How the model portfolio has done. None before its first day."""
    values = pd.read_sql_query("SELECT date, value, cash, index_value FROM model_values WHERE version_id = ? ORDER BY date",
                               conn, params=[version_id], parse_dates=["date"], index_col="date")
    if values.empty:
        return None
    positions = conn.execute("SELECT p.*, i.symbol FROM model_positions p JOIN instruments i ON i.id = p.instrument_id "
                             "WHERE version_id = ? ORDER BY p.closed_on IS NOT NULL, p.opened_on DESC, p.id", (version_id,))
    return Performance(values, [dict(p) for p in positions])


def _iso(day: pd.Timestamp) -> str:
    return day.date().isoformat()
