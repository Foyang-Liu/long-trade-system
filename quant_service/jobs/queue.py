"""The list of jobs. Every job has a unique key, so asking for it twice does nothing."""
import json
import sqlite3
from collections.abc import Iterable
from datetime import datetime, timedelta
from enum import StrEnum


class JobKind(StrEnum):
    DAILY = "daily"    # Download, check, and scan.
    BACKUP = "backup"
    WEEKLY = "weekly"  # The summary email.
    TRAIN = "train"
    FINAL = "final"    # The final test of a strategy.


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"  # Given up, or cancelled.


RESEARCH = (JobKind.TRAIN, JobKind.FINAL)
BUSY = (JobStatus.QUEUED, JobStatus.RUNNING)


def add_job(conn: sqlite3.Connection, key: str, kind: JobKind, payload: dict, now: datetime) -> None:
    with conn:
        conn.execute("INSERT OR IGNORE INTO jobs (key, kind, payload, status, next_try_at, created_at) VALUES (?, ?, ?, 'queued', ?, ?)",
                     (key, kind, json.dumps(payload), now.isoformat(), now.isoformat()))


def start_next(conn: sqlite3.Connection, now: datetime) -> sqlite3.Row | None:
    """Take the oldest job that is due."""
    job = conn.execute("SELECT id FROM jobs WHERE status = 'queued' AND next_try_at <= ? ORDER BY id LIMIT 1", (now.isoformat(),)).fetchone()
    if job is None:
        return None
    with conn:
        conn.execute("UPDATE jobs SET status = 'running', attempts = attempts + 1, started_at = ? WHERE id = ?", (now.isoformat(), job["id"]))
    return get_job(conn, job["id"])


def finish(conn: sqlite3.Connection, job_id: int, now: datetime) -> None:
    with conn:
        conn.execute("UPDATE jobs SET status = 'done', error = NULL, finished_at = ? WHERE id = ?", (now.isoformat(), job_id))


def fail(conn: sqlite3.Connection, job_id: int, error: str, now: datetime, try_again_after: timedelta | None,
         crashed: bool = False) -> None:
    """Put the job back in the queue, or give up if `try_again_after` is None."""
    with conn:
        conn.execute("UPDATE jobs SET status = ?, error = ?, next_try_at = ?, finished_at = ?, crashes = crashes + ? WHERE id = ?",
                     ("queued" if try_again_after else "failed", error, (now + (try_again_after or timedelta())).isoformat(),
                      now.isoformat(), crashed, job_id))


def try_again(conn: sqlite3.Connection, key: str, now: datetime) -> None:
    """You asked for this job by hand, so start its tries from zero."""
    with conn:
        conn.execute("UPDATE jobs SET status = 'queued', attempts = 0, crashes = 0, next_try_at = ? WHERE key = ? AND status != 'done'", (now.isoformat(), key))


def recover(conn: sqlite3.Connection, tries: int, now: datetime) -> None:
    """Only one worker runs at a time, so a job that still counts as running before it starts was interrupted."""
    with conn:
        conn.execute("UPDATE jobs SET status = CASE WHEN crashes + 1 < ? THEN 'queued' ELSE 'failed' END, crashes = crashes + 1, error = 'Interrupted', "
                     "next_try_at = ?, finished_at = ? WHERE status = 'running'", (tries, now.isoformat(), now.isoformat()))


def cancel(conn: sqlite3.Connection, job_ids: Iterable[int], why: str, now: datetime) -> None:
    """Only jobs that have not started. Runs inside the caller's transaction."""
    conn.executemany("UPDATE jobs SET status = 'failed', error = ?, finished_at = ? WHERE id = ? AND status = 'queued'",
                     [(why, now.isoformat(), job_id) for job_id in job_ids])


def get_job(conn: sqlite3.Connection, job_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


def last_job(conn: sqlite3.Connection, kind: JobKind) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM jobs WHERE kind = ? ORDER BY id DESC LIMIT 1", (kind,)).fetchone()
