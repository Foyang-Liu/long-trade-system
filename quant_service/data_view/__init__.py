"""Answers "what was known on this date?". The only way other modules may read market data."""
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from functools import cached_property

import numpy as np
import pandas as pd

from quant_service.db.queries import SOUND_PRICE, days_with_prices


@dataclass(frozen=True)
class Panel:
    """Price history of many stocks as tables: one row per trading day, one column per stock."""
    days: pd.DatetimeIndex
    ids: np.ndarray
    open: np.ndarray
    close: np.ndarray
    total_return: np.ndarray  # Closing price that also includes dividends.
    member: np.ndarray        # True where the stock could be chosen that day.
    suspect: np.ndarray       # True where the price made a big move that nothing explains. No decision may use it.

    @cached_property
    def open_with_dividends(self) -> np.ndarray:
        """Opening price on the same scale as total_return."""
        with np.errstate(divide="ignore", invalid="ignore"):
            return np.where((self.open > 0) & (self.close > 0), self.open * self.total_return / self.close, np.nan)

    @cached_property
    def last_traded(self) -> np.ndarray:
        """For each stock, the row of its last price. -1 means none."""
        traded = np.isfinite(self.total_return)
        return np.where(traded.any(axis=0), len(traded) - 1 - np.argmax(traded[::-1], axis=0), -1)


