"""What the Trader can do, and the checks of its review. Nothing here trades, sends emails, runs code or reads files."""
import json
import math
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Protocol
from urllib.parse import urlsplit

from pydantic import ValidationError

from agents.runner import Answer
from agents.sources.edgar import Filing, FilingsUnavailable
from agents.sources.filings import count_parts, part, section_start
from quant_service.advice import ReviewInvalid
from quant_service.advice.reviews import (
    ALLOWED,
    LONGEST_QUOTE,
    MAX_REASONS,
    NEVER_HOLD,
    REASON_LENGTH,
    SHORTEST_QUOTE,
    Review,
    SkipReason,
    check_review,
)
from quant_service.rules.engine import Side

MOST_SEARCHES, MOST_PAGES, MOST_PARTS = 6, 8, 5
PAGE_TOKENS = 5_000
BRIEFING = "briefing."  # A reason about the service's own figures names one, such as briefing.stock.factors.return_12m.
NOTHING_FOUND = "nothing_found"
SUMMARY_WORDS = 70  # What Claude is asked for. It cannot count characters, so the real limit leaves room.
FILINGS_SINCE = timedelta(days=400)  # So that the newest annual report is always there.
MOST_FILINGS = 40
FINAL = "submit_review"
REASONS = ("reasons_for", "reasons_against")


class Filings(Protocol):
    def filings(self, symbol: str, since: date) -> tuple[str, list[Filing]]: ...

    def text(self, filing: Filing) -> str: ...


WEB = [
    # "direct": the results come straight back, so that the program can see which pages were really opened.
    {"type": "web_search_20260318", "name": "web_search", "max_uses": MOST_SEARCHES, "allowed_callers": ["direct"]},
    # Only pages that a search or another page led to. A filing is read with read_filing.
    {"type": "web_fetch_20260318", "name": "web_fetch", "max_uses": MOST_PAGES, "allowed_callers": ["direct"],
     "max_content_tokens": PAGE_TOKENS, "url_sources": {"client_tool_results": {"type": "none"}}},
]


def schema(**properties: dict) -> dict:
    """An object in which every property is needed."""
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def _or_nothing(content: dict) -> dict:
    return {"anyOf": [content, {"type": "null"}]}


def definitions(action: str, web: list[dict]) -> list[dict]:
    """The tools for a buy or a sell signal, as Claude sees them."""
    text = {"type": "string"}
    reasons = {"type": "array", "items": schema(
        text={**text, "description": f"At most {REASON_LENGTH} characters"},
        source={**text, "description": "Where you read it: the https link of a page that you opened. For a figure of "
                                       "the service, the place of that single figure or date in the briefing, such "
                                       "as briefing.stock.factors.return_12m, never a whole section. "
                                       f"{NOTHING_FOUND} only if you found nothing against the signal: it is then the "
                                       "only reason in reasons_against"})}
    proof = schema(
        text={**text, "description": f"What this proves, in one sentence. At most {REASON_LENGTH} characters"},
        source={**text, "description": "The https link of the page or filing that you opened. For wrong_data: the "
                                       "filing"},
        quote={**text, "description": f"The words on that page that prove it, copied exactly: {SHORTEST_QUOTE} to "
                                      f"{LONGEST_QUOTE} characters in one piece, with nothing changed or left out"})
    skip = [reason for reason in SkipReason if action == Side.BUY or reason not in NEVER_HOLD]
    return [
        {"name": "get_stock_facts", "strict": True, "input_schema": schema(symbol=text),
         "description": "Factors, monthly price changes and quarterly ratios of one of the similar_stocks in the "
                        "briefing, to compare."},
        {"name": "list_filings", "strict": True, "input_schema": schema(),
         "description": "The filings of the signal's company at the SEC in the last 13 months, newest first."},
        {"name": "read_filing", "strict": True,
         "description": f"Read one part of a filing from list_filings, about 7,500 tokens. At most {MOST_PARTS} parts "
                        "in this review, so ask for the section you need, such as 'Results of Operations', 'Risk "
                        "Factors', 'Legal Proceedings' or 'Liquidity'.",
         "input_schema": schema(
             number={**text, "description": "The number from list_filings"},
             section=_or_nothing({**text, "description": "Words from the title of the section. null: the beginning"}),
             part={"type": "integer", "description": "1 for the first part, 2 to read on"})},
        *web,
        {"name": FINAL, "strict": True, "description": "Hand in the review. This ends your work.",
         "input_schema": schema(
             verdict={**text, "enum": list(ALLOWED[Side(action)])},
             skip_reason=_or_nothing({**text, "enum": skip}),
             proof={**_or_nothing(proof), "description": "Needed with every skip_reason except too_concentrated. "
                                                         "Otherwise null"},
             summary={**text, "description": f"3 or 4 short sentences, about {SUMMARY_WORDS} words"},
             reasons_for={**reasons, "description": "What speaks for following the signal, whatever your verdict "
                                                    f"is. At most {MAX_REASONS}. May be empty"},
             reasons_against={**reasons, "description": "What speaks against following the signal, whatever your "
                                                        f"verdict is. 1 to {MAX_REASONS}"},
             would_prove_it_wrong={**text, "description": "What would show that this advice was wrong. At most "
                                                          f"{REASON_LENGTH} characters"})},
    ]


