"""One review of one signal, from the briefing to the checked result. Saving it is up to the caller."""
import hashlib
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import anthropic

from agents.budget import Spending
from agents.run_log import RunLog
from agents.runner import Assignment, Claude, run
from agents.trader.tools import WEB, TraderTools, definitions
from quant_service.advice.reviews import Review
from quant_service.config import AgentSettings
from quant_service.rules.engine import Side

INSTRUCTIONS = (Path(__file__).parent / "instructions.md").read_text()


@dataclass(frozen=True)
class Result:
    review: Review | None
    error: str | None  # Why there is no review.


def prompt_version() -> str:
    """Changes whenever the words that the Trader sees change, so that a change in quality can be traced."""
    seen = INSTRUCTIONS + json.dumps([definitions(side, WEB) for side in Side])
    return hashlib.sha256(seen.encode()).hexdigest()[:12]


def review_signal(client: anthropic.Anthropic, settings: AgentSettings, spending: Spending, tools: TraderTools,
                  today: date, log: RunLog) -> Result:
    signal, stock = tools.briefing["signal"], tools.briefing["stock"]
    task = (f"Today is {today.isoformat()}. Review this {signal['action']} signal for {stock['symbol']}, "
            f"{stock['name']}, from {signal['date']}.\n\nBriefing. Changes, shares and margins are fractions: "
            f"0.10 means 10%. null means not known.\n{json.dumps(tools.briefing)}")
    error = run(Claude(client, settings), Assignment(INSTRUCTIONS, task, tools), spending, log)
    return Result(tools.review, error)
