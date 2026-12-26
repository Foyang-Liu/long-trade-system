"""Things that happened and that you must hear about. Saved in the same transaction as the change that caused them.

Until the Quant Trader exists, every event is emailed to the owner.
"""
import json
import sqlite3
from datetime import datetime
from enum import StrEnum


class EventType(StrEnum):
    SIGNAL_CREATED = "signal.created"
    STATUS_CHANGED = "strategy.status_changed"


OWNER = "owner"


def add_event(conn: sqlite3.Connection, kind: EventType, payload: dict, now: datetime) -> None:
    """Runs inside the caller's transaction."""
    conn.execute("INSERT INTO events (type, recipient, payload, next_try_at, created_at) VALUES (?, ?, ?, ?, ?)",
                 (kind, OWNER, json.dumps(payload), now.isoformat(), now.isoformat()))


def list_events(conn: sqlite3.Connection, status: str | None = None, limit: int = 100) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM events WHERE status = COALESCE(?, status) ORDER BY id DESC LIMIT ?",
                        (status, limit)).fetchall()
