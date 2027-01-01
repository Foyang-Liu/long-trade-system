"""Emails waiting events to you.

An email that fails is tried again with growing gaps, for about a day. The tries are counted and not the hours, so
that signals are not lost while a laptop sleeps. When the Trader is in use, signals wait for its review, so that you get
one email and not two.
"""
import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from quant_service.advice.research_report import round_email, round_summary
from quant_service.advice.reviews import get_review
from quant_service.notifier.events import FOR_RESEARCHER, EventType
from quant_service.notifier.mailer import Mailer, send_email
from quant_service.notifier.texts import is_skipped, signals_email, status_email
from quant_service.roles import Role
from quant_service.rules.engine import Side
from quant_service.scanner.signals import get_signal

GAPS = [timedelta(minutes=m) for m in (5, 15, 60, 180, 360)]  # After the 1st, 2nd, 3rd failure and so on.
MOST_TRIES = 8  # With these gaps, the last one is 22 hours after the first, or later if the machine slept.
TOO_OLD = timedelta(hours=24)  # For the Trader to start on, and for you if email is not set up.
WAIT_FOR_REVIEW = timedelta(hours=3)
# If the machine slept meanwhile, the Trader still gets this long after it woke up, but the signal never waits longer
# than LONGEST_WAIT.
AFTER_SLEEP = timedelta(minutes=30)
LONGEST_WAIT = timedelta(hours=6)


@dataclass(frozen=True)
class ReviewWait:
    """The Trader is in use, so signals wait for it."""
    awake_since: datetime | None = None  # None: the machine did not sleep.


def deliver(conn: sqlite3.Connection, mailer: Mailer | None, now: datetime, wait: ReviewWait | None = None) -> int:
    """Send what is due. The signals of one day share one email. Returns the number of events sent.

    `wait`: None if the Trader is not in use.
    """
    _expire(conn, mailer, now)
    if mailer is None:
        return 0
    due = conn.execute(
        "SELECT * FROM events WHERE recipient = ? AND status = 'pending' AND next_try_at <= ? ORDER BY id",
        (Role.OWNER, now.isoformat())).fetchall()
    by_day: dict[str, list[tuple[sqlite3.Row, dict]]] = {}
    sent = 0
    for event in due:
        payload = json.loads(event["payload"])
        if event["type"] == EventType.SIGNAL_CREATED:
            signal = get_signal(conn, payload["signal_id"])
            by_day.setdefault(signal["date"], []).append((event, signal))
        elif send_email(conn, mailer, *(round_email(round_summary(conn, payload["round_id"]))
                                        if event["type"] == EventType.ROUND_CLOSED else status_email(payload)), now):
            with conn:
                _confirm(conn, [event], tries=1)
            sent += 1
        else:
            _try_later(conn, [event], now)
    for items in by_day.values():
        sent += _deliver_day(conn, mailer, [event for event, _ in items], [signal for _, signal in items], now, wait)
    return sent


def _expire(conn: sqlite3.Connection, mailer: Mailer | None, now: datetime) -> None:
    """Age alone never ends an email to you: the machine may have slept since the signal was made. But a buy signal that
    is no longer open is of no use, and without email set up nothing may pile up to be sent much later. The
    Researcher's events end with their round."""
    kept = None if mailer is None else Role.OWNER
    with conn:
        conn.execute(
            "UPDATE events SET status = 'expired' WHERE status = 'pending' AND created_at < ? AND recipient IS NOT ? "
            "AND type NOT IN (?, ?)",
            ((now - TOO_OLD).isoformat(), kept, *FOR_RESEARCHER))
        conn.execute(
            "UPDATE events SET status = 'expired' WHERE status = 'pending' AND type = ? AND EXISTS (SELECT 1 "
            "FROM signals s WHERE s.id = json_extract(events.payload, '$.signal_id') AND s.status = 'expired' "
            "AND s.action = ?)",
            (EventType.SIGNAL_CREATED, Side.BUY))


def _deliver_day(conn: sqlite3.Connection, mailer: Mailer, events: Sequence[sqlite3.Row], signals: Sequence[dict],
                 now: datetime, wait: ReviewWait | None) -> int:
    reviews = {signal["id"]: review for signal in signals if (review := get_review(conn, signal["id"]))}
    missing = [event for event, signal in zip(events, signals, strict=True) if signal["id"] not in reviews]
    created = datetime.fromisoformat(min(event["created_at"] for event in events))
    if wait and _trader_is_busy(conn, missing) and now < _wait_until(created, wait.awake_since):
        return 0
    if all(is_skipped(signal, reviews.get(signal["id"])) for signal in signals):
        with conn:  # No email for a day with nothing to do. The weekly summary lists them.
            _confirm(conn, events, tries=0)
            _close_for_trader(conn, signals)
        return 0
    if not send_email(conn, mailer, *signals_email(signals, reviews if wait or reviews else None), now):
        _try_later(conn, events, now)
        return 0
    with conn:
        _confirm(conn, events, tries=1)
        _close_for_trader(conn, signals)
        if wait:
            conn.executemany("UPDATE events SET without_review = 1 WHERE id = ?", [(event["id"],) for event in missing])
    return len(events)


def _wait_until(created: datetime, awake_since: datetime | None) -> datetime:
    usual = created + WAIT_FOR_REVIEW
    if awake_since is None or awake_since <= created:
        return usual
    return min(max(usual, awake_since + AFTER_SLEEP), created + LONGEST_WAIT)


def _trader_is_busy(conn: sqlite3.Connection, events: Sequence[sqlite3.Row]) -> bool:
    """The Trader confirms its own event when it is done with a signal, also if it gave up."""
    return any(conn.execute(
        "SELECT 1 FROM events WHERE recipient = ? AND type = ? AND status = 'pending' "
        "AND json_extract(payload, '$.signal_id') = json_extract(?, '$.signal_id')",
        (Role.TRADER, EventType.SIGNAL_CREATED, event["payload"])).fetchone() for event in events)


def _confirm(conn: sqlite3.Connection, events: Sequence[sqlite3.Row], tries: int) -> None:
    conn.executemany("UPDATE events SET status = 'confirmed', attempts = attempts + ? WHERE id = ?",
                     [(tries, event["id"]) for event in events])


def _close_for_trader(conn: sqlite3.Connection, signals: Sequence[dict]) -> None:
    """You know about these signals now, so the Trader does not need to start on them any more."""
    conn.executemany("UPDATE events SET status = 'expired' WHERE recipient = ? AND type = ? AND status = 'pending' "
                     "AND json_extract(payload, '$.signal_id') = ?",
                     [(Role.TRADER, EventType.SIGNAL_CREATED, signal["id"]) for signal in signals])


def _try_later(conn: sqlite3.Connection, events: Sequence[sqlite3.Row], now: datetime) -> None:
    with conn:
        for event in events:
            tries = event["attempts"] + 1
            gap = GAPS[min(tries, len(GAPS)) - 1]
            conn.execute("UPDATE events SET attempts = ?, next_try_at = ?, status = ? WHERE id = ?",
                         (tries, (now + gap).isoformat(), "expired" if tries >= MOST_TRIES else "pending", event["id"]))