class DataView:
    """Market data exactly as it looked after the close on `as_of`.

    Sharadar adjusts old prices, share counts and earnings per share whenever a stock splits later.
    A reader in the past could not have seen those adjustments, so this class undoes every one that
    happened after `as_of`.
    """

    def __init__(self, conn: sqlite3.Connection, as_of: date, market: str = "US"):
        self._conn, self._as_of, self._market = conn, as_of.isoformat(), market

    def universe(self) -> list[int]:
        """Stocks that a strategy could choose from at that time."""
        rows = self._conn.execute("SELECT instrument_id FROM universe_members WHERE market = ? AND month = ?",
                                  (self._market, self._as_of[:7]))
        return [row[0] for row in rows]

    def ever_allowed(self) -> set[int]:
        """Every stock that a strategy could choose from at some time until then."""
        return {row[0] for row in self._conn.execute(
            "SELECT DISTINCT instrument_id FROM universe_members WHERE market = ? AND month <= ?", (self._market, self._as_of[:7]))}

    def prices(self, instrument_ids: Iterable[int], lookback_days: int) -> pd.DataFrame:
        """Daily prices for the last `lookback_days` trading days, oldest first."""
        start = self._conn.execute(
            "SELECT MIN(date) FROM (SELECT date FROM trading_days WHERE market = ? AND date <= ? "
            "ORDER BY date DESC LIMIT ?)", (self._market, self._as_of, lookback_days)).fetchone()[0]
        frame = self._query(
            f"""SELECT instrument_id, date, open, high, low, close, volume, close_with_dividends, close_as_traded
               FROM daily_prices WHERE date BETWEEN ? AND ? AND instrument_id IN ({{ids}}) AND {SOUND_PRICE}
               ORDER BY instrument_id, date""", [start or self._as_of, self._as_of], instrument_ids)
        last = frame.groupby("instrument_id")[["close", "close_with_dividends", "close_as_traded"]].transform("last")
        splits, dividends = _undo(last["close"], last["close_with_dividends"], last["close_as_traded"])
        for column in ("open", "high", "low", "close"):
            frame[column] *= splits
        frame["volume"] /= splits
        frame["close_with_dividends"] *= dividends
        return frame.drop(columns="close_as_traded")

    def fundamentals(self, instrument_ids: Iterable[int], period_type: str = "quarter") -> pd.DataFrame:
        """Financial reports that were already public, oldest first."""
        frame = self._query(
            f"""SELECT f.*, (SELECT p.close_as_traded / p.close FROM daily_prices p
                            WHERE p.instrument_id = f.instrument_id AND p.date <= ? AND {SOUND_PRICE}
                            ORDER BY p.date DESC LIMIT 1) AS splits
               FROM fundamentals f WHERE f.known_at <= ? AND f.period_type = ? AND f.instrument_id IN ({{ids}})
               ORDER BY f.instrument_id, f.period_end, f.known_at""",
            [self._as_of, self._as_of, period_type], instrument_ids)
        frame["eps"] *= frame["splits"]
        frame["shares_outstanding"] /= frame["splits"]
        return frame.drop(columns="splits")

    def panel(self, instrument_ids: Iterable[int] | None = None) -> Panel:
        """The whole price history up to `as_of`. By default, of every stock that was ever allowed."""
        months = pd.read_sql_query("SELECT month, instrument_id FROM universe_members WHERE market = ? AND month <= ?",
                                   self._conn, params=[self._market, self._as_of[:7]])
        ids = np.array(sorted(months.instrument_id.unique() if instrument_ids is None else instrument_ids), dtype=int)
        days = days_with_prices(self._conn, self._market, self._as_of)
        row_of = {day: row for row, day in enumerate(days)}
        opens, closes, returns = (np.full((len(days), len(ids)), np.nan, dtype="float32") for _ in range(3))
        for column, instrument_id in enumerate(ids):
            rows = [row for row in self._conn.execute(
                "SELECT date, open, close, close_with_dividends, close_as_traded FROM daily_prices "
                f"WHERE instrument_id = ? AND date <= ? AND {SOUND_PRICE} ORDER BY date", (int(instrument_id), self._as_of))
                if row[0] in row_of]
            if not rows:
                continue
            where = [row_of[row[0]] for row in rows]
            values = np.array([row[1:4] for row in rows], dtype=float)
            splits, dividends = _undo(*rows[-1][2:])
            opens[where, column], closes[where, column] = values[:, 0] * splits, values[:, 1] * splits
            returns[where, column] = values[:, 2] * dividends
        allowed = pd.crosstab(months.month, months.instrument_id).astype(bool)
        member = allowed.reindex(index=[day[:7] for day in days], columns=ids, fill_value=False).to_numpy(dtype=bool)
        return Panel(pd.DatetimeIndex(days), ids, opens, closes, returns, member,
                     self._suspect(row_of, ids))

    def splits(self) -> dict[int, list[tuple[str, float]]]:
        """For each stock, the date and ratio of every split so far, oldest first. 4 means four shares for one."""
        found: dict[int, list[tuple[str, float]]] = {}
        for instrument_id, day, ratio in self._conn.execute(
                "SELECT instrument_id, ex_date, value FROM corporate_actions WHERE kind = 'split' AND value > 0 AND ex_date <= ? "
                "ORDER BY ex_date", (self._as_of,)):
            found.setdefault(instrument_id, []).append((day, ratio))
        return found

    def delisted(self) -> dict[int, str]:
        """Reason for every stock that has been delisted since. For settling pretend trades only, never for decisions."""
        return dict(self._conn.execute("SELECT id, delist_reason FROM instruments WHERE delisted_on <= ?", (self._as_of,)))

    def index_fund(self, symbol: str) -> int:
        return self._conn.execute("SELECT id FROM instruments WHERE kind = 'index_fund' AND symbol = ?", (symbol,)).fetchone()[0]

    def symbols(self) -> dict[int, str]:
        return dict(self._conn.execute("SELECT id, symbol FROM instruments"))

    def price_issues(self, instrument_ids: Iterable[int]) -> int:
        """How many days of these stocks have a price that was not trusted."""
        ids = {int(i) for i in instrument_ids}
        return sum(row[0] in ids for row in self._conn.execute(
            "SELECT instrument_id FROM data_issues WHERE resolved_at IS NULL AND check_name IN ('bad_price', 'big_move') "
            "AND date <= ?", (self._as_of,)))

    def _suspect(self, row_of: dict[str, int], ids: np.ndarray) -> np.ndarray:
        result, column_of = np.zeros((len(row_of), len(ids)), dtype=bool), {int(i): column for column, i in enumerate(ids)}
        for instrument_id, day in self._conn.execute(
                "SELECT instrument_id, date FROM data_issues WHERE resolved_at IS NULL AND check_name = 'big_move'"):
            if instrument_id in column_of and day in row_of:
                result[row_of[day], column_of[instrument_id]] = True
        return result

    def _query(self, sql: str, params: list, instrument_ids: Iterable[int]) -> pd.DataFrame:
        ids = ", ".join(str(int(i)) for i in instrument_ids) or "NULL"
        frame = pd.read_sql_query(sql.format(ids=ids), self._conn, params=params)
        text = {"instrument_id", "date", "period_end", "period_type", "known_at"}
        numbers = [column for column in frame.columns if column not in text]
        return frame.astype(dict.fromkeys(numbers, "float64"))


def _undo(close, with_dividends, as_traded):
    """From a stock's last known day: what to multiply older prices by, to undo later splits and dividends."""
    return as_traded / close, as_traded / with_dividends
