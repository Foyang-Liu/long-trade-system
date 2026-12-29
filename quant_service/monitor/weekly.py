"""The summary of the week, due every Sunday. A laptop that was asleep sends it later, but still about the same days."""
import sqlite3
from datetime import datetime, timedelta

from quant_service.advice.reviews import Verdict, all_reviews
from quant_service.advice.texts import Links
from quant_service.calendar import NEW_YORK, latest_complete_day, trading_days
from quant_service.notifier.texts import skip_lines
from quant_service.scanner.signals import get_signal


def weekly_summary(conn: sqlite3.Connection, until: datetime) -> tuple[str, str]:
    """Subject and text about the 7 days before `until`."""
    since = (until - timedelta(days=7)).isoformat()
    first_day, last_day = until.astimezone(NEW_YORK).date() - timedelta(days=6), latest_complete_day(until)
    days = len(trading_days(first_day, last_day))
    scans = conn.execute("SELECT COUNT(*) FROM scans WHERE date BETWEEN ? AND ?",
                         (first_day.isoformat(), last_day.isoformat())).fetchone()[0]
    signals = conn.execute("SELECT action, is_trial, COUNT(*) AS n FROM signals WHERE created_at >= ? AND created_at "
                           "< ? "
                           "GROUP BY action, is_trial ORDER BY action, is_trial", (since, until.isoformat())).fetchall()
    waiting = conn.execute("SELECT COUNT(*) FROM signals WHERE status = 'new'").fetchone()[0]
    alerts = conn.execute("SELECT * FROM alerts WHERE (opened_at >= ? AND opened_at < ?) OR fixed_at IS NULL ORDER BY "
                          "id",
                          (since, until.isoformat())).fetchall()
    strategies = conn.execute("SELECT status, COUNT(*) AS n FROM strategy_versions "
                              "GROUP BY status ORDER BY status").fetchall()
    open_alerts = sum(a["fixed_at"] is None for a in alerts)
    lines = [f"Scans finished: {scans} of {days} trading days",
             "Signals: " + (", ".join(f"{s['n']} {s['action']}{' (trial)' if s['is_trial'] else ''}" for s in signals)
                            or "none"),
             f"Signals still waiting for your decision: {waiting}",
             "Strategy versions: " + (", ".join(f"{s['n']} {s['status']}" for s in strategies) or "none"), "",
             "Warnings and problems:" if alerts else "No warnings or problems."]
    lines += [f"  {a['check_name']} ({a['level']}{', still open' if a['fixed_at'] is None else ', fixed'}): "
              f"{a['message']}" for a in alerts]
    lines += _skipped(conn, since, until.isoformat())
    return f"Weekly summary: {f'{open_alerts} open' if open_alerts else 'all well'}", "\n".join(lines) + "\n"


def _skipped(conn: sqlite3.Connection, since: str, until: str) -> list[str]:
    """A day with only skipped signals gave no email, so this is where you hear about them."""
    reviews = {number: review for number, review in all_reviews(conn).items()
               if review["verdict"] == Verdict.SKIP and since <= review["created_at"] < until}
    if not reviews:
        return []
    signals = [signal for number in sorted(reviews) if (signal := get_signal(conn, number))]
    return ["", "Skipped by the Trader this week. You can still follow a signal while it is open:",
            *skip_lines(signals, reviews, Links())]
