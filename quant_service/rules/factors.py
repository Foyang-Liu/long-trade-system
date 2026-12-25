"""Factors: one number per stock per day, using only what was known on that day."""
from collections.abc import Callable
from functools import cached_property

import numpy as np
import pandas as pd

from quant_service.data_view import Panel

YEAR, HALF_YEAR, LONG_AVERAGE = 252, 126, 200  # Trading days
MAX_REPORT_AGE = pd.Timedelta(days=270)  # A company that stopped reporting has no usable numbers.


class FactorData:
    """Calculates factors on request and remembers them."""

    def __init__(self, panel: Panel, reports: pd.DataFrame):
        """`reports` are the last_12m rows of DataView.fundamentals for the same stocks and date."""
        self.panel = panel
        self.reports = _newest_first_known(reports)
        self._cache: dict[str, np.ndarray] = {}

    def get(self, name: str) -> np.ndarray:
        if name not in self._cache:
            if name.endswith("_rank"):
                self._cache[name] = _rank(self.get(name.removesuffix("_rank")), self.panel.member)
            else:
                with np.errstate(divide="ignore", invalid="ignore"):
                    self._cache[name] = np.asarray(FACTORS[name](self), dtype="float32")
        return self._cache[name]

    # Prices

    @cached_property
    def close(self) -> pd.DataFrame:
        return self._trusted(self.panel.close)

    @cached_property
    def total_return(self) -> pd.DataFrame:
        return self._trusted(self.panel.total_return)

    def _trusted(self, prices: np.ndarray) -> pd.DataFrame:
        """A missing or suspect price is replaced by the one before it, for at most 5 days."""
        return pd.DataFrame(np.where(self.panel.suspect, np.nan, prices)).ffill(limit=5)

    def change(self, days: int) -> pd.DataFrame:
        return self.total_return / self.total_return.shift(days) - 1

    # Reports

    @cached_property
    def _row_known(self) -> np.ndarray:
        """For each day and stock, the position of the newest known report. -1 means none."""
        known = np.full(self.panel.close.shape, -1, dtype="int32")
        starts = self.panel.days.searchsorted(self.reports.known_at)
        ends = self.panel.days.searchsorted(self.reports.known_at + MAX_REPORT_AGE)
        columns = np.searchsorted(self.panel.ids, self.reports.instrument_id)
        for row, (start, end, column) in enumerate(zip(starts, ends, columns, strict=True)):
            known[start:, column] = -1
            known[start:end, column] = row
        return known

    def _spread(self, values: np.ndarray) -> np.ndarray:
        """Turn one value per report into one value per day and stock."""
        with_missing = np.append(np.asarray(values, dtype="float32"), np.nan)  # -1 finds the last one.
        return with_missing[self._row_known]

    def report(self, field: str) -> np.ndarray:
        return self._spread(self.reports[field].to_numpy())

    def growth(self, values: pd.Series) -> np.ndarray:
        before = values.to_numpy()[self._year_before]
        before = np.where((self._year_before >= 0) & (before > 0), before, np.nan)
        return self._spread(values.to_numpy() / before - 1)

    @cached_property
    def _year_before(self) -> np.ndarray:
        """For each report, the position of the report about one year earlier. -1 means none."""
        result = np.full(len(self.reports), -1)
        for rows in self.reports.groupby("instrument_id").indices.values():
            ends = self.reports.period_end.to_numpy()[rows]
            for row, end in zip(rows, ends, strict=True):
                gap = (end - ends) / np.timedelta64(1, "D")
                match = np.flatnonzero((gap > 340) & (gap < 390))
                if len(match):
                    result[row] = rows[match[-1]]
        return result

    @cached_property
    def market_value(self) -> np.ndarray:
        value = self.close.to_numpy() * self.report("shares_outstanding")
        return np.where(value > 0, value, np.nan)

    @cached_property
    def collapsed(self) -> np.ndarray:
        """True on the day a report shows a financial collapse that the report before did not."""
        reports = self.reports
        result = np.zeros(self.panel.close.shape, dtype=bool)
        if reports.empty:
            return result
        same = reports.instrument_id.eq(reports.instrument_id.shift())
        equity_lost = (reports.total_equity < 0) & (reports.total_equity.shift() >= 0) & same
        revenue = reports.revenue.to_numpy()
        before = np.where(self._year_before >= 0, revenue[self._year_before], np.nan)
        halved = pd.Series((before > 0) & (revenue < 0.5 * before), index=reports.index)
        newly_halved = halved & ~(halved.shift(fill_value=False) & same)
        bad = reports[equity_lost | newly_halved]
        days = self.panel.days.searchsorted(bad.known_at)
        inside = days < len(self.panel.days)
        result[days[inside], np.searchsorted(self.panel.ids, bad.instrument_id)[inside]] = True
        return result


