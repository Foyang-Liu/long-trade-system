"""Things that happened and that you or an agent must hear about. Saved in the same transaction as the change that
caused them.

Yours are emailed. Agents fetch theirs from the API and confirm them.
"""
import json
import sqlite3
from datetime import datetime
from enum import StrEnum

from quant_service.roles import Role


class EventType(StrEnum):
    SIGNAL_CREATED = "signal.created"
    STATUS_CHANGED = "strategy.status_changed"


def add_event(conn: sqlite3.Connection, kind: EventType, payload: dict, now: datetime,
              recipient: Role = Role.OWNER) -> None:
    """Runs inside the caller's transaction."""
    conn.execute("INSERT INTO events (type, recipient, payload, next_try_at, created_at) VALUES (?, ?, ?, ?, ?)",
                 (kind, recipient, json.dumps(payload), now.isoformat(), now.isoformat()))


def list_events(conn: sqlite3.Connection, recipient: Role, status: str | None = None, limit: int = 100) -> list[dict]:
    rows = conn.execute("SELECT * FROM events WHERE recipient = ? AND status = COALESCE(?, status) ORDER BY id DESC "
                        "LIMIT ?",
                        (recipient, status, limit))
    return [{**dict(row), "payload": json.loads(row["payload"])} for row in rows]


def confirm_event(conn: sqlite3.Connection, recipient: Role, event_id: int) -> dict | None:
    """The work for this event is done. None if there is no such event for this recipient. One that expired stays
    expired."""
    with conn:
        conn.execute("UPDATE events SET status = 'confirmed' WHERE id = ? AND recipient = ? AND status = 'pending'",
                     (event_id, recipient))
    row = conn.execute("SELECT * FROM events WHERE id = ? AND recipient = ?", (event_id, recipient)).fetchone()
    return {**dict(row), "payload": json.loads(row["payload"])} if row else None
