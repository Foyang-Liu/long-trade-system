"""Your trades, and the holdings that follow from them. Holdings are always calculated, never stored."""
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict

from quant_service.calendar import NEW_YORK, is_trading_day
from quant_service.data_view import DataView
from quant_service.db.queries import find_instrument
from quant_service.portfolio import PortfolioError
from quant_service.portfolio.journal import record_decision
from quant_service.rules.engine import Side
from quant_service.scanner.signals import get_signal

ALMOST_NOTHING = 1e-6  # Shares. Rounding must not leave a tiny rest after selling everything.


@dataclass(frozen=True)
class OwnedStock:
    instrument_id: int
    opened_on: date         # First purchase since you last held none.
    shares: float           # Today's shares: earlier splits are included.
    average_price: float    # Per share, without fees.
    cost: float             # With fees.
    version_id: int | None  # The strategy version whose signal you followed first.


@dataclass(frozen=True)
class Books:
    owned: list[OwnedStock]
    realized_gain: float  # From everything sold so far, after fees.


class NewTrade(BaseModel):
    """From the API or the signals page."""
    model_config = ConfigDict(extra="forbid")
    symbol: str
    side: Side
    shares: float
    price: float
    fee: float | None = None       # None: the usual broker fee.
    traded_on: date | None = None  # None: today in New York.
    signal_id: int | None = None


def save_trade(conn: sqlite3.Connection, trade: NewTrade, usual_fee: float, now: datetime) -> int:
    return record_trade(conn, trade.symbol, trade.side, trade.shares, trade.price,
                        usual_fee if trade.fee is None else trade.fee,
                        now, trade.traded_on, trade.signal_id)


def record_trade(conn: sqlite3.Connection, symbol: str, side: Side, shares: float, price: float, fees: float,
                 now: datetime, traded_on: date | None = None, signal_id: int | None = None) -> int:
    """Save one trade. Returns its number."""
    today = now.astimezone(NEW_YORK).date()
    day = traded_on or today
    if not (0 < shares < float("inf") and 0 < price < float("inf") and 0 <= fees < float("inf")):
        raise PortfolioError("Shares and price must be above zero, and fees cannot be negative")
    if day > today:
        raise PortfolioError(f"{day} is in the future")
    if not is_trading_day(day):
        raise PortfolioError(f"The US market was closed on {day}. Correct the date. On the command line, add --date "
                             "YYYY-MM-DD")
    instrument = find_instrument(conn, symbol)
    if instrument is None:
        raise PortfolioError(f"No stock with symbol {symbol.upper()} is stored, so it could not be watched for you")
    if signal_id is not None:
        signal = get_signal(conn, signal_id)
        if signal is None or signal["instrument_id"] != instrument["id"] or signal["action"] != side:
            raise PortfolioError(f"Signal {signal_id} is not a {side} signal for {instrument['symbol']}. See: quant "
                                 "signals")
    with conn:
        trade_id = conn.execute(
            "INSERT INTO trades (instrument_id, signal_id, side, traded_on, shares, price, fees, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (instrument["id"], signal_id, side, day.isoformat(), shares, price, fees, now.isoformat())).lastrowid
        books(conn, today)  # Refuses a sale of more than you hold, and then nothing is saved.
        if signal_id is not None:
            record_decision(conn, signal_id, side, "Traded", now)
    return trade_id


def void_trade(conn: sqlite3.Connection, trade_id: int, now: datetime) -> None:
    """Correct a mistake. The trade stays on record but no longer counts."""
    with conn:
        changed = conn.execute("UPDATE trades SET voided_at = ? WHERE id = ? AND voided_at IS NULL",
                               (now.isoformat(), trade_id)).rowcount
        if not changed:
            raise PortfolioError(f"There is no trade {trade_id} that still counts. See: quant trades")
        books(conn, now.astimezone(NEW_YORK).date())


def books(conn: sqlite3.Connection, as_of: date) -> Books:
    """Holdings after the close on `as_of`."""
    day = as_of.isoformat()
    trades = conn.execute(
        "SELECT t.*, s.version_id, i.symbol FROM trades t JOIN instruments i ON i.id = t.instrument_id "
        "LEFT JOIN signals s ON s.id = t.signal_id "
        "WHERE t.voided_at IS NULL AND t.traded_on <= ? ORDER BY t.traded_on, t.id", (day,)).fetchall()
    splits = DataView(conn, as_of).splits()
    owned, realized = [], 0.0
    for instrument_id in dict.fromkeys(trade["instrument_id"] for trade in trades):
        stock, gain = _follow([t for t in trades if t["instrument_id"] == instrument_id], splits.get(instrument_id, []))
        realized += gain
        if stock:
            owned.append(stock)
    return Books(owned, realized)


def _follow(trades: list[sqlite3.Row], splits: list[tuple[str, float]]) -> tuple[OwnedStock | None, float]:
    """Play the trades of one stock in order. The split is there before the market opens on its date."""
    shares = paid = cost = realized = 0.0
    first: sqlite3.Row | None = None
    version_id = None
    waiting = list(splits)
    for trade in trades:
        while waiting and waiting[0][0] <= trade["traded_on"]:
            shares *= waiting.pop(0)[1]
        if trade["side"] == Side.BUY:
            if first is None:
                first, version_id = trade, None
            version_id = version_id or trade["version_id"]
            shares += trade["shares"]
            paid += trade["shares"] * trade["price"]
            cost += trade["shares"] * trade["price"] + trade["fees"]
            continue
        if trade["shares"] > shares + ALMOST_NOTHING:
            raise PortfolioError(f"On {trade['traded_on']} you held {shares:g} shares of {trade['symbol']}, "
                                 f"so {trade['shares']:g} cannot be sold")
        part = min(trade["shares"] / shares, 1)
        realized += trade["shares"] * trade["price"] - trade["fees"] - cost * part
        shares, paid, cost = shares - trade["shares"], paid * (1 - part), cost * (1 - part)
        if shares <= ALMOST_NOTHING:
            shares = paid = cost = 0.0
            first = None  # The 3-month clock starts again with the next purchase.
    if first is None:
        return None, realized
    for _, ratio in waiting:
        shares *= ratio
    return OwnedStock(first["instrument_id"], date.fromisoformat(first["traded_on"]), shares, paid / shares, cost,
                      version_id), realized


def list_trades(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT t.*, i.symbol FROM trades t JOIN instruments i ON i.id = t.instrument_id "
                        "ORDER BY t.traded_on DESC, t.id DESC").fetchall()
