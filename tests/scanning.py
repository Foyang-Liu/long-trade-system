"""Helpers for tests of the daily scan."""
import json
from datetime import UTC, date, datetime, timedelta

from quant_service.registry import store
from quant_service.scanner.scan import scan


class Inbox:
    """A mailer that keeps the emails, or refuses them."""

    def __init__(self):
        self.emails, self.broken = [], False

    def send(self, subject, text):
        from quant_service.notifier.mailer import EmailFailed
        if self.broken:
            raise EmailFailed("The email could not be sent (Test)")
        self.emails.append((subject, text))

    @property
    def subjects(self):
        return [subject for subject, _ in self.emails]


def evening(day) -> datetime:
    """After the provider's final delivery for this day."""
    return datetime.combine(date.fromisoformat(str(day)[:10]) + timedelta(days=1), datetime.min.time(), UTC) + timedelta(hours=5)


def put_on(conn, rule, status="paper", now=None, monthly_excess=None, worst_fall=-0.2) -> int:
    """Save a version and move it to a status, as if it had passed its training."""
    now = now or evening("2023-01-02")
    version = store.register(conn, rule, now)["id"]
    with conn:
        conn.execute("UPDATE strategy_versions SET chosen_params = ? WHERE id = ?", (json.dumps(rule.defaults()), version))
        conn.execute("INSERT INTO experiments (version_id, kind, is_practice, status, code_version, config, summary, started_at) "
                     "VALUES (?, 'train', 0, 'done', 'x', '{}', ?, ?)",
                     (version, json.dumps({"monthly_excess": monthly_excess or [0.01, -0.01] * 12, "worst_fall": worst_fall,
                                           "start": "2020-01-01", "end": "2022-01-01", "variations_tried": 1,
                                           "chosen_params": rule.defaults()}), now.isoformat()))
        for step in {"paper": ("testing", "paper"), "live": ("testing", "paper", "live")}[status]:
            store.change_status(conn, version, step, "Test", "checks", now)
        conn.execute("DELETE FROM events")
    return version


def days_between(conn, first, last) -> list[date]:
    return [date.fromisoformat(row[0]) for row in conn.execute(
        "SELECT date FROM trading_days WHERE date BETWEEN ? AND ? ORDER BY date", (first, last))]


def scan_days(conn, config, first, last, send=True) -> None:
    for day in days_between(conn, first, last):
        scan(conn, config, day, evening(day), send)
