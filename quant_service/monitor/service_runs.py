"""Remembers when the daily service started and stopped, so that a crash can be seen afterwards."""
import sqlite3
from datetime import datetime


def service_started(conn: sqlite3.Connection, now: datetime) -> int:
    last = last_service_run(conn)
    crashed = last is not None and last["stopped_at"] is None
    with conn:
        return conn.execute("INSERT INTO service_runs (started_at, heartbeat_at, after_crash) VALUES (?, ?, ?)",
                            (now.isoformat(), now.isoformat(), crashed)).lastrowid


def heartbeat(conn: sqlite3.Connection, run_id: int, now: datetime) -> None:
    with conn:
        conn.execute("UPDATE service_runs SET heartbeat_at = ? WHERE id = ?", (now.isoformat(), run_id))


def service_stopped(conn: sqlite3.Connection, run_id: int, now: datetime) -> None:
    with conn:
        conn.execute("UPDATE service_runs SET stopped_at = ? WHERE id = ?", (now.isoformat(), run_id))


def last_service_run(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM service_runs ORDER BY id DESC LIMIT 1").fetchone()


def first_service_start(conn: sqlite3.Connection) -> datetime | None:
    first = conn.execute("SELECT MIN(started_at) FROM service_runs").fetchone()[0]
    return datetime.fromisoformat(first) if first else None


def restarts_since(conn: sqlite3.Connection, since: datetime) -> int:
    return conn.execute("SELECT COUNT(*) FROM service_runs WHERE after_crash = 1 AND started_at >= ?",
                        (since.isoformat(),)).fetchone()[0]
