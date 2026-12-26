"""Emails waiting events to you. Tries again with growing gaps for 24 hours."""
import json
import sqlite3
from datetime import datetime, timedelta

from quant_service.notifier.events import EventType
from quant_service.notifier.mailer import Mailer, send_email
from quant_service.notifier.texts import signals_email, status_email
from quant_service.roles import Role
from quant_service.scanner.signals import get_signal

KEEP_TRYING = timedelta(hours=24)
GAPS = [timedelta(minutes=m) for m in (5, 15, 60, 180, 360)]  # After the 1st, 2nd, 3rd failure and so on.


def deliver(conn: sqlite3.Connection, mailer: Mailer | None, now: datetime) -> int:
    """Send what is due. The signals of one day share one email. Returns the number of events sent."""
    with conn:
        conn.execute("UPDATE events SET status = 'expired' WHERE status = 'pending' AND created_at < ?",
                     ((now - KEEP_TRYING).isoformat(),))
    if mailer is None:
        return 0
    due = conn.execute("SELECT * FROM events WHERE recipient = ? AND status = 'pending' AND next_try_at <= ? ORDER BY id",
                       (Role.OWNER, now.isoformat())).fetchall()
    by_day: dict[str, list[tuple[sqlite3.Row, dict]]] = {}
    sent = 0
    for event in due:
        payload = json.loads(event["payload"])
        if event["type"] == EventType.SIGNAL_CREATED:
            signal = get_signal(conn, payload["signal_id"])
            by_day.setdefault(signal["date"], []).append((event, signal))
        else:
            sent += _send(conn, mailer, [event], *status_email(payload), now)
    for items in by_day.values():
        sent += _send(conn, mailer, [event for event, _ in items], *signals_email([signal for _, signal in items]), now)
    return sent


def _send(conn: sqlite3.Connection, mailer: Mailer, events: list[sqlite3.Row], subject: str, text: str, now: datetime) -> int:
    worked = send_email(conn, mailer, subject, text, now)
    with conn:
        for event in events:
            if worked:
                conn.execute("UPDATE events SET status = 'confirmed', attempts = attempts + 1 WHERE id = ?", (event["id"],))
            else:
                gap = GAPS[min(event["attempts"], len(GAPS) - 1)]
                conn.execute("UPDATE events SET attempts = attempts + 1, next_try_at = ? WHERE id = ?",
                             ((now + gap).isoformat(), event["id"]))
    return len(events) if worked else 0
