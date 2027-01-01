"""The Researcher's monthly rounds: when they start and end, what may be done in one, and what was noted.

The limits hold for all strategies together, so a new name for a rule gives no extra tries.
See docs/agents-design.md, sections 4.1 and 4.2.
"""
import json
import sqlite3
from datetime import datetime, time, timedelta
from enum import StrEnum
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quant_service.advice import LimitReached, Refused, RoundOver
from quant_service.advice.fields import Link, OneLine
from quant_service.calendar import NEW_YORK
from quant_service.config import Config
from quant_service.jobs.queue import BUSY, RESEARCH, JobKind, add_job, cancel
from quant_service.notifier.events import FOR_RESEARCHER, EventType, add_event, expire_events
from quant_service.registry import store
from quant_service.registry.experiments import check_can_submit, check_can_train
from quant_service.roles import Role
from quant_service.rules.spec import Rule, parse_rule

NEW_STRATEGIES, TRAINING_RUNS, FINAL_TESTS = 2, 6, 1  # In one round.
FINAL_TESTS_A_YEAR = 4  # Yours count too, because each one uses the reserved years.
YEAR = timedelta(days=365)
SATURDAY = 5
SUNDAY_EVENING = time(18)  # New York time. The next scan is due on Monday night.
SHORTEST_ROUND = timedelta(hours=6)  # With less time left, it starts a week later.
PRACTICE_ROUND = timedelta(days=1)
NOTE_LENGTH, REPORT_LENGTH, REASON_LENGTH = 1_000, 2_000, 500  # Characters
MOST_SOURCES = 5


class NoteKind(StrEnum):
    IDEA = "idea"
    LESSON = "lesson"
    FACTOR_WISH = "factor_wish"  # A new factor needs code, so only you can add it.


class NewNote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: NoteKind
    text: Annotated[str, OneLine, Field(min_length=1, max_length=NOTE_LENGTH)]
    sources: Annotated[list[Link], Field(max_length=MOST_SOURCES)] = []
    version_id: int | None = None

    @model_validator(mode="after")
    def idea_has_a_source(self) -> Self:
        if self.kind == NoteKind.IDEA and not self.sources:
            raise ValueError("An idea needs the link of at least one page with research about it")
        return self


class RoundEnd(BaseModel):
    """Either the Researcher's report, or why the round could not be finished."""
    model_config = ConfigDict(extra="forbid")
    report: Annotated[str, OneLine, Field(min_length=1, max_length=REPORT_LENGTH)] | None = None
    unfinished_because: Annotated[str, OneLine, Field(min_length=1, max_length=REASON_LENGTH)] | None = None

    @model_validator(mode="after")
    def one_of_both(self) -> Self:
        if (self.report is None) == (self.unfinished_because is None):
            raise ValueError("Give either report or unfinished_because")
        return self


# When rounds start and end

def open_due_round(conn: sqlite3.Connection, now: datetime) -> None:
    """On the first weekend of the month. If the machine was off, or not all day, on a later one."""
    local = now.astimezone(NEW_YORK)
    saturday = local.date() - timedelta(days=local.weekday() - SATURDAY)
    ends_at = datetime.combine(saturday + timedelta(days=1), SUNDAY_EVENING, NEW_YORK)
    if local.weekday() < SATURDAY or ends_at - now < SHORTEST_ROUND or open_round(conn):
        return
    name = saturday.strftime("%Y-%m")
    if conn.execute("SELECT 1 FROM research_rounds WHERE name = ?", (name,)).fetchone() is None:
        _open(conn, name, now, ends_at.astimezone(now.tzinfo), is_practice=False)


def open_practice_round(conn: sqlite3.Connection, now: datetime) -> sqlite3.Row:
    """Only for the practice copy. It ends the one before."""
    before = open_round(conn)
    if before:
        close_round(conn, before["id"], RoundEnd(unfinished_because="A new practice round was started"), now)
    _open(conn, f"{now:%Y-%m-%d %H:%M:%S}", now, now + PRACTICE_ROUND, is_practice=True)
    return open_round(conn)


def close_late_round(conn: sqlite3.Connection, now: datetime) -> None:
    current = open_round(conn)
    if current and datetime.fromisoformat(current["ends_at"]) <= now:
        close_round(conn, current["id"], RoundEnd(unfinished_because="Its time was over"), now)