def _newest_first_known(reports: pd.DataFrame) -> pd.DataFrame:
    """In order of publication, without late reports about older periods."""
    reports = reports.assign(known_at=pd.to_datetime(reports.known_at), period_end=pd.to_datetime(reports.period_end))
    reports = reports.sort_values(["instrument_id", "known_at", "period_end"])
    newest = reports.groupby("instrument_id").period_end.cummax()
    return reports[reports.period_end == newest].reset_index(drop=True)


def _rank(values: np.ndarray, member: np.ndarray) -> np.ndarray:
    """0 for the lowest allowed stock of the day, 1 for the highest.

    A stock that is not allowed gets the place it would have among the allowed ones. It cannot be bought,
    but a holding that left the list must still reach its sell rule.
    """
    frame = pd.DataFrame(np.where(member, values, np.nan))
    count = frame.notna().sum(axis=1)
    ranks = frame.rank(axis=1).sub(1).div((count - 1).where(count > 1), axis=0).to_numpy(dtype="float32", copy=True)
    outside = ~member & np.isfinite(values)
    for day in np.flatnonzero(outside.any(axis=1) & (count.to_numpy() > 1)):
        allowed = np.sort(values[day, member[day] & np.isfinite(values[day])])
        ours = values[day, outside[day]]
        ranks[day, outside[day]] = (np.searchsorted(allowed, ours) + np.searchsorted(allowed, ours, "right")) / 2 / len(allowed)
    return ranks


def _only_positive(values: np.ndarray) -> np.ndarray:
    return np.where(values > 0, values, np.nan)


def _rolling(frame: pd.DataFrame, days: int):
    return frame.rolling(days, min_periods=int(days * 0.9))


FACTORS: dict[str, Callable[[FactorData], np.ndarray | pd.DataFrame]] = {
    # Trend
    "return_6m": lambda d: d.change(HALF_YEAR),
    "return_12m": lambda d: d.change(YEAR),
    "price_vs_avg_200d": lambda d: d.close / _rolling(d.close, LONG_AVERAGE).mean() - 1,
    # Risk
    "volatility_12m": lambda d: _rolling(d.change(1), YEAR).std() * YEAR**0.5,
    "drawdown_from_high_12m": lambda d: d.close / _rolling(d.close, YEAR).max() - 1,
    "debt_to_equity": lambda d: d.report("total_debt") / _only_positive(d.report("total_equity")),
    # Value
    "earnings_yield": lambda d: d.report("net_income") / d.market_value,
    "book_to_price": lambda d: d.report("total_equity") / d.market_value,
    "fcf_yield": lambda d: (d.report("operating_cash_flow") - d.report("capital_spending")) / d.market_value,
    # Growth
    "revenue_growth_1y": lambda d: d.growth(d.reports.revenue),
    "eps_growth_1y": lambda d: d.growth(d.reports.net_income / d.reports.shares_outstanding),
    # Quality
    "return_on_equity": lambda d: d.report("net_income") / _only_positive(d.report("total_equity")),
    "gross_profitability": lambda d: d.report("gross_profit") / _only_positive(d.report("total_assets")),
}
