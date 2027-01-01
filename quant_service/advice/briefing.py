"""The facts that an agent starts from. Percentages and ratios only: no dollar amounts of what you own, and no price
history.

See docs/agents-design.md, sections 3.3 and 8.
"""
import json
import math
import sqlite3
from datetime import date, datetime

import pandas as pd

from quant_service.advice.reviews import reviews_of_stock
from quant_service.calendar import NEW_YORK
from quant_service.data_view import DataView
from quant_service.portfolio.value import portfolio
from quant_service.registry import store
from quant_service.registry.store import ExperimentStatus
from quant_service.rules.factors import FACTORS, FactorData
from quant_service.scanner.model import performance

MONTHS, QUARTERS = 12, 8
SIMILAR_STOCKS, TURNOVER_DAYS = 5, 60
MAX_SECTOR_SHARE = 0.3
FEWEST_STOCKS = 5  # With fewer, almost every sector is above the limit, so it would say nothing.
BACKTEST = ("start", "end", "is_short", "yearly_return", "index_yearly_return", "total_return", "index_total_return",
            "worst_fall", "index_worst_fall", "closed_trades", "profitable_closed_trades")


def signal_briefing(conn: sqlite3.Connection, signal: dict, now: datetime) -> dict:
    """Market data as it was on the signal's date, and your holdings as they are now."""
    instrument_id, today = signal["instrument_id"], now.astimezone(NEW_YORK).date()
    facts = {name: value for name, value in signal["facts"].items() if name != "average_price"}
    keep = ("id", "date", "action", "reason", "is_trial", "expires_on", "status", "earliest_normal_sell")
    return {
        "signal": {**{name: signal[name] for name in keep}, "facts": facts},
        "strategy": _strategy(conn, signal["version_id"]) if signal["version_id"] else None,
        "stock": stock_summary(conn, instrument_id, date.fromisoformat(signal["date"])),
        "similar_stocks": similar_stocks(conn, instrument_id, date.fromisoformat(signal["date"])),
        "holdings": holdings(conn, today),
        "concentration": concentration(conn, instrument_id, today) if signal["action"] == "buy" else None,
        "earlier_reviews": reviews_of_stock(conn, instrument_id),
    }


def stock_summary(conn: sqlite3.Connection, instrument_id: int, as_of: date) -> dict:
    """Factors, the change in each of the last 12 months, and ratios from the last 8 quarters."""
    row = conn.execute("SELECT id, symbol, name, sector, kind, delisted_on, delist_reason FROM instruments "
                       "WHERE id = ?",
                       (instrument_id,)).fetchone()
    stock = dict(row)
    if stock["delisted_on"] and stock["delisted_on"] > as_of.isoformat():
        stock.update(delisted_on=None, delist_reason=None)  # Not known yet on that day.
    view = DataView(conn, as_of)
    data = FactorData(view.panel([instrument_id]), view.fundamentals([instrument_id], "last_12m"))
    has_prices = len(data.panel.days) > 0
    return {
        **stock, "as_of": as_of.isoformat(),
        "factors": {name: _known(data.get(name)[-1, 0]) if has_prices else None for name in FACTORS},
        "monthly_changes": _monthly_changes(data) if has_prices else [],
        "quarters": _quarters(view.fundamentals([instrument_id])),
        "open_data_problems": [dict(issue) for issue in conn.execute(
            "SELECT date, check_name FROM data_issues WHERE instrument_id = ? AND resolved_at IS NULL AND (date IS "
            "NULL OR date <= ?) ORDER BY date DESC LIMIT 20", (instrument_id, as_of.isoformat()))],
    }


def similar_stocks(conn: sqlite3.Connection, instrument_id: int, as_of: date) -> list[dict]:
    """Allowed stocks of the same sector whose trading volume in dollars is closest. An agent may look these up to
    compare."""
    view = DataView(conn, as_of)
    allowed = {*view.universe(), instrument_id}
    sector = conn.execute("SELECT sector FROM instruments WHERE id = ?", (instrument_id,)).fetchone()[0]
    stocks = {row["id"]: dict(row) for row in conn.execute("SELECT id, symbol, name FROM instruments WHERE sector = ?",
                                                           (sector,))
              if row["id"] in allowed}
    prices = view.prices(stocks, TURNOVER_DAYS)
    averages = (prices.close * prices.volume).groupby(prices.instrument_id).mean()
    turnover = {int(i): value for i, value in averages.items() if value > 0}
    own = turnover.pop(instrument_id, None)
    if own is None:
        return []
    return [stocks[i] for i in sorted(turnover, key=lambda i: (abs(math.log(turnover[i] / own)), i))[:SIMILAR_STOCKS]]


