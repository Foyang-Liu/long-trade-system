"""Whether the program of an agent is alive. It reports here every minute."""
import sqlite3
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from quant_service.advice.runs import close_runs_of, mark_seen
from quant_service.config import AgentSettings, Config
from quant_service.roles import Role


class SignOfLife(BaseModel):
    model_config = ConfigDict(extra="forbid")
    spent_usd: Annotated[float, Field(ge=0, allow_inf_nan=False)]  # This month, by the program's own count.
    problem: Annotated[str, Field(max_length=500)] | None = None
    running: list[int] = []  # The runs it is working on now.
    started: bool = False
    stopped: bool = False


def save_sign_of_life(conn: sqlite3.Connection, agent: Role, sign: SignOfLife, now: datetime) -> None:
    time = now.isoformat()
    with conn:
        if sign.started:
            close_runs_of(conn, agent, now)
        mark_seen(conn, agent, sign.running, now)
        conn.execute(
            "INSERT INTO agent_programs (agent, started_at, seen_at, stopped_at, problem, spent_usd) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (agent) DO UPDATE SET "
            "started_at = CASE WHEN ? THEN excluded.started_at ELSE started_at END, seen_at = excluded.seen_at, "
            "stopped_at = excluded.stopped_at, problem = excluded.problem, spent_usd = excluded.spent_usd",
            (agent, time, time, time if sign.stopped else None, sign.problem, sign.spent_usd, sign.started))


def agent_program(conn: sqlite3.Connection, agent: Role) -> sqlite3.Row | None:
    """None if it was never started."""
    return conn.execute("SELECT * FROM agent_programs WHERE agent = ?", (agent,)).fetchone()


def rounds_expected(conn: sqlite3.Connection, config: Config) -> bool:
    """Whether research rounds start by themselves. On the free sample they would cost money and prove nothing."""
    return (config.mode == "full" and config.agents.find_rules
            and agent_program(conn, Role.RESEARCHER) is not None)


def reviews_expected(conn: sqlite3.Connection, settings: AgentSettings) -> bool:
    """Whether your email should wait for the Trader. Not if you never started it, or switched it off."""
    return settings.review_signals and agent_program(conn, Role.TRADER) is not None
