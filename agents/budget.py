"""What the agents cost, and their limits. Prices from https://platform.claude.com/docs/en/about-claude/pricing."""
import fcntl
import json
import math
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from anthropic.types import Usage

from agents import AgentError
from quant_service.config import AgentSettings

SEARCH_USD = 0.01
SEARCH_TOKENS = 10_000  # The results of one web search. A high guess: the first real reviews had about 8,000.
CHARACTERS_PER_TOKEN = 2.5  # A low guess, so that the tokens are never too few. Real filings had 2.7.


@dataclass(frozen=True)
class Price:
    """US dollars per million tokens."""
    read: float
    stored: float  # Read, and also kept for 5 minutes to be read again.
    read_again: float
    written: float


@dataclass(frozen=True)
class ModelPrice:
    normal: Price
    long: Price | None = None  # For a request with more than LONG tokens.


LONG = 100_000
PRICES = {  # Checked on 2026-12-26.
    "claude-haiku-5-5": ModelPrice(Price(0.10, 0.125, 0.01, 0.50), Price(0.50, 0.625, 0.05, 2.50)),
    "claude-sonnet-5-6": ModelPrice(Price(2, 2.50, 0.10, 10)),
    "claude-opus-5-6": ModelPrice(Price(4, 5, 0.20, 20)),
}


def price_of(model: str) -> ModelPrice:
    if model not in PRICES:
        raise AgentError(f"The price of {model} is not known, so its cost cannot be limited. Known models: "
                         f"{', '.join(PRICES)}. Correct config.yaml, or add the price to agents/budget.py")
    return PRICES[model]


@dataclass(frozen=True)
class NextRequest:
    """The most that one request can use, apart from what is already in the conversation."""
    written: int
    searches: int = 0
    pages: int = 0
    page_tokens: int = 0


class Spending:
    """Adds up what one run uses."""

    def __init__(self, model: str, limit_usd: float):
        self._price, self.limit_usd = price_of(model), limit_usd
        self.input_tokens = self.cached_tokens = self.output_tokens = self.searches = 0
        self.cost_usd = 0.0
        self.context = 0  # Tokens in the conversation so far, so in the next request.
        self._prompt = 0  # Tokens in the newest request, without its answer.

    def add(self, usage: Usage) -> None:
        """One request can hold several rounds of web searches, and Anthropic reports only their sum. If the sum is
        long, the higher price is used, so the cost is never too low."""
        stored, again = usage.cache_creation_input_tokens or 0, usage.cache_read_input_tokens or 0
        searches = usage.server_tool_use.web_search_requests if usage.server_tool_use else 0
        read = usage.input_tokens + stored + again
        self.cost_usd += self._tokens(usage.input_tokens, stored, again, usage.output_tokens, read)
        self.cost_usd += searches * SEARCH_USD
        self.input_tokens += usage.input_tokens + stored
        self.cached_tokens += again
        self.output_tokens += usage.output_tokens
        self.searches += searches
        # The sum counts the same text once for every round. The request itself is only as long as the one before plus
        # what was new. Before the first one, only our guess is known: `context`, as nothing was answered yet.
        self._prompt = min(read, (self._prompt or self.context) + usage.input_tokens + stored)
        self.context = self._prompt + usage.output_tokens

    def add_text(self, text: str) -> None:
        """Text that goes into the next request. Its tokens are guessed until the next answer tells the real number."""
        self.context += math.ceil(len(text) / CHARACTERS_PER_TOKEN)

    def add_lost(self, request: NextRequest) -> None:
        """A request that was sent but never answered. It may have been paid for, so its most is counted."""
        self.cost_usd += self._most(request)

    def allows(self, request: NextRequest) -> bool:
        return self.cost_usd + self._most(request) <= self.limit_usd

    def _most(self, request: NextRequest) -> float:
        """Every search and page is a round of its own, and each round reads the whole conversation again."""
        rounds = request.searches + request.pages
        length = self.context + request.searches * SEARCH_TOKENS + request.pages * request.page_tokens
        tokens = self._tokens(0, length, rounds * length, request.written, (rounds + 1) * length)
        return tokens + request.searches * SEARCH_USD

    def _tokens(self, read: int, stored: int, again: int, written: int, request: int) -> float:
        price = self._price.long if self._price.long and request > LONG else self._price.normal
        return (read * price.read + stored * price.stored + again * price.read_again + written * price.written) / 1e6


class MonthUsedUp(AgentError):
    """The agents cannot work until next month, unless you raise the limit."""


class Month:
    """What all agents spent this month, in a small file. It also counts practice and the made-up cases, which the
    service does not know about. A run that was cut off keeps the most it may cost."""

    def __init__(self, path: Path, settings: AgentSettings):
        self._path, self._settings = path, settings

    def start(self, run: str, now: datetime, most_usd: float) -> None:
        """Raises if this run could go over the month's limit. `most_usd`: what it may cost."""
        with self._alone():  # So that two runs cannot both take the last of the budget.
            spent, limit = self.spent(now), self._settings.monthly_budget_usd
            if spent + most_usd > limit:
                raise MonthUsedUp(f"The agents used {spent:.2f} of {limit:.2f} USD this month, practice included. What "
                                  "is left is not enough for another run. The limit is monthly_budget_usd in "
                                  "config.yaml")
            self._write(run, now, most_usd)

    def finish(self, run: str, now: datetime, cost_usd: float) -> None:
        self._write(run, now, cost_usd)

    def spent(self, now: datetime) -> float:
        """By UTC month, like the service's own count."""
        lines = self._path.read_text().splitlines() if self._path.exists() else []
        month = now.astimezone(UTC).strftime("%Y-%m")
        newest = {line["run"]: line for line in map(json.loads, lines)}
        return sum(line["cost_usd"] for line in newest.values() if line["at"].startswith(month))

    @contextmanager
    def _alone(self) -> Iterator[None]:
        """Other runs and other programs, such as `agents cases`, wait here."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            yield

    def _write(self, run: str, now: datetime, cost_usd: float) -> None:
        with self._path.open("a") as file:
            file.write(json.dumps({"at": now.astimezone(UTC).isoformat(), "run": run, "cost_usd": cost_usd}) + "\n")
