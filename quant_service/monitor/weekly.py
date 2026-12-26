"""The summary that you get every Sunday."""
import sqlite3
from datetime import datetime, timedelta

from quant_service.calendar import NEW_YORK, latest_complete_day, trading_days


def weekly_summary(conn: sqlite3.Connection, now: datetime) -> tuple[str, str]:
    """Subject and text about the last 7 days."""
    since = (now - timedelta(days=7)).isoformat()
    first_day = now.astimezone(NEW_YORK).date() - timedelta(days=6)
    days = len(trading_days(first_day, latest_complete_day(now)))
    scans = conn.execute("SELECT COUNT(*) FROM scans WHERE date >= ?", (first_day.isoformat(),)).fetchone()[0]
    signals = conn.execute("SELECT action, is_trial, COUNT(*) AS n FROM signals WHERE created_at >= ? GROUP BY action, is_trial "
                           "ORDER BY action, is_trial", (since,)).fetchall()
    waiting = conn.execute("SELECT COUNT(*) FROM signals WHERE status = 'new'").fetchone()[0]
    alerts = conn.execute("SELECT * FROM alerts WHERE opened_at >= ? OR fixed_at IS NULL ORDER BY id", (since,)).fetchall()
    strategies = conn.execute("SELECT status, COUNT(*) AS n FROM strategy_versions GROUP BY status ORDER BY status").fetchall()
    open_alerts = sum(a["fixed_at"] is None for a in alerts)
    lines = [f"Scans finished: {scans} of {days} trading days",
             "Signals: " + (", ".join(f"{s['n']} {s['action']}{' (trial)' if s['is_trial'] else ''}" for s in signals) or "none"),
             f"Signals still waiting for your decision: {waiting}",
             "Strategy versions: " + (", ".join(f"{s['n']} {s['status']}" for s in strategies) or "none"), "",
             "Warnings and problems:" if alerts else "No warnings or problems."]
    lines += [f"  {a['check_name']} ({a['level']}{', still open' if a['fixed_at'] is None else ', fixed'}): {a['message']}" for a in alerts]
    return f"Weekly summary: {f'{open_alerts} open' if open_alerts else 'all well'}", "\n".join(lines) + "\n"
