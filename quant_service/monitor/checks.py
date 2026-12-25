"""Health checks for the status page. See docs/quant-service-design.md, section 2.11.

This is the basic version: checks run when the page is opened. Alert emails come with the daily scan.
"""
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from quant_service.calendar import latest_complete_day
from quant_service.db.queries import last_good_day
from quant_service.ingestion.sharadar import AccessDenied

GOOD_COVERAGE = 0.99  # Below this, but above quality.min_coverage, the run counts with a warning.


@dataclass(frozen=True)
class Check:
    name: str
    status: str  # ok, warning or problem
    detail: str


def run_checks(conn: sqlite3.Connection, database: Path, now: datetime) -> list[Check]:
    return [_market_data(conn, now), _data_issues(conn), _subscription(conn), _disk(database)]


def overall(checks: list[Check]) -> str:
    return max((check.status for check in checks), key=("ok", "warning", "problem").index)


def _last_run(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM data_runs ORDER BY id DESC LIMIT 1").fetchone()


def _market_data(conn: sqlite3.Connection, now: datetime) -> Check:
    name = "Market data"
    last, good = _last_run(conn), last_good_day(conn)
    if last is None:
        return Check(name, "problem", "Nothing downloaded yet. Run: quant update")
    if last["status"] == "running":
        return Check(name, "warning", f"Download started at {last['started_at'][:16]} UTC and has not finished")
    if last["status"] == "failed":
        return Check(name, "problem", f"Last download failed. {last['error']}")
    expected = latest_complete_day(now).isoformat()
    if good < expected:
        return Check(name, "warning", f"Data ends on {good}, but {expected} is available. Run: quant update")
    return Check(name, "warning" if last["coverage"] < GOOD_COVERAGE else "ok", f"{last['coverage']:.1%} of stocks updated for {good}")


def _data_issues(conn: sqlite3.Connection) -> Check:
    """Only the newest day needs attention. Older wrong prices are already kept out of every decision."""
    total, new = conn.execute("SELECT COUNT(*), COUNT(CASE WHEN date = ? THEN 1 END) FROM data_issues WHERE resolved_at IS NULL",
                              (last_good_day(conn),)).fetchone()
    older = f"{total - new} older prices are left out of decisions"
    if new:
        return Check("Data quality", "warning", f"{new} open issues on the newest day" + (f". {older}" if total > new else ""))
    return Check("Data quality", "ok", older if total else "No open issues")


def _subscription(conn: sqlite3.Connection) -> Check:
    last = _last_run(conn)
    name = "Data subscription"
    if last is None:
        return Check(name, "warning", "Not used yet")
    if last["error_type"] == AccessDenied.__name__:
        return Check(name, "problem", "Sharadar refused the key or the plan")
    return Check(name, "ok", "Free sample" if last["mode"] == "sample" else "Full-history plan")


def _disk(database: Path) -> Check:
    usage = shutil.disk_usage(database.parent)
    # Counted from free space: on a Mac, "used" leaves out other parts of the same disk.
    full = 1 - usage.free / usage.total
    status = "problem" if full > 0.9 else "warning" if full > 0.8 else "ok"
    return Check("Disk space", status, f"{full:.0%} full, {usage.free / 1e9:.0f} GB free")