def close_round(conn: sqlite3.Connection, round_id: int, end: RoundEnd, now: datetime) -> None:
    """You get an email about it. What still waited for the Researcher is no longer of use."""
    current = open_round(conn)
    if current is None or current["id"] != round_id:
        raise RoundOver("This research round is over")
    waiting = [job["id"] for job in round_jobs(conn, round_id)]
    with conn:
        conn.execute("UPDATE research_rounds SET status = 'closed', report = ?, unfinished_because = ?, closed_at = ? "
                     "WHERE id = ?", (end.report, end.unfinished_because, now.isoformat(), round_id))
        expire_events(conn, Role.RESEARCHER, FOR_RESEARCHER)
        cancel(conn, waiting, "The research round ended", now)
        add_event(conn, EventType.ROUND_CLOSED, {"round_id": round_id}, now)


def _open(conn: sqlite3.Connection, name: str, now: datetime, ends_at: datetime, is_practice: bool) -> None:
    with conn:
        round_id = conn.execute("INSERT INTO research_rounds (name, is_practice, started_at, ends_at) VALUES (?, ?, ?, ?)",
                                (name, is_practice, now.isoformat(), ends_at.isoformat())).lastrowid
        add_event(conn, EventType.RESEARCH_DUE, {"round_id": round_id}, now, Role.RESEARCHER)


def open_round(conn: sqlite3.Connection) -> sqlite3.Row | None:
    """Its time can be over already: the daily service closes it a moment later, or when the Mac wakes up."""
    return conn.execute("SELECT * FROM research_rounds WHERE status = 'open'").fetchone()


def round_to_work_in(conn: sqlite3.Connection, now: datetime) -> sqlite3.Row:
    current = open_round(conn)
    if current is None:
        raise RoundOver("No research round is open")
    if datetime.fromisoformat(current["ends_at"]) <= now:
        raise RoundOver("The time of this research round is over")
    return current


# What the Researcher does in a round. The API answers one request after the other, so two of them can never both take
# the last of a limit.

def round_jobs(conn: sqlite3.Connection, round_id: int) -> list[sqlite3.Row]:
    """The training runs and final tests that were started in this round."""
    return conn.execute("SELECT id, kind, status, error, json_extract(payload, '$.version_id') AS version_id FROM jobs "
                        "WHERE kind IN (?, ?) AND json_extract(payload, '$.round_id') = ? ORDER BY id",
                        (*RESEARCH, round_id)).fetchall()


def is_busy(conn: sqlite3.Connection, round_id: int) -> bool:
    """A training run or a final test has not ended yet."""
    return any(job["status"] in BUSY for job in round_jobs(conn, round_id))


def what_is_left(conn: sqlite3.Connection, current: sqlite3.Row, now: datetime) -> dict[str, int]:
    kinds = [job["kind"] for job in round_jobs(conn, current["id"])]
    this_year = conn.execute("SELECT COUNT(DISTINCT version_id) FROM experiments "
                             "WHERE kind = 'final' AND NOT is_practice AND started_at >= ?", ((now - YEAR).isoformat(),)).fetchone()[0]
    return {"new_strategies": NEW_STRATEGIES - _new_strategies(conn, current),
            "training_runs": TRAINING_RUNS - kinds.count(JobKind.TRAIN),
            "final_tests": max(min(FINAL_TESTS - kinds.count(JobKind.FINAL), FINAL_TESTS_A_YEAR - this_year), 0)}


