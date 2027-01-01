"""Keeps the count of what each run cost: in the agents' own file for the month, and at the service."""
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

from agents import AgentError
from agents.budget import Month, MonthUsedUp, Spending
from agents.service import Service
from quant_service.advice.runs import RunResult

ERROR_LENGTH = 500  # Characters


@dataclass
class Ending:
    """How a run ended. The one who does the work changes it."""
    status: str = "failed"
    error: str | None = "It was stopped"


@contextmanager
def counted(month: Month, name: str, clock: Callable[[], datetime], spending: Spending) -> Iterator[None]:
    """Raises MonthUsedUp if the run could go over the month's limit."""
    month.start(name, clock(), spending.limit_usd)
    try:
        yield
    finally:  # Also when you stop the program: what was spent must count.
        month.finish(name, clock(), spending.cost_usd)


@contextmanager
def reported(service: Service, run_id: int, spending: Spending) -> Iterator[Ending]:
    """Tells the service how the run ended, whatever happens."""
    ending = Ending()
    try:
        yield ending
    except MonthUsedUp:
        ending.status, ending.error = "gave_up", "The month's limit is reached"
        raise
    except Exception as problem:
        known = isinstance(problem, AgentError)
        ending.status = "failed"
        ending.error = str(problem) if known else f"Unexpected error ({type(problem).__name__})"
        raise
    finally:
        service.finish_run(run_id, RunResult(
            status=ending.status, error=ending.error and ending.error[:ERROR_LENGTH],
            input_tokens=spending.input_tokens, cached_tokens=spending.cached_tokens,
            output_tokens=spending.output_tokens, searches=spending.searches, cost_usd=spending.cost_usd))
