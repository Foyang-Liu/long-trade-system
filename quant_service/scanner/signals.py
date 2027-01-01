"""The list of signals: created by the scan, never twice, and expired after two weeks."""
import json
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime

import pandas as pd

from quant_service.calendar import trading_day_after
from quant_service.config import SignalSettings
from quant_service.notifier.events import EventType, add_event
from quant_service.roles import Role
from quant_service.rules.engine import SellReason, Side, earliest_sale


@dataclass(frozen=True)
class NewSignal:
    version_id: int | None  # None: an early warning about a stock that you bought without a signal.
    instrument_id: int
    action: Side
    reason: SellReason
    is_trial: bool
    facts: dict


def expire_signals(conn: sqlite3.Connection, day: date) -> None:
    conn.execute("UPDATE signals SET status = 'expired' WHERE status = 'new' AND expires_on < ?", (day.isoformat(),))


def buy_signal_is_open(conn: sqlite3.Connection, version_id: int, instrument_id: int) -> bool:
    return conn.execute("SELECT 1 FROM signals WHERE status = 'new' AND action = 'buy' AND version_id = ? AND "
                        "instrument_id = ?",
                        (version_id, instrument_id)).fetchone() is not None


def last_buy_signal(conn: sqlite3.Connection, version_id: int, instrument_id: int) -> str | None:
    return conn.execute("SELECT MAX(date) FROM signals WHERE action = 'buy' AND version_id = ? AND instrument_id = ?",
                        (version_id, instrument_id)).fetchone()[0]


def sell_signal_is_due(conn: sqlite3.Connection, signal: NewSignal, opened_on: date, day: date,
                       settings: SignalSettings) -> bool:
    """A new reason is always sent. The same one again only as a reminder, while you still hold the stock."""
    last = conn.execute(
        "SELECT status, date FROM signals WHERE action = 'sell' AND instrument_id = ? AND reason = ? AND version_id "
        "IS ? AND date >= ? ORDER BY date DESC LIMIT 1",
        (signal.instrument_id, signal.reason, signal.version_id, opened_on.isoformat())).fetchone()
    if last is None:
        return True
    again = pd.Timestamp(last["date"]) + pd.DateOffset(months=settings.reminder_months)
    return last["status"] != "new" and pd.Timestamp(day) >= again


def save_signal(conn: sqlite3.Connection, signal: NewSignal, day: date, now: datetime, settings: SignalSettings) -> int:
    """Save a signal together with the events that tell you and the Trader about it. Runs inside the caller's
    transaction."""
    expires = trading_day_after(day, settings.expire_after_trading_days)
    signal_id = conn.execute(
        "INSERT INTO signals (version_id, instrument_id, date, action, reason, is_trial, facts, expires_on, "
        "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (signal.version_id, signal.instrument_id, day.isoformat(), signal.action, signal.reason, signal.is_trial,
         json.dumps(signal.facts), expires.isoformat(), now.isoformat())).lastrowid
    for recipient in (Role.OWNER, Role.TRADER):
        add_event(conn, EventType.SIGNAL_CREATED, {"signal_id": signal_id, "action": signal.action}, now, recipient)
    return signal_id


def mark_decided(conn: sqlite3.Connection, signal_id: int) -> None:
    conn.execute("UPDATE signals SET status = 'decided' WHERE id = ?", (signal_id,))


def get_signal(conn: sqlite3.Connection, signal_id: int) -> dict | None:
    return next(iter(_read(conn, "s.id = ?", (signal_id,))), None)


def list_signals(conn: sqlite3.Connection, status: str | None = None, limit: int = 200) -> list[dict]:
    return _read(conn, "s.status = COALESCE(?, s.status)", (status,), limit)


def _read(conn: sqlite3.Connection, where: str, params: tuple, limit: int = 1) -> list[dict]:
    rows = conn.execute(
        "SELECT s.*, i.symbol, i.name, v.strategy_id, v.version, json_extract(v.rule, '$.min_holding_months') AS "
        "min_holding_months FROM signals s JOIN instruments i ON i.id = s.instrument_id LEFT JOIN strategy_versions v "
        "ON v.id = s.version_id "
        f"WHERE {where} ORDER BY s.id DESC LIMIT ?", (*params, limit))
    return [{**dict(row), "is_trial": bool(row["is_trial"]), "facts": json.loads(row["facts"]),
             "earliest_normal_sell": _earliest_sell(row)} for row in rows]


def _earliest_sell(row: sqlite3.Row) -> str | None:
    """If you buy on the next trading day."""
    if row["action"] != Side.BUY:
        return None
    bought = trading_day_after(date.fromisoformat(row["date"]), 1)
    return earliest_sale(pd.Timestamp(bought), row["min_holding_months"]).date().isoformat()