@dataclass
class TraderTools:
    """The tools of one run. `review` is empty until a good one was handed in."""
    briefing: dict
    run_id: int
    today: date
    filings: Filings
    look_up: Callable[[int], dict]  # The facts of a stock, by its number at the service.
    web: list[dict]

    final = FINAL

    def __post_init__(self) -> None:
        self.definitions = definitions(self.briefing["signal"]["action"], self.web)
        self.review: Review | None = None
        self._texts: dict[str, str] = {}  # What Claude opened: address -> the text that it saw, ready to compare.
        self._listed: dict[str, Filing] = {}
        self._parts = 0
        self._refused = False

    def use(self, name: str, given: dict) -> Answer:
        known = {"get_stock_facts": self._stock_facts, "list_filings": self._list_filings,
                 "read_filing": self._read_filing, FINAL: self._submit}
        if name not in known:
            return Answer(f"There is no tool {name}", is_error=True)
        try:
            return known[name](given)
        except FilingsUnavailable as error:
            return Answer(str(error), is_error=True)

    def page_opened(self, text: str, *addresses: str) -> None:
        for page in {_same_page(address) for address in addresses if address}:
            self._texts[page] = f"{self._texts.get(page, '')}\n{_plain(text)}"  # A filing is read in parts.

    def _stock_facts(self, given: dict) -> Answer:
        similar = {stock["symbol"]: stock["id"] for stock in self.briefing["similar_stocks"]}
        number = similar.get(str(given.get("symbol", "")).upper())
        if number is None:
            return Answer(f"Only these stocks can be looked up: {', '.join(similar) or 'none'}. "
                          "The signal's own stock is in the briefing", is_error=True)
        return Answer(json.dumps(self.look_up(number)))

    def _list_filings(self, given: dict) -> Answer:
        stock = self.briefing["stock"]
        name, found = self.filings.filings(stock["symbol"], self.today - FILINGS_SINCE)
        self._listed = {filing.number: filing for filing in found[:MOST_FILINGS]}
        lines = [f"{f.number} | {f.form} | filed {f.filed}{f' | period to {f.period}' if f.period else ''} | {f.about}"
                 for f in self._listed.values()]
        return Answer("\n".join([f"Company at the SEC: {name}. If this is not {stock['name']}, do not use these "
                                 "filings.",
                                 *(lines or ["No reports or important events in the last 13 months"])]))

    def _read_filing(self, given: dict) -> Answer:
        filing, number = self._listed.get(str(given.get("number", ""))), given.get("part")
        if filing is None:
            return Answer("Use a number from list_filings", is_error=True)
        if self._parts >= MOST_PARTS:
            return Answer(f"You have read {MOST_PARTS} parts, which is the limit", is_error=True)
        text, title = self.filings.text(filing), given.get("section")
        if title:
            start = section_start(text, title)
            if start is None:
                return Answer(f"No section title contains '{title}'. Try other words, or null to read from the "
                              "beginning",
                              is_error=True)
            text = text[start:]
        parts = count_parts(text)
        if not isinstance(number, int) or not 1 <= number <= parts:
            return Answer(f"part must be between 1 and {parts}", is_error=True)
        self._parts += 1
        content = part(text, number)
        self.page_opened(content, filing.address)
        return Answer(f"Link for the review: {filing.address}\nPart {number} of {parts}\n\n{content}")

    def _submit(self, given: dict) -> Answer:
        problems = []
        try:
            review = Review(**self._with_links_only(given), run_id=self.run_id)
        except ValidationError as error:
            problems = [_explain(problem) for problem in error.errors()]
        else:
            try:
                too_concentrated = (self.briefing["concentration"] or {}).get("too_concentrated")
                check_review(self.briefing["signal"]["action"], review, too_concentrated)
            except ReviewInvalid as error:
                problems.append(str(error))
            problems += self._check_links(review) + self._check_proof(review)
        # Always: Claude has only one more try, so it must hear of every problem.
        problems += self._check_sources(given)
        if not problems:
            self.review = review
            return Answer("Saved", ends_run=True)
        text = "The review was not accepted:\n" + "\n".join(f"- {problem}" for problem in problems)
        if self._refused:
            return Answer(text, is_error=True, failed=f"The review was not accepted twice: {'; '.join(problems)}")
        self._refused = True
        return Answer(f"{text}\nCorrect it and hand it in once more. There is no third try.", is_error=True)

    def _with_links_only(self, given: dict) -> dict:
        """The service keeps links. What refers to its own figures is checked here and then left out."""
        def link(reason: object) -> object:
            if isinstance(reason, dict) and not str(reason.get("source")).startswith("http"):
                return {**reason, "source": None}
            return reason
        return {name: [link(reason) for reason in value] if name in REASONS and isinstance(value, list) else value
                for name, value in given.items()}

    def _check_sources(self, given: dict) -> list[str]:
        """A statement without a link must name the figure of the service that it is about."""
        problems = []
        for name in REASONS:
            reasons = given.get(name)
            for number, reason in enumerate(reasons if isinstance(reasons, list) else ()):
                if not isinstance(reason, dict):
                    continue  # Reported already, as a wrong shape.
                source = str(reason.get("source"))
                if source == NOTHING_FOUND:
                    if name != "reasons_against" or len(reasons) > 1:
                        problems.append(f"{name}.{number}: {NOTHING_FOUND} is only for a review that has no other "
                                        "reason against the signal. Delete this whole reason, and say in the summary "
                                        "what you looked at")
                elif not (source.startswith("http") or self._is_figure(source)):
                    problems.append(f"{name}.{number}.source: use the link of a page that you opened, or the place of "
                                    "a single figure or date in the briefing, such as "
                                    f"briefing.stock.quarters[0].net_margin or briefing.signal.date. '{source[:80]}' "
                                    "is neither. A whole section, a list or a sentence is too much. If there is no "
                                    "such place, delete this reason")
        return problems

    def _is_figure(self, place: str) -> bool:
        """One number, yes or no, a date, a single word such as a status, or null, which means not known.

        Anything larger would let every statement pass.
        """
        if not place.startswith(BRIEFING):
            return False
        value: object = self.briefing
        for step in re.sub(r"\[(\d+)\]", r".\1", place.removeprefix(BRIEFING)).split("."):  # quarters[0] or quarters.0
            if isinstance(value, dict) and step in value:
                value = value[step]
            elif isinstance(value, list) and step.isdigit() and int(step) < len(value):
                value = value[int(step)]
            else:
                return False
        if isinstance(value, str):
            return len(value.split()) == 1
        return value is None or isinstance(value, bool | int | float)

    def _check_links(self, review: Review) -> list[str]:
        links = [reason.source for reason in (*review.reasons_for, *review.reasons_against) if reason.source]
        return [f"You did not open {link}" for link in links if _same_page(link) not in self._texts]

    def _check_proof(self, review: Review) -> list[str]:
        """Code cannot judge if the words mean what the Trader says. But they are really there, and you see them."""
        proof = review.proof
        if proof is None:
            return []
        problems = []
        if review.skip_reason == SkipReason.WRONG_DATA and not _is_sec(proof.source):
            problems.append("proof.source: wrong_data needs a link to the company's own filing at the SEC")
        page = self._texts.get(_same_page(proof.source))
        if page is None:
            problems.append(f"proof.source: you did not open {proof.source}")
        elif not page.strip():
            problems.append("proof.source: the words of this page cannot be checked. Use another page, or a filing")
        elif _plain(proof.quote) not in page:
            problems.append("proof.quote: these words are not in the part of the page that you opened. Copy one "
                            "sentence exactly, without leaving anything out")
        return problems


def _explain(problem: dict) -> str:
    place, limit = ".".join(map(str, problem["loc"])), problem.get("ctx", {}).get("max_length")
    if limit and isinstance(problem["input"], str):
        length = len(problem["input"])
        # Five characters a word is low, so that the next try is short enough.
        too_many = math.ceil((length - limit) / 5)
        return (f"{place}: {length} characters, and at most {limit} are allowed. "
                f"Leave out at least {too_many + 10} words")
    return f"{place}: {problem['msg']}"


def _same_page(address: str) -> str:
    """Without the parts that do not change which page it is."""
    parts = urlsplit(address.strip())
    return f"{(parts.hostname or '').removeprefix('www.')}{parts.path.rstrip('/')}?{parts.query}"


def _is_sec(address: str) -> bool:
    return f".{urlsplit(address).hostname}".endswith(".sec.gov")


def _plain(text: str) -> str:
    """Only words and numbers, so that other quotation marks, line breaks or the marks of a link make no difference."""
    without_links = re.sub(r"\]\([^)\s]*\)", "] ", text)
    return f" {re.sub(r'[\W_]+', ' ', unicodedata.normalize('NFKC', without_links).casefold()).strip()} "
