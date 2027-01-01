"""Reviews one signal of the service: within the limits, with its files, and with a run at the service that shows what
it cost."""
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import anthropic

from agents.accounts import counted, reported
from agents.budget import Month, Spending
from agents.run_log import RunLog
from agents.service import Service, StartedRun
from agents.settings import Settings
from agents.trader.review import Result, prompt_version, review_signal
from agents.trader.texts import review_text
from agents.trader.tools import WEB, Filings, TraderTools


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
    month = Month(settings.spending_file, settings.agents)
    with counted(month, f"{path.parent.name}/{path.name}", clock, spending):
        log = RunLog(path.with_name(f"{path.name}.jsonl"), clock)
        result = review_signal(client, settings.agents, spending, tools, clock().date(), log)
    path.with_name(f"{path.name}.txt").write_text(review_text(tools.briefing, result, spending))
    return result


def review_run(trader: Trader, signal_id: int, key: str, folder: Path, save: bool, by_hand: bool = False,
               started: Callable[[StartedRun], None] = lambda run: None) -> tuple[Path, Result]:
    """Returns the text file and the result. `save`: hand the review in at the service, for your email.

    `started` hears of the run as soon as there is one.
    """
    settings, service = trader.settings, trader.service
    briefing = service.briefing(signal_id)
    run = service.start_run(key, settings.agents.model, prompt_version(), by_hand)
    started(run)
    as_of = date.fromisoformat(briefing["signal"]["date"])
    tools = TraderTools(briefing, run.id, trader.clock().date(), trader.filings,
                        lambda stock: service.stock(stock, as_of), WEB)
    path = folder / f"{signal_id}-{''.join(c for c in briefing['stock']['symbol'] if c.isalnum())}"
    spending = Spending(settings.agents.model, settings.agents.review_budget_usd)
    with reported(service, run.id, spending) as ending:
        result = review_to_files(trader.client, settings, spending, tools, path, trader.clock)
        if result.review and save:
            service.save_review(signal_id, result.review)
        ending.status, ending.error = "done" if result.review else "failed", result.error
    return path.with_name(f"{path.name}.txt"), result
