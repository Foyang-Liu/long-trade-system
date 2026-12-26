"""Checks that run after each download. Problems are stored in data_issues."""
import sqlite3
from collections.abc import Iterator
from datetime import UTC, date, datetime

from quant_service.config import Config
from quant_service.db.queries import SOUND_PRICE

Issue = tuple[int, str, str, str]  # Stock, check name, date, detail


class LowCoverage(Exception):
    """Too many stocks have no price for the day, so the data cannot be trusted yet."""


def check_quality(conn: sqlite3.Connection, config: Config, run_id: int, day: date) -> float:
    """Record every problem in the stored prices. Returns the share of active stocks that have a price for `day`."""
    active, priced = conn.execute(
        """SELECT COUNT(*), COUNT(p.date) FROM instruments i
           LEFT JOIN daily_prices p ON p.instrument_id = i.id AND p.date = ?
           WHERE i.kind = 'stock' AND i.delisted_on IS NULL""", (day.isoformat(),)).fetchone()
    coverage = priced / active if active else 0.0
    if coverage < config.min_coverage:
        raise LowCoverage(f"Only {priced} of {active} stocks have a price for {day}")

    # The provider corrects old prices, so all days are judged again. An issue that is gone is closed.
    known = {tuple(row)[1:]: row["id"] for row in conn.execute(
        "SELECT id, instrument_id, check_name, date, detail FROM data_issues WHERE resolved_at IS NULL")}
    found = {*_missing(conn, day.isoformat()), *_impossible(conn), *_big_moves(conn, config.max_daily_move)}
    now = datetime.now(UTC).isoformat()
    conn.executemany("UPDATE data_issues SET resolved_at = ? WHERE id = ?",
                     [(now, issue_id) for issue, issue_id in known.items() if issue not in found])
    conn.executemany("INSERT INTO data_issues (run_id, instrument_id, check_name, date, detail) VALUES (?, ?, ?, ?, ?)",
                     [(run_id, *issue) for issue in sorted(found - known.keys(), key=lambda issue: (issue[2], issue[0]))])
    return coverage


def _missing(conn: sqlite3.Connection, day: str) -> Iterator[Issue]:
    for instrument_id, in conn.execute(
            """SELECT i.id FROM instruments i WHERE i.kind = 'stock' AND i.delisted_on IS NULL
               AND NOT EXISTS (SELECT 1 FROM daily_prices p WHERE p.instrument_id = i.id AND p.date = ?)""", (day,)):
        yield instrument_id, "missing_price", day, f"No price for {day}"


def _impossible(conn: sqlite3.Connection) -> Iterator[Issue]:
    for instrument_id, day in conn.execute(f"SELECT instrument_id, date FROM daily_prices WHERE NOT ({SOUND_PRICE})"):
        yield instrument_id, "bad_price", day, f"Zero, negative or impossible price on {day}"


def _big_moves(conn: sqlite3.Connection, limit: float) -> Iterator[Issue]:
    rows = conn.execute(
        f"""SELECT instrument_id, date, close / before - 1 AS move FROM (
                SELECT instrument_id, date, close, LAG(close) OVER (PARTITION BY instrument_id ORDER BY date) AS before
                FROM daily_prices WHERE {SOUND_PRICE}) p
            WHERE ABS(close / before - 1) > ? AND NOT EXISTS
                (SELECT 1 FROM corporate_actions a WHERE a.instrument_id = p.instrument_id AND a.ex_date = p.date)""", (limit,))
    for instrument_id, day, move in rows:
        yield instrument_id, "big_move", day, f"Price moved {move:+.0%} on {day} with no split or dividend recorded"
