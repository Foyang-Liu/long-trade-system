"""Company filings from SEC EDGAR.

See https://www.sec.gov/os/accessing-edgar-data and https://www.sec.gov/edgar/sec-api-documentation.
"""
import re
import threading
import time
from dataclasses import dataclass
from datetime import date
from typing import Annotated, TypeVar

import httpx
from pydantic import BaseModel, Field, TypeAdapter, ValidationError, model_validator

from agents.sources.filings import plain_text

T = TypeVar("T")
COMPANIES = "https://www.sec.gov/files/company_tickers.json"
SECONDS_BETWEEN = 0.2     # The SEC allows 10 requests a second.
MOST_BYTES = 40_000_000
FORMS = {  # The ones that matter for a review. Sales by directors, bank prospectuses and the like are left out.
    "10-K": "annual report", "10-Q": "quarterly report", "8-K": "important event", "20-F": "annual report",
    "40-F": "annual report", "6-K": "report of a foreign company", "NT 10-K": "annual report is late",
    "NT 10-Q": "quarterly report is late",
    "DEFM14A": "vote on a merger", "PREM14A": "vote on a merger, draft", "SC TO-T": "takeover offer",
    "SC 14D9": "answer to a takeover offer",
    "SC 13E3": "leaves the stock market", "425": "about a merger", "S-4": "shares for a merger",
    "25-NSE": "taken off the exchange",
}
WITH_ATTACHMENTS = ("8-K", "6-K")  # Their news is usually in an attached press release.
EVENTS = {
    "1.01": "important contract", "1.02": "important contract ended", "1.03": "bankruptcy", "1.05": "cyber attack",
    "2.01": "bought or sold a business", "2.02": "results", "2.03": "new debt", "2.04": "debt due early",
    "2.05": "restructuring",
    "2.06": "loss of value",
    "3.01": "may leave the exchange", "4.01": "new auditor", "4.02": "earlier results are not reliable",
    "5.01": "new owner",
    "5.02": "directors or managers change", "5.07": "votes of shareholders", "7.01": "news", "8.01": "other news",
}


class _Company(BaseModel):
    cik_str: int
    ticker: str


class _Recent(BaseModel):
    """A table: every list holds one column."""
    accessionNumber: list[Annotated[str, Field(pattern=r"^\d{10}-\d{2}-\d{6}$")]]
    form: list[str]
    filingDate: list[date]
    reportDate: list[str]
    items: list[str]
    primaryDocument: list[str]

    @model_validator(mode="after")
    def _same_length(self) -> "_Recent":
        if len({len(column) for _, column in self}) > 1:
            raise ValueError("The columns differ in length")
        return self


class _Lists(BaseModel):
    recent: _Recent


class _Submissions(BaseModel):
    name: str
    filings: _Lists


COMPANY_LIST = TypeAdapter(dict[str, _Company])


class FilingsUnavailable(Exception):
    """The message is for Claude, which should say in its review what it could not check."""


@dataclass(frozen=True)
class Filing:
    number: str
    form: str
    filed: str
    period: str
    about: str
    address: str   # For you and for links.
    document: str  # What the program downloads.


class Edgar:
    def __init__(self, contact: str, transport: httpx.BaseTransport | None = None):
        self._client = httpx.Client(headers={"User-Agent": f"long-trade-system {contact}"}, timeout=60,
                                    transport=transport)
        self._companies: dict[str, int] | None = None
        self._turn = threading.Lock()  # Reviews run at the same time, but the SEC limits all of them together.
        self._last = 0.0

    def filings(self, symbol: str, since: date) -> tuple[str, list[Filing]]:
        """The company's name at the SEC, and its filings, newest first."""
        if self._companies is None:
            listed = self._read(COMPANIES, COMPANY_LIST)
            self._companies = {company.ticker: company.cik_str for company in listed.values()}
        number = self._companies.get(symbol.upper().replace(".", "-"))
        if number is None:
            raise FilingsUnavailable(f"The SEC does not list a company with the symbol {symbol}")
        answer = self._read(f"https://data.sec.gov/submissions/CIK{number:010}.json", TypeAdapter(_Submissions))
        table = answer.filings.recent
        rows = zip(table.accessionNumber, table.form, table.filingDate, table.reportDate, table.items,
                   table.primaryDocument, strict=True)
        found = [_filing(number, accession, form, filed.isoformat(), *rest) for accession, form, filed, *rest in rows
                 if form.removesuffix("/A") in FORMS and filed >= since]
        return answer.name, sorted(found, key=lambda filing: filing.filed, reverse=True)

    def text(self, filing: Filing) -> str:
        document = self._get(filing.document).text
        if filing.form.removesuffix("/A") not in WITH_ATTACHMENTS:
            text = plain_text(document)
            if not text:
                raise FilingsUnavailable("The filing has no text that can be read")
            return text
        parts = re.findall(r"<DOCUMENT>\s*<TYPE>([^\n]+)\n.*?<TEXT>(.*?)</TEXT>", document, re.DOTALL)
        kept = [f"[{kind.strip()}]\n{plain_text(text)}" for kind, text in parts
                if kind.strip() == filing.form or kind.startswith("EX-99")]
        if not kept:
            raise FilingsUnavailable("The filing has an unexpected form and cannot be read")
        return "\n\n".join(kept)

    def _read(self, address: str, expected: TypeAdapter[T]) -> T:
        try:
            return expected.validate_json(self._get(address).content)
        except ValidationError:
            raise FilingsUnavailable("The SEC sent something other than the expected list") from None

    def _get(self, address: str) -> httpx.Response:
        with self._turn:
            time.sleep(max(self._last + SECONDS_BETWEEN - time.monotonic(), 0))
            self._last = time.monotonic()
        try:
            with self._client.stream("GET", address) as answer:
                if not answer.is_success:
                    raise FilingsUnavailable(f"The SEC did not send the page (HTTP {answer.status_code})")
                content = b""
                for piece in answer.iter_bytes():
                    content += piece
                    if len(content) > MOST_BYTES:
                        raise FilingsUnavailable("This filing is too large to read")
        except httpx.HTTPError as error:
            raise FilingsUnavailable(f"The SEC could not be reached ({type(error).__name__})") from None
        return httpx.Response(200, content=content)


def _filing(company: int, number: str, form: str, filed: str, period: str, items: str, document: str) -> Filing:
    folder = f"https://www.sec.gov/Archives/edgar/data/{company}/{number.replace('-', '')}"
    kind = form.removesuffix("/A")
    events = [EVENTS[item] for item in items.split(",") if item in EVENTS]
    about = ", ".join(events) or FORMS[kind]
    page = f"{folder}/{number}-index.htm"
    if kind in WITH_ATTACHMENTS or not document:
        return Filing(number, form, filed, period, about, page, f"{folder}/{number}.txt")
    return Filing(number, form, filed, period, about, f"{folder}/{document}", f"{folder}/{document}")