def save_note(conn: sqlite3.Connection, note: NewNote, now: datetime) -> dict:
    current = round_to_work_in(conn, now)
    if note.version_id is not None:
        _version(conn, note.version_id)
    with conn:
        note_id = conn.execute(
            "INSERT INTO research_notes (round_id, version_id, kind, text, sources, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (current["id"], note.version_id, note.kind, note.text, json.dumps(note.sources), now.isoformat())).lastrowid
    return next(saved for saved in notes(conn, current["id"]) if saved["id"] == note_id)


def notes(conn: sqlite3.Connection, round_id: int) -> list[dict]:
    rows = conn.execute("SELECT id, version_id, kind, text, sources, created_at FROM research_notes WHERE round_id = ? "
                        "ORDER BY id", (round_id,))
    return [{**dict(row), "sources": json.loads(row["sources"])} for row in rows]


def save_draft(conn: sqlite3.Connection, role: Role, text: str, now: datetime) -> sqlite3.Row:
    """A new strategy, or the next version of the one with this name. The same rule again gives the same version."""
    rule = parse_rule(text)
    if role == Role.RESEARCHER and store.known_version(conn, rule) is None:
        _check_new_draft(conn, rule, now)
    return store.register(conn, rule, now, role)


def _check_new_draft(conn: sqlite3.Connection, rule: Rule, now: datetime) -> None:
    current = round_to_work_in(conn, now)
    left = what_is_left(conn, current, now)
    if not left["training_runs"]:
        raise LimitReached(f"All {TRAINING_RUNS} training runs of this round are used")
    if conn.execute("SELECT 1 FROM strategies WHERE id = ?", (rule.strategy,)).fetchone():
        return
    if not left["new_strategies"]:
        raise LimitReached(f"This round already has {NEW_STRATEGIES} new strategies")
    if _ideas(conn, current) <= _new_strategies(conn, current):
        raise Refused("Save the idea behind this strategy first. Each new strategy needs an idea of its own")


def start_training(conn: sqlite3.Connection, role: Role, version_id: int, now: datetime) -> sqlite3.Row:
    """The daily service does it in the background. Returns the job."""
    check_can_train(_version(conn, version_id))
    return _start(conn, JobKind.TRAIN, version_id, _round_of_job(conn, role, now), now)


def start_final_test(conn: sqlite3.Connection, config: Config, role: Role, version_id: int,
                     now: datetime) -> sqlite3.Row:
    """Cannot be undone. A rule that would fail is refused here already, so that it does not use up the limit."""
    version = _version(conn, version_id)
    current = _round_of_job(conn, role, now)
    if current and store.created_by(conn, version_id) != Role.RESEARCHER:
        raise Refused("Only a rule that you made yourself. The others are the owner's to submit")
    check_can_submit(conn, config, version)
    return _start(conn, JobKind.FINAL, version_id, current, now)


def _round_of_job(conn: sqlite3.Connection, role: Role, now: datetime) -> sqlite3.Row | None:
    """None if you start it yourself: the limits of a round are the Researcher's."""
    if role != Role.RESEARCHER:
        return None
    current = round_to_work_in(conn, now)
    if is_busy(conn, current["id"]):
        raise Refused("A training run or a final test is still busy. Wait for its result")
    return current


def _start(conn: sqlite3.Connection, kind: JobKind, version_id: int, current: sqlite3.Row | None,
           now: datetime) -> sqlite3.Row:
    if current:
        name = {JobKind.TRAIN: "training_runs", JobKind.FINAL: "final_tests"}[kind]
        if not what_is_left(conn, current, now)[name]:
            raise LimitReached(f"No {name.replace('_', ' ')} are left. A round may have {TRAINING_RUNS} training runs "
                               f"and {FINAL_TESTS} final test, and a year {FINAL_TESTS_A_YEAR} final tests")
    earlier = conn.execute("SELECT * FROM jobs WHERE kind = ? AND json_extract(payload, '$.version_id') = ? ORDER BY id",
                           (kind, version_id)).fetchall()
    if earlier and earlier[-1]["status"] in BUSY:
        raise Refused("This is already busy")
    key = f"{kind}:{version_id}:{len(earlier) + 1}"
    add_job(conn, key, kind, {"version_id": version_id, "round_id": current and current["id"]}, now)
    return conn.execute("SELECT * FROM jobs WHERE key = ?", (key,)).fetchone()


def tell_researcher(conn: sqlite3.Connection, now: datetime) -> None:
    """One event for each training run and final test of the open round that ended, also if it was given up."""
    current = open_round(conn)
    if current is None:
        return
    told = {row[0] for row in conn.execute("SELECT json_extract(payload, '$.job_id') FROM events WHERE type = ?",
                                           (EventType.EXPERIMENT_FINISHED,))}
    with conn:
        for job in round_jobs(conn, current["id"]):
            if job["status"] not in BUSY and job["id"] not in told:
                add_event(conn, EventType.EXPERIMENT_FINISHED, {"round_id": current["id"], "job_id": job["id"]}, now,
                          Role.RESEARCHER)


def _version(conn: sqlite3.Connection, version_id: int) -> sqlite3.Row:
    version = store.get_version(conn, version_id)
    if version is None:
        raise Refused(f"There is no version with the number {version_id}")
    return version


def _ideas(conn: sqlite3.Connection, current: sqlite3.Row) -> int:
    return sum(note["kind"] == NoteKind.IDEA for note in notes(conn, current["id"]))


def _new_strategies(conn: sqlite3.Connection, current: sqlite3.Row) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM strategy_status_history h JOIN strategy_versions v ON v.id = h.version_id "
        "WHERE h.from_status IS NULL AND h.changed_by = ? AND v.version = 1 AND h.changed_at >= ?",
        (Role.RESEARCHER, current["started_at"])).fetchone()[0]
