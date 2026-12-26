"""Numbers that describe how a simulated account did."""
from collections.abc import Mapping

import numpy as np
import pandas as pd

from quant_service.config import BacktestSettings
from quant_service.data_view import Panel
from quant_service.rules.engine import SellReason

HORIZONS = {"3 months": 63, "6 months": 126, "12 months": 252}  # Trading days


SHORT_PERIOD_DAYS = 350  # A yearly rate for less than this would exaggerate a small gain or loss.


def returns(values: pd.Series, index_values: pd.Series) -> dict:
    return {
        "yearly_return": yearly_return(values),
        "index_yearly_return": yearly_return(index_values),
        "total_return": float(values.iloc[-1] / values.iloc[0] - 1),
        "index_total_return": float(index_values.iloc[-1] / index_values.iloc[0] - 1),
        "is_short": (values.index[-1] - values.index[0]).days < SHORT_PERIOD_DAYS,
    }


def shown_returns(result: dict) -> tuple[float, float]:
    """The rule's and the index fund's return: per year, or simply over the whole period if that is short."""
    kind = "total_return" if result["is_short"] else "yearly_return"
    return result[kind], result[f"index_{kind}"]


def yearly_return(values: pd.Series) -> float:
    years = (values.index[-1] - values.index[0]).days / 365.25
    return float((values.iloc[-1] / values.iloc[0]) ** (1 / years) - 1)


def worst_fall(values: pd.Series) -> float:
    return float((values / values.cummax() - 1).min())


def yearly_table(values: pd.Series, index_values: pd.Series) -> pd.DataFrame:
    """Return per calendar year. The first and last year may be incomplete."""
    def by_year(series: pd.Series) -> pd.Series:
        ends = series.groupby(series.index.year).last()
        return ends / ends.shift(fill_value=series.iloc[0]) - 1
    return pd.DataFrame({"rule": by_year(values), "index": by_year(index_values)})


def share_of_years_ahead(values: pd.Series, index_values: pd.Series, days: int = 252) -> float | None:
    """Of all 12-month periods, how many did the rule win?"""
    ahead = values.pct_change(days) - index_values.pct_change(days)
    return float((ahead.dropna() > 0).mean()) if ahead.notna().any() else None


def monthly_excess(values: pd.Series, index_values: pd.Series) -> pd.Series:
    """Return above the index fund in each month. The first and last month may be incomplete."""
    def by_month(series: pd.Series) -> pd.Series:
        ends = series.groupby(series.index.to_period("M")).last()
        return ends / ends.shift(fill_value=series.iloc[0]) - 1
    return by_month(values) - by_month(index_values)


def steadiness(excess: pd.Series) -> float | None:
    """Average monthly return above the index, divided by how much it varies. Higher is better."""
    spread = excess.std() if len(excess) > 2 else 0
    return float(excess.mean() / spread) if spread > 0 else None


def after_buying(trades: pd.DataFrame, panel: Panel, delisted: Mapping[int, str], index_open: np.ndarray,
                 index_close: np.ndarray, settings: BacktestSettings) -> dict[str, dict]:
    """Average gain a fixed time after each purchase, whether or not the stock was still held.

    From the opening price that was paid, after the costs of buying and selling. A failed company is worth nothing.
    The index fund is measured over the same time, without costs.
    """
    rows = panel.days.get_indexer(trades.opened_on)
    columns = np.searchsorted(panel.ids, trades.instrument_id)
    closes = pd.DataFrame(panel.total_return, dtype=float).ffill().to_numpy()

    def gain(row: int, column: int, cost: float, end: int) -> float:
        units = settings.bought(cost, float(panel.open_with_dividends[row, column]))
        reason = delisted.get(int(panel.ids[column])) if end > panel.last_traded[column] else None
        if reason is None:
            return settings.sold(units, closes[end, column]) / cost - 1
        return (0 if reason == "failed" else units * closes[end, column]) / cost - 1

    result = {}
    for name, length in HORIZONS.items():
        done = [(row, column, cost) for row, column, cost in zip(rows, columns, trades.cost, strict=True)
                if row + length < len(panel.days)]
        result[name] = {
            "trades": len(done),
            "stock": float(np.mean([gain(row, column, cost, row + length) for row, column, cost in done])) if done else None,
            "index": float(np.mean([index_close[row + length] / index_open[row] - 1 for row, _, _ in done])) if done else None}
    return result


def summarize(values: pd.Series, index_values: pd.Series, invested: pd.Series, trades: pd.DataFrame) -> dict:
    closed = trades[trades.reason != SellReason.STILL_HELD]
    held = (closed.closed_on - closed.opened_on).dt.days
    return {
        "start": values.index[0].date().isoformat(),
        "end": values.index[-1].date().isoformat(),
        **returns(values, index_values),
        "worst_fall": worst_fall(values),
        "index_worst_fall": worst_fall(index_values),
        "share_of_12_month_periods_ahead": share_of_years_ahead(values, index_values),
        "average_invested": float(invested.mean()),
        "trades": len(trades),
        "closed_trades": len(closed),
        "profitable_closed_trades": float((closed.profit > 0).mean()) if len(closed) else None,
        "average_days_held": float(held.mean()) if len(closed) else None,
        "reasons_to_sell": closed.reason.value_counts().to_dict(),
    }
