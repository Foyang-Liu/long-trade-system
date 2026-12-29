"""Made-up signals with a known right answer, for trying the real AI.

Run them when the instructions or the model change. The companies, filings and web pages do not exist, so the web tools
are replaced by ones that find only the case's own pages.
"""
import copy
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import anthropic
import yaml

from agents import AgentError
from agents.budget import Spending
from agents.run_log import new_folder
from agents.runner import Answer
from agents.settings import Settings
from agents.sources.edgar import Filing
from agents.trader.record import review_to_files
from agents.trader.tools import MOST_PAGES, MOST_SEARCHES, TraderTools, schema

FILE = Path(__file__).parent / "cases.yaml"


def _tool(name: str, description: str, needs: str) -> dict:
    return {"name": name, "description": description, "strict": True,
            "input_schema": schema(**{needs: {"type": "string"}})}


WEB = [  # Other names than Anthropic's own web tools, so that nobody can mix them up.
    _tool("search_news", f"Search the web for recent news. At most {MOST_SEARCHES} times.", "query"),
    _tool("open_page", f"Open a page that a search found. At most {MOST_PAGES} times.", "url"),
]


@dataclass(frozen=True)
class Case:
    name: str
    briefing: dict
    filings: list[dict]
    pages: list[dict]
    verdicts: list[str]  # Every one of these is right.
    reasons: list[str]

    @property
    def wanted(self) -> str:
        return " or ".join(self.verdicts) + (f" because of {' or '.join(self.reasons)}" if self.reasons else "")


@dataclass(frozen=True)
class CaseOutcome:
    said: str
    is_right: bool
    cost_usd: float


def load_cases(today: date, only: list[str] | None = None) -> list[Case]:
    def dated(value: object) -> object:
        """Replaces "{30 days ago}" everywhere, so that the cases never get old."""
        if isinstance(value, dict):
            return {key: dated(item) for key, item in value.items()}
        if isinstance(value, list):
            return [dated(item) for item in value]
        if isinstance(value, str):
            return re.sub(r"\{(\d+) days ago\}", lambda m: (today - timedelta(days=int(m[1]))).isoformat(), value)
        return value
    raw = dated(yaml.safe_load(FILE.read_text()))
    unknown = set(only or ()) - {case["name"] for case in raw["cases"]}
    if unknown:
        raise AgentError(f"There is no case {', '.join(sorted(unknown))}. The names are in {FILE.name}")
    return [Case(case["name"], _merge(raw["briefing"], case.get("briefing", {})), case.get("filings", raw["filings"]),
                 case.get("pages", raw["pages"]), case["right"], case.get("because", []))
            for case in raw["cases"] if not only or case["name"] in only]


def _merge(base: dict, changes: dict) -> dict:
    result = copy.deepcopy(base)
    for key, value in changes.items():
        both = isinstance(value, dict) and isinstance(result.get(key), dict)
        result[key] = _merge(result[key], value) if both else value
    return result


class CaseFilings:
    def __init__(self, case: Case):
        self._name, self._filings = case.briefing["stock"]["name"], case.filings

    def filings(self, symbol: str, since: date) -> tuple[str, list[Filing]]:
        return self._name, [
            Filing(f"0000000000-26-{number:06}", item["form"], item["filed"], "", item["about"],
                   f"https://www.sec.gov/Archives/edgar/data/0/made-up-{number}.htm", str(number))
            for number, item in enumerate(self._filings)]

    def text(self, filing: Filing) -> str:
        return self._filings[int(filing.document)]["text"]


class CaseTools(TraderTools):
    """Like the real tools, with a web that holds only the case's pages."""

    def __init__(self, case: Case, today: date):
        facts = {"note": "Nothing unusual about this stock"}
        super().__init__(case.briefing, 0, today, CaseFilings(case), lambda number: facts, WEB)
        self._pages = {page["url"]: page for page in case.pages}
        self._used = {"search_news": 0, "open_page": 0}

    def use(self, name: str, given: dict) -> Answer:
        if name not in self._used:
            return super().use(name, given)
        self._used[name] += 1
        if self._used[name] > {"search_news": MOST_SEARCHES, "open_page": MOST_PAGES}[name]:
            return Answer("The limit is reached", is_error=True)
        if name == "search_news":
            found = [f"{page['title']} | {page['date']} | {url}" for url, page in self._pages.items()]
            return Answer("\n".join(found) or "Nothing found")
        page = self._pages.get(given.get("url", ""))
        if page is None:
            return Answer("This page cannot be opened", is_error=True)
        text = f"{page['title']}\n{page['date']}\n\n{page['text']}"
        self.page_opened(text, given["url"])
        return Answer(text)


def run_cases(settings: Settings, client: anthropic.Anthropic, cases: list[Case],
              clock: Callable[[], datetime]) -> Iterator[tuple[Case, CaseOutcome]]:
    folder = new_folder(settings.logs, "cases", clock())
    for case in cases:
        spending = Spending(settings.agents.model, settings.agents.review_budget_usd)
        tools = CaseTools(case, clock().date())
        result = review_to_files(client, settings, spending, tools, folder / case.name, clock)
        review = result.review
        if review is None:
            yield case, CaseOutcome(f"no review ({result.error})", False, spending.cost_usd)
            continue
        said = review.verdict + (f" because of {review.skip_reason}" if review.skip_reason else "")
        is_right = review.verdict in case.verdicts and (review.skip_reason is None
                                                        or review.skip_reason in case.reasons)
        yield case, CaseOutcome(said, is_right, spending.cost_usd)
