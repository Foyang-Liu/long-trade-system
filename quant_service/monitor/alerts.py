"""Keeps the history of every check, and emails you about problems."""
import sqlite3
from collections.abc import Sequence
from datetime import datetime, timedelta

from quant_service.calendar import utc_minute
from quant_service.monitor.checks import Check, Level, Name
from quant_service.notifier.mailer import Mailer, send_email

REPEAT = timedelta(days=1)

# For each check: what a problem means for your signals, and what to do.
HELP = {
    Name.SERVICE: ("Signals may be late or missing while the service keeps stopping.",
                   "Look at the last lines of the service's log, then start it with: uv run quant run"),
    Name.MARKET_DATA: ("Without complete data the day is not scanned, so there are no new signals. A stock without a "
                       "price was not checked.",
                       "Usually it solves itself with the next download. If it lasts for two days, check the stock on "
                       "the status page."),
    Name.DATA_QUALITY: ("No decision uses a price that looks wrong.", "Nothing, unless it lasts for several days."),
    Name.SUBSCRIPTION: ("No new market data arrives, so there are no new signals.",
                        "Check your Sharadar subscription and SHARADAR_API_KEY in .env."),
    Name.SCAN: ("There are no new signals for that day. The next scan looks at your holdings again.",
                "Run it by hand to see the error: uv run quant daily"),
    Name.SIGNALS: ("There are signals that you have not received.",
                   "See them on the signals page, or with: uv run quant signals"),
    Name.EMAIL: ("You do not receive signals or alerts by email.", "Try: uv run quant test-email"),
    Name.RESEARCH: ("Signals are not affected. A strategy was not trained or tested.",
                    "See the runs on the strategies page."),
    Name.DISK: ("When the disk is full, nothing new can be saved and scans stop.",
                "Free some space. Old copies are in data/backups."),
    Name.BACKUP: ("Signals are not affected. If the disk breaks, newer trades and results are lost.",
                  "Check that there is enough free disk space."),
    Name.AGENTS: ("You still get every signal, but up to a few hours later and without the Trader's review.",
                  "Look at the last lines of data/agents.log, then start it again with: deploy/mac.sh start"),
    Name.TRADER: ("You still get every signal, but without the Trader's review.",
                  "See the reason above and in data/agents.log. To stop waiting for reviews, set review_signals to "
                  "false in config.yaml."),
    Name.SPENDING: ("The Trader stops until next month. You still get every signal, without a review.",
                    "Nothing, or raise monthly_budget_usd in config.yaml and start the service again."),
}


def record_checks(conn: sqlite3.Connection, checks: Sequence[Check], now: datetime) -> None:
    """Save the newest results. A change is added to the history and opens or closes an alert."""
    before = {row["check_name"]: row["status"] for row in conn.execute("SELECT check_name, status FROM check_status")}
    time = now.isoformat()
    with conn:
        for check in checks:
            conn.execute("INSERT INTO check_status VALUES (?, ?, ?, ?, ?) ON CONFLICT (check_name) DO UPDATE SET "
                         "since = CASE WHEN status = excluded.status THEN since ELSE excluded.since END, "
                         "status = excluded.status, detail = excluded.detail, checked_at = excluded.checked_at",
                         (check.name, check.status, check.detail, time, time))
            if before.get(check.name) == check.status:
                conn.execute("UPDATE alerts SET message = ? WHERE check_name = ? AND fixed_at IS NULL",
                             (check.detail, check.name))
                continue
            conn.execute("INSERT INTO check_history (check_name, status, detail, changed_at) VALUES (?, ?, ?, ?)",
                         (check.name, check.status, check.detail, time))
            conn.execute("UPDATE alerts SET fixed_at = ? WHERE check_name = ? AND fixed_at IS NULL", (time, check.name))
            if check.status != Level.OK:
                conn.execute("INSERT INTO alerts (check_name, level, message, opened_at) VALUES (?, ?, ?, ?)",
                             (check.name, check.status, check.detail, time))


def email_alerts(conn: sqlite3.Connection, mailer: Mailer | None, now: datetime) -> None:
    """A problem at once, then once a day until it is fixed or you mark it as seen. And once when it is fixed."""
    if mailer is None:
        return
    fixed = conn.execute("SELECT * FROM alerts WHERE fixed_at IS NOT NULL AND last_emailed_at IS NOT NULL "
                         "AND fixed_emailed_at IS NULL ORDER BY id").fetchall()
    if fixed and send_email(conn, mailer, f"Fixed: {_names(fixed)}", _fixed_text(fixed), now):
        _mark(conn, "fixed_emailed_at", fixed, now)
    problems = conn.execute("SELECT * FROM alerts WHERE level = 'problem' AND fixed_at IS NULL AND seen_at IS NULL "
                            "AND (last_emailed_at IS NULL OR last_emailed_at <= ?) ORDER BY id",
                            ((now - REPEAT).isoformat(),)).fetchall()
    if problems and send_email(conn, mailer, f"Problem: {_names(problems)}", _problem_text(problems), now):
        _mark(conn, "last_emailed_at", problems, now)


def mark_seen(conn: sqlite3.Connection, alert_id: int, now: datetime) -> bool:
    """Stops the daily reminder. Returns whether there was such an open alert."""
    with conn:
        return conn.execute("UPDATE alerts SET seen_at = ? WHERE id = ? AND fixed_at IS NULL",
                            (now.isoformat(), alert_id)).rowcount > 0


def list_alerts(conn: sqlite3.Connection, only_open: bool = False, limit: int = 100) -> list[sqlite3.Row]:
    return conn.execute(f"SELECT * FROM alerts {'WHERE fixed_at IS NULL' if only_open else ''} ORDER BY id DESC LIMIT "
                        "?", (limit,)).fetchall()


def _names(alerts: Sequence[sqlite3.Row]) -> str:
    return ", ".join(dict.fromkeys(alert["check_name"] for alert in alerts))


def _mark(conn: sqlite3.Connection, column: str, alerts: Sequence[sqlite3.Row], now: datetime) -> None:
    with conn:
        conn.executemany(f"UPDATE alerts SET {column} = ? WHERE id = ?",
                         [(now.isoformat(), alert["id"]) for alert in alerts])


def _problem_text(alerts: Sequence[sqlite3.Row]) -> str:
    parts = []
    for alert in alerts:
        meaning, action = HELP[Name(alert["check_name"])]
        parts.append(f"{alert['check_name']}\n  What is wrong: {alert['message']}\n  Since: "
                     f"{utc_minute(alert['opened_at'])} UTC\n  What it means: {meaning}\n  What to do: {action}\n"
                     f"  To stop the daily reminder: uv run quant seen {alert['id']}")
    return "\n\n".join(parts) + "\n"


def _fixed_text(alerts: Sequence[sqlite3.Row]) -> str:
    return "\n".join(f"{a['check_name']}: fixed at {utc_minute(a['fixed_at'])} UTC. It was: {a['message']}"
                     for a in alerts) + "\n"
