"""Strategies, their versions, and the only code that may change a version's status."""
import hashlib
import json
import sqlite3
from datetime import date, datetime
from enum import StrEnum

from quant_service.calendar import NEW_YORK
from quant_service.notifier.events import EventType, add_event
from quant_service.registry.checks import CheckResult
from quant_service.roles import Role
from quant_service.rules.spec import Rule


class Status(StrEnum):
    DRAFT = "draft"
    TESTING = "testing"
    FAILED = "failed"
    PAPER = "paper"
    LIVE = "live"
    RETIRED = "retired"


class ExperimentStatus(StrEnum):
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"  # It stopped. A rule that did not pass its checks is DONE.


MOVES: dict[Status, set[Status]] = {
    Status.DRAFT: {Status.TESTING},
    Status.TESTING: {Status.PAPER, Status.FAILED},
    Status.PAPER: {Status.LIVE, Status.RETIRED},
    Status.LIVE: {Status.RETIRED},
    Status.FAILED: set(),
    Status.RETIRED: set(),
}


class NotAllowed(Exception):
    """The request does not fit the version's current status or the limits."""


def rule_hash(rule: Rule) -> str:
    """Two rules that trade the same way have the same hash, whatever they are called."""
    content = rule.model_dump(mode="json", exclude={"strategy", "idea"})
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def known_version(conn: sqlite3.Connection, rule: Rule) -> sqlite3.Row | None:
    """The version that already has this rule."""
    known = conn.execute("SELECT * FROM strategy_versions WHERE rule_hash = ?", (rule_hash(rule),)).fetchone()
    if known and known["strategy_id"] != rule.strategy:
        raise NotAllowed(f"This is the same rule as {known['strategy_id']} version {known['version']}")
    return known


def register(conn: sqlite3.Connection, rule: Rule, now: datetime, by: Role = Role.OWNER) -> sqlite3.Row:
    """Find this rule's version, or save it as a new draft."""
    known = known_version(conn, rule)
    if known:
        return known
    with conn:
        conn.execute("INSERT OR IGNORE INTO strategies VALUES (?, ?, ?, ?)",
                     (rule.strategy, rule.market, rule.idea, now.isoformat()))
        number, = conn.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM strategy_versions WHERE strategy_id = ?",
                               (rule.strategy,)).fetchone()
        version_id = conn.execute(
            "INSERT INTO strategy_versions (strategy_id, version, rule, rule_hash, created_at) VALUES (?, ?, ?, ?, ?)",
            (rule.strategy, number, rule.model_dump_json(), rule_hash(rule), now.isoformat())).lastrowid
        _history(conn, version_id, None, Status.DRAFT, "Created", by, now)
    return get_version(conn, version_id)


def get_version(conn: sqlite3.Connection, version_id: int) -> sqlite3.Row:
    return conn.execute("SELECT * FROM strategy_versions WHERE id = ?", (version_id,)).fetchone()


def created_by(conn: sqlite3.Connection, version_id: int) -> str:
    return conn.execute("SELECT changed_by FROM strategy_status_history WHERE version_id = ? AND from_status IS NULL",
                        (version_id,)).fetchone()[0]


def find_version(conn: sqlite3.Connection, strategy: str, number: int | None = None) -> sqlite3.Row:
    """One version of a strategy. By default the newest."""
    row = conn.execute("SELECT * FROM strategy_versions WHERE strategy_id = ? AND version = COALESCE(?, version) "
                       "ORDER BY version DESC LIMIT 1", (strategy, number)).fetchone()
    if row is None:
        raise NotAllowed(f"No strategy {strategy}" + (f" with version {number}" if number else "") + ". See: quant strategies")
    return row


