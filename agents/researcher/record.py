"""One run of the Researcher: within the limits, with a log file, and with a run at the service that shows its cost."""
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import anthropic

from agents.accounts import counted, reported
from agents.budget import Month, NextRequest, Spending
from agents.researcher.service import ResearchService, WaitingResearch
from agents.researcher.tools import MOST_PAGES, MOST_SEARCHES, PDF_TOKENS, WEB, ResearchTools, definitions
from agents.run_log import RunLog
from agents.runner import MOST_OUTPUT, Assignment, Claude, run
from agents.service import StartedRun
from agents.settings import Settings

INSTRUCTIONS = (Path(__file__).parent / "instructions.md").read_text()


@dataclass(frozen=True)
class Researcher:
    """Everything that a run needs."""
    settings: Settings
    service: ResearchService
    client: anthropic.Anthropic
    clock: Callable[[], datetime]


@dataclass(frozen=True)
class Result:
    outcome: str
    error: str | None = None  # Why the run failed.


def prompt_version() -> str:
    """Changes whenever the words that the Researcher sees change."""
    return hashlib.sha256((INSTRUCTIONS + json.dumps(definitions(WEB))).encode()).hexdigest()[:12]


def research_run(researcher: Researcher, work: WaitingResearch, folder: Path,
                 started: Callable[[StartedRun], None] = lambda run: None) -> Result:
    """The next step of the round. It does nothing if the round is over, or if a training run is still busy: its end
    gives a new event."""
    settings, service, clock = researcher.settings, researcher.service, researcher.clock
    briefing = service.research_briefing()
    current = briefing["round"]
    if current is None or current["id"] != work.round_id:
        return Result("the round is over")
    if current["is_busy"]:
        return Result("a training run or a final test is busy")
    begun = service.start_run(f"research:{work.round_id}-{work.event_id}", settings.agents.model, prompt_version(),
                              round_id=work.round_id)
    started(begun)
    task = (f"Today is {clock().date().isoformat()}. This is the next run of the research round {current['name']}. "
            f"{_what_now(current)}\n\nBriefing. Returns and shares are fractions: 0.10 means 10%. null means not "
            f"known.\n{json.dumps(briefing)}")
    tools = ResearchTools(work.round_id, service, _affordable_web(settings.agents.model, begun.most_usd, task))
    spending, name = Spending(settings.agents.model, begun.most_usd), f"{work.round_id}-{work.event_id}"
    with (reported(service, begun.id, spending) as ending,
          counted(Month(settings.spending_file, settings.agents), f"{folder.name}/{name}", clock, spending)):
        error = run(Claude(researcher.client, settings.agents), Assignment(INSTRUCTIONS, task, tools), spending,
                    RunLog(folder / f"{name}.jsonl", clock))
        ending.status, ending.error = "failed" if error else "done", error
    return Result(tools.outcome, error)


def _what_now(current: dict) -> str:
    if current["newest_result"]:
        return "The newest result is there. Decide what it means and what to do next."
    if current["training_runs_and_final_tests"]:
        return "The last training could not be finished. Its error is in the briefing. Go on with another rule."
    return "Nothing was trained yet in this round."


def _affordable_web(model: str, limit_usd: float, task: str) -> list[dict]:
    """The program counts every search and page that is still allowed as if it were used. With little left for the round,
    that alone would stop the run, so it goes on without the web."""
    first = Spending(model, limit_usd)
    first.add_text(INSTRUCTIONS + json.dumps(definitions(WEB)) + task)
    return WEB if first.allows(NextRequest(MOST_OUTPUT, MOST_SEARCHES, MOST_PAGES, PDF_TOKENS)) else []
