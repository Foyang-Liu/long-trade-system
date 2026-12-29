"""What your holdings are worth, in US dollars."""
import sqlite3
from dataclasses import dataclass
from datetime import date

import pandas as pd

from quant_service.data_view import DataView
from quant_service.portfolio.trades import books
from quant_service.registry import store
from quant_service.rules.engine import earliest_sale
from quant_service.rules.spec import MIN_HOLDING_MONTHS, Rule


@dataclass(frozen=True)
class ValuedStock:
    instrument_id: int
    symbol: str
    shares: float
    average_price: float
    cost: float
    opened_on: str
    price: float | None        # None: no price in the last two weeks.
    price_date: str | None
    value: float | None
    gain: float | None         # Dollars, without dividends.
    strategy: str | None
    earliest_normal_sell: str


@dataclass(frozen=True)
class Portfolio:
    stocks: list[ValuedStock]
    value: float | None        # None if the value of a holding is not known.
    cost: float
    gain: float | None
    realized_gain: float


def portfolio(conn: sqlite3.Connection, as_of: date) -> Portfolio:
    """Holdings with the newest closing price known on `as_of`."""
    account = books(conn, as_of)
    view = DataView(conn, as_of)
    prices = view.prices([stock.instrument_id for stock in account.owned], 10)
    newest = {int(row.instrument_id): row for row in prices.groupby("instrument_id").tail(1).itertuples()}
    symbols = view.symbols()
    stocks = []
    for owned in account.owned:
        last = newest.get(owned.instrument_id)
        value = float(last.close) * owned.shares if last else None
        version = store.get_version(conn, owned.version_id) if owned.version_id else None
        months = Rule.model_validate_json(version["rule"]).min_holding_months if version else MIN_HOLDING_MONTHS
        stocks.append(ValuedStock(
            instrument_id=owned.instrument_id, symbol=symbols[owned.instrument_id], shares=owned.shares,
            average_price=owned.average_price, cost=owned.cost,
            opened_on=owned.opened_on.isoformat(), price=float(last.close) if last else None,
            price_date=last.date if last else None,
            value=value, gain=value - owned.cost if value is not None else None,
            strategy=f"{version['strategy_id']} version {version['version']}" if version else None,
            earliest_normal_sell=earliest_sale(pd.Timestamp(owned.opened_on), months).date().isoformat()))
    known = [stock.value for stock in stocks if stock.value is not None]
    total, cost = sum(known) if len(known) == len(stocks) else None, sum(stock.cost for stock in stocks)
    return Portfolio(stocks, total, cost, total - cost if total is not None else None, account.realized_gain)