def change_status(conn: sqlite3.Connection, version_id: int, to: Status, reason: str, by: str, now: datetime) -> None:
    """Also saves the event that tells you about it. Runs inside the caller's transaction."""
    version = get_version(conn, version_id)
    now_is = version["status"]
    if to not in MOVES[now_is]:
        raise NotAllowed(f"A version that is '{now_is}' cannot become '{to}'")
    conn.execute("UPDATE strategy_versions SET status = ? WHERE id = ?", (to, version_id))
    _history(conn, version_id, now_is, to, reason, by, now)
    add_event(conn, EventType.STATUS_CHANGED, {"strategy": version["strategy_id"], "version": version["version"],
                                               "from": now_is, "to": to, "reason": reason}, now)


def trial_began(conn: sqlite3.Connection, version_id: int) -> date:
    """The New York date on which a version was put on paper."""
    changed_at, = conn.execute("SELECT MAX(changed_at) FROM strategy_status_history WHERE version_id = ? AND to_status = ?",
                               (version_id, Status.PAPER)).fetchone()
    return datetime.fromisoformat(changed_at).astimezone(NEW_YORK).date()


def submissions(conn: sqlite3.Connection, strategy: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM strategy_status_history h JOIN strategy_versions v ON v.id = h.version_id "
                        "WHERE v.strategy_id = ? AND h.to_status = 'testing'", (strategy,)).fetchone()[0]


def retire(conn: sqlite3.Connection, strategy: str, reason: str, now: datetime, number: int | None = None) -> sqlite3.Row:
    version = find_version(conn, strategy, number)
    with conn:
        change_status(conn, version["id"], Status.RETIRED, reason, "owner", now)
    return get_version(conn, version["id"])


def _history(conn: sqlite3.Connection, version_id: int, before: str | None, after: str, reason: str, by: str,
             now: datetime) -> None:
    conn.execute("INSERT INTO strategy_status_history (version_id, from_status, to_status, reason, changed_by, changed_at) "
                 "VALUES (?, ?, ?, ?, ?, ?)", (version_id, before, after, reason, by, now.isoformat()))


# Reading, for the web pages and the API

def all_versions(conn: sqlite3.Connection, status: str | None = None) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT v.id, v.strategy_id, v.version, v.status, v.chosen_params, v.created_at, s.market, s.idea FROM strategy_versions v "
        "JOIN strategies s ON s.id = v.strategy_id WHERE v.status = COALESCE(?, v.status) ORDER BY v.strategy_id, v.version DESC",
        (status,)).fetchall()


def describe(conn: sqlite3.Connection, strategy: str) -> tuple[sqlite3.Row, list[dict]] | None:
    """A strategy, and its versions with their runs, newest checks and status history."""
    row = conn.execute("SELECT * FROM strategies WHERE id = ?", (strategy,)).fetchone()
    if row is None:
        return None
    versions = conn.execute("SELECT * FROM strategy_versions WHERE strategy_id = ? ORDER BY version DESC", (strategy,))
    return row, [{**dict(v), "experiments": experiments(conn, v["id"]), "checks": newest_checks(conn, v["id"]),
                  "history": conn.execute("SELECT * FROM strategy_status_history WHERE version_id = ? ORDER BY id",
                                          (v["id"],)).fetchall()} for v in versions]


def experiments(conn: sqlite3.Connection, version_id: int) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM experiments WHERE version_id = ? ORDER BY id DESC", (version_id,)).fetchall()


def newest_checks(conn: sqlite3.Connection, version_id: int) -> list[CheckResult]:
    newest = conn.execute("SELECT MAX(experiment_id) FROM check_results WHERE version_id = ?", (version_id,)).fetchone()[0]
    return checks_of(conn, newest)


def checks_of(conn: sqlite3.Connection, experiment_id: int | None) -> list[CheckResult]:
    rows = conn.execute("SELECT * FROM check_results WHERE experiment_id = ? ORDER BY id", (experiment_id,))
    return [CheckResult(r["check_name"], r["value"], r["pass_mark"], bool(r["passed"])) for r in rows]
