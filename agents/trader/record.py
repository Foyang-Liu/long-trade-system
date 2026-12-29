"""Reviews one signal of the service: within the limits, with its files, and with a run at the service that shows what
it cost."""
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import anthropic

from agents import AgentError
from agents.budget import Month, MonthUsedUp, Spending
from agents.run_log import RunLog
from agents.service import Service
from agents.settings import Settings
from agents.trader.review import Result, prompt_version, review_signal
from agents.trader.texts import review_text
from agents.trader.tools import WEB, Filings, TraderTools
from quant_service.advice.runs import RunResult

ERROR_LENGTH = 500  # Characters


@dataclass(frozen=True)
class Trader:
    """Everything that a review needs. Several reviews can use it at the same time."""
    settings: Settings
    service: Service
    client: anthropic.Anthropic
    filings: Filings
    clock: Callable[[], datetime]


def review_to_files(client: anthropic.Anthropic, settings: Settings, spending: Spending, tools: TraderTools,
                    path: Path, clock: Callable[[], datetime]) -> Result:
    """Writes the steps to `path`.jsonl and the review to `path`.txt."""
    month, name = Month(settings.spending_file, settings.agents), f"{path.parent.name}/{path.name}"
    month.start(name, clock())
    try:
        log = RunLog(path.with_name(f"{path.name}.jsonl"), clock)
        result = review_signal(client, settings.agents, spending, tools, clock().date(), log)
    finally:  # Also when you stop the program: what was spent must count.
        month.finish(name, clock(), spending.cost_usd)
    path.with_name(f"{path.name}.txt").write_text(review_text(tools.briefing, result, spending))
    return result


def review_run(trader: Trader, signal_id: int, key: str, folder: Path, save: bool, by_hand: bool = False,
               started: Callable[[int], None] = lambda run_id: None) -> tuple[Path, Result]:
    """Returns the text file and the result. `save`: hand the review in at the service, for your email.

    `started` hears the number of the run as soon as there is one.
    """
    settings, service = trader.settings, trader.service
    briefing = service.briefing(signal_id)
    run_id = service.start_run(key, settings.agents.model, prompt_version(), by_hand)
    started(run_id)
    as_of = date.fromisoformat(briefing["signal"]["date"])
    tools = TraderTools(briefing, run_id, trader.clock().date(), trader.filings,
                        lambda stock: service.stock(stock, as_of), WEB)
    path = folder / f"{signal_id}-{''.join(c for c in briefing['stock']['symbol'] if c.isalnum())}"
    spending = Spending(settings.agents.model, settings.agents.review_budget_usd)
    status, error = "failed", "It was stopped"
    try:
        result = review_to_files(trader.client, settings, spending, tools, path, trader.clock)
        if result.review and save:
            service.save_review(signal_id, result.review)
        status, error = "done" if result.review else "failed", result.error
    except MonthUsedUp:
        status, error = "gave_up", "The month's limit is reached"
        raise
    except Exception as problem:
        error = str(problem) if isinstance(problem, AgentError) else f"Unexpected error ({type(problem).__name__})"
        raise
    finally:
        service.finish_run(run_id, RunResult(
            status=status, error=error and error[:ERROR_LENGTH], input_tokens=spending.input_tokens,
            cached_tokens=spending.cached_tokens, output_tokens=spending.output_tokens, searches=spending.searches,
            cost_usd=spending.cost_usd))
    return path.with_name(f"{path.name}.txt"), result