def _monthly_changes(data: FactorData) -> list[dict]:
    """With dividends. The newest month may be incomplete."""
    prices = data.total_return[0]
    ends = prices.groupby(data.panel.days.to_period("M")).last()  # The last known price of the month.
    changes = (ends / ends.shift() - 1).iloc[1:].tail(MONTHS)
    return [{"month": str(month), "change": _known(change)} for month, change in changes.items()]


def _quarters(reports: pd.DataFrame) -> list[dict]:
    """Newest first. A corrected report replaces the one before it."""
    if reports.empty:
        return []
    newest = reports.sort_values("known_at").groupby("period_end").tail(1).sort_values("period_end")
    ends = pd.to_datetime(newest.period_end)
    result = []
    for row in newest.itertuples():
        days = (pd.Timestamp(row.period_end) - ends) / pd.Timedelta(days=1)
        year_ago = newest.revenue[(days > 340) & (days < 390)]
        result.append({
            "period_end": row.period_end, "published": row.known_at,
            "revenue_growth_1y": _change(row.revenue, year_ago.iloc[-1]) if len(year_ago) else None,
            "gross_margin": _share(row.gross_profit, row.revenue), "net_margin": _share(row.net_income, row.revenue),
            "debt_to_equity": _share(row.total_debt, row.total_equity)})
    return result[::-1][:QUARTERS]


def holdings(conn: sqlite3.Connection, today: date) -> list[dict]:
    """Shares of the total, never dollars. The share is None if the value of any holding is not known."""
    owned = portfolio(conn, today)
    sectors = dict(conn.execute("SELECT id, sector FROM instruments"))
    return [{"symbol": stock.symbol, "sector": sectors[stock.instrument_id], "share": _share(stock.value, owned.value),
             "held_days": (today - date.fromisoformat(stock.opened_on)).days} for stock in owned.stocks]


def concentration(conn: sqlite3.Connection, instrument_id: int, today: date) -> dict:
    """The sector's share if you bought this stock for as much as your average holding.

    `too_concentrated` is None when that cannot be calculated.
    """
    owned = portfolio(conn, today)
    sectors = dict(conn.execute("SELECT id, sector FROM instruments"))
    sector, count = sectors[instrument_id], len(owned.stocks)
    result = {"sector": sector, "share_after_buying": None, "limit": MAX_SECTOR_SHARE,
              "stocks_after_buying": len({stock.instrument_id for stock in owned.stocks} | {instrument_id}),
              "applies_from_stocks": FEWEST_STOCKS,
              "too_concentrated": None}
    if sector is None or (count and not owned.value):
        return result
    average = owned.value / count if count else 1
    same = sum(stock.value for stock in owned.stocks if sectors[stock.instrument_id] == sector)
    share = (same + average) / ((owned.value or 0) + average)
    return {**result, "share_after_buying": share, "too_concentrated": result["stocks_after_buying"] >= FEWEST_STOCKS
            and share > MAX_SECTOR_SHARE}


def _strategy(conn: sqlite3.Connection, version_id: int) -> dict:
    version = store.get_version(conn, version_id)
    rule = json.loads(version["rule"])
    training = next((json.loads(run["summary"]) for run in store.experiments(conn, version_id)
                     if run["kind"] == "train" and run["status"] == ExperimentStatus.DONE), None)
    return {
        "name": version["strategy_id"], "version": version["version"], "status": version["status"],
        "idea": rule["idea"], "buy_when": rule["buy_when"], "sell_when": rule["sell_when"],
        "min_holding_months": rule["min_holding_months"], "params": json.loads(version["chosen_params"] or "{}"),
        # Only the training years. The final test's figures stay with the owner.
        "backtest": {name: training.get(name) for name in BACKTEST} if training else None,
        "model_portfolio": model_facts(conn, version_id),
    }


def model_facts(conn: sqlite3.Connection, version_id: int) -> dict | None:
    """How the pretend account of a version does since its paper trial began. None if it has none."""
    model = performance(conn, version_id)
    if model is None:
        return None
    values = model.values
    return {"since": values.index[0].date().isoformat(), "stocks": len(model.held),
            "change": _change(values["value"].iloc[-1], values["value"].iloc[0]),
            "index_change": _change(values["index_value"].iloc[-1], values["index_value"].iloc[0])}


def _known(value: float) -> float | None:
    return float(value) if math.isfinite(value) else None


def _share(part: float | None, whole: float | None) -> float | None:
    """None if either is unknown, or if the whole is not above zero."""
    if part is None or whole is None or not whole > 0:
        return None
    return _known(part / whole)


def _change(now: float, before: float) -> float | None:
    share = _share(now, before)
    return None if share is None else share - 1
