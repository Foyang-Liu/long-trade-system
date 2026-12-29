"""What was decided about each signal and why, and which stocks you want watched or left alone."""
import sqlite3
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from quant_service.db.queries import find_instrument
from quant_service.portfolio import PortfolioError, Preference
from quant_service.scanner.signals import get_signal, mark_decided


class NewDecision(BaseModel):
    """From the API or the signals page. A purchase or sale is recorded as a trade instead."""
    model_config = ConfigDict(extra="forbid")
    decision: Literal["skip"]
    reasons: Annotated[str, StringConstraints(strip_whitespace=True), Field(min_length=1, max_length=500)]


def record_decision(conn: sqlite3.Connection, signal_id: int, decision: str, reasons: str, now: datetime) -> None:
    """One decision per signal, the last one counts. Runs inside the caller's transaction."""
    conn.execute("INSERT INTO decisions (signal_id, decision, reasons, created_at) VALUES (?, ?, ?, ?) "
                 "ON CONFLICT (signal_id) DO UPDATE SET decision = excluded.decision, reasons = excluded.reasons, "
                 "created_at = excluded.created_at", (signal_id, decision, reasons, now.isoformat()))
    mark_decided(conn, signal_id)


def skip_signal(conn: sqlite3.Connection, signal_id: int, reasons: str, now: datetime) -> None:
    if get_signal(conn, signal_id) is None:
        raise PortfolioError(f"There is no signal {signal_id}. See: quant signals")
    if conn.execute("SELECT 1 FROM trades WHERE signal_id = ? AND voided_at IS NULL", (signal_id,)).fetchone():
        raise PortfolioError(f"You already traded on signal {signal_id}")
    with conn:
        record_decision(conn, signal_id, "skip", reasons, now)


def set_preference(conn: sqlite3.Connection, symbol: str, mode: Preference | None) -> str:
    """Watch or block a stock, or forget the preference with None. Returns the symbol."""
    instrument = find_instrument(conn, symbol)
    if instrument is None:
        raise PortfolioError(f"No stock with symbol {symbol.upper()} is stored")
    with conn:
        conn.execute("DELETE FROM instrument_preferences WHERE instrument_id = ?", (instrument["id"],))
        if mode:
            conn.execute("INSERT INTO instrument_preferences (instrument_id, mode) VALUES (?, ?)",
                         (instrument["id"], mode))
    return instrument["symbol"]


def preferences(conn: sqlite3.Connection) -> dict[int, str]:
    return dict(conn.execute("SELECT instrument_id, mode FROM instrument_preferences"))


def journal(conn: sqlite3.Connection, limit: int = 200) -> list[sqlite3.Row]:
    """Every signal with the decision about it, newest first."""
    return conn.execute(
        "SELECT s.id AS signal_id, s.date, s.action, s.reason, s.is_trial, s.status, i.symbol, v.strategy_id, "
        "v.version, d.decision, d.reasons, d.created_at AS decided_at FROM signals s JOIN instruments i ON i.id = "
        "s.instrument_id LEFT JOIN strategy_versions v ON v.id = s.version_id LEFT JOIN decisions d ON d.signal_id = "
        "s.id ORDER BY s.id DESC LIMIT ?", (limit,)).fetchall()
