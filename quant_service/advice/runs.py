"""The record of every agent run and its cost, and the limit on what the agents may spend in a month."""
import sqlite3
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from quant_service.advice import AlreadyDone, BudgetUsedUp, Refused, TriedEnough
from quant_service.config import AgentSettings
from quant_service.roles import Role

MOST_PAID_TRIES = 3  # A failure before anything was paid, such as no internet, does not count.

Count = Annotated[int, Field(ge=0)]


class NewRun(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: Annotated[str, Field(pattern=r"^[a-z]+:[0-9-]{1,20}$")]  # What the work is, such as review:812.
    model: Annotated[str, Field(min_length=1, max_length=100)]
    prompt_version: Annotated[str, Field(min_length=1, max_length=100)]
    by_hand: bool = False  # You asked for one more try.


class RunResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["done", "failed", "gave_up"]
    input_tokens: Count | None = None  # None: not known, because the run was cut off.
    cached_tokens: Count | None = None
    output_tokens: Count | None = None
    searches: Count | None = None
    cost_usd: Annotated[float, Field(ge=0, allow_inf_nan=False)]  # If it is not known, the most it may be.
    error: Annotated[str, Field(max_length=500)] | None = None


def start_run(conn: sqlite3.Connection, agent: Role, run: NewRun, now: datetime, settings: AgentSettings) -> dict:
    """Refused if the work is done or busy, or if this run could go over the month's budget."""
    with conn:
        conn.execute("BEGIN IMMEDIATE")  # So that two runs cannot both take the last of the budget.
        _close_lost_runs(conn, now, settings)
        earlier = conn.execute("SELECT status, cost_usd FROM agent_runs WHERE key = ?", (run.key,)).fetchall()
        if any(row["status"] == "done" for row in earlier):
            raise AlreadyDone(f"The run {run.key} is already done")
        if any(row["status"] == "running" for row in earlier):
            raise Refused(f"The run {run.key} is already running")
        if not run.by_hand and sum(row["cost_usd"] > 0 for row in earlier) >= MOST_PAID_TRIES:
            raise TriedEnough(f"The run {run.key} failed {MOST_PAID_TRIES} times")
        spent = spent_this_month(conn, now)
        if spent + settings.review_budget_usd > settings.monthly_budget_usd:
            raise BudgetUsedUp(f"The agents used {spent:.2f} of {settings.monthly_budget_usd:.2f} USD this month. "
                               "What is left is not enough for another run")
        run_id = conn.execute(
            "INSERT INTO agent_runs (key, agent, attempt, model, prompt_version, cost_usd, started_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (run.key, agent, len(earlier) + 1, run.model, run.prompt_version, settings.review_budget_usd,
             now.isoformat())).lastrowid
    return _get(conn, run_id)


def finish_run(conn: sqlite3.Connection, agent: Role, run_id: int, result: RunResult, now: datetime) -> dict:
    with conn:
        changed = conn.execute(
            "UPDATE agent_runs SET status = :status, input_tokens = :input_tokens, cached_tokens = :cached_tokens, "
            "output_tokens = :output_tokens, searches = :searches, cost_usd = :cost_usd, error = :error, "
            "finished_at = :now WHERE id = :id AND agent = :agent AND status = 'running'",
            {**result.model_dump(), "now": now.isoformat(), "id": run_id, "agent": agent}).rowcount
    if not changed:
        raise Refused(f"There is no running run {run_id} of yours")
    return _get(conn, run_id)


def running_run(conn: sqlite3.Connection, agent: Role, run_id: int, key: str) -> bool:
    return conn.execute("SELECT 1 FROM agent_runs WHERE id = ? AND agent = ? AND key = ? AND status = 'running'",
                        (run_id, agent, key)).fetchone() is not None


def spent_this_month(conn: sqlite3.Connection, now: datetime) -> float:
    """In US dollars, by UTC month. A run that has not ended counts with the most it may cost."""
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM agent_runs WHERE started_at >= ?",
                        (start.isoformat(),)).fetchone()[0]


def list_runs(conn: sqlite3.Connection, limit: int = 200) -> list[dict]:
    return [dict(row) for row in conn.execute("SELECT * FROM agent_runs ORDER BY id DESC LIMIT ?", (limit,))]


def mark_seen(conn: sqlite3.Connection, agent: Role, run_ids: Iterable[int], now: datetime) -> None:
    """The agent's program says that it is working on these. Runs inside the caller's transaction."""
    conn.executemany("UPDATE agent_runs SET seen_at = ? WHERE id = ? AND agent = ? AND status = 'running'",
                     [(now.isoformat(), run_id, agent) for run_id in run_ids])


def close_runs_of(conn: sqlite3.Connection, agent: Role, now: datetime) -> None:
    """The agent's program started again, so nobody works on its runs any more. One that you started by hand was never
    marked as seen, and goes on. Runs inside the caller's transaction."""
    _close(conn, conn.execute("SELECT id FROM agent_runs WHERE status = 'running' AND seen_at IS NOT NULL "
                              "AND agent = ?",
                              (agent,)).fetchall(), now)


def _close_lost_runs(conn: sqlite3.Connection, now: datetime, settings: AgentSettings) -> None:
    """A run past its time limit was cut off. A laptop can sleep in the middle of a run, so what counts is when its
    program last said that it is working on it."""
    oldest = now - timedelta(minutes=settings.run_minutes)
    _close(conn, conn.execute("SELECT id FROM agent_runs WHERE status = 'running' "
                              "AND COALESCE(seen_at, started_at) < ?",
                              (oldest.isoformat(),)).fetchall(), now)


def _close(conn: sqlite3.Connection, runs: Iterable[sqlite3.Row], now: datetime) -> None:
    """What such a run really used is unknown. So the most it may cost stays counted, and its tokens stay empty. If its
    review was already saved, the work is done."""
    conn.executemany(
        "UPDATE agent_runs SET error = 'It ended without a result', finished_at = ?, "
        "status = CASE WHEN id IN (SELECT run_id FROM trader_reviews) THEN 'done' ELSE 'failed' END WHERE id = ?",
        [(now.isoformat(), run["id"]) for run in runs])


def _get(conn: sqlite3.Connection, run_id: int) -> dict:
    return dict(conn.execute("SELECT * FROM agent_runs WHERE id = ?", (run_id,)).fetchone())
