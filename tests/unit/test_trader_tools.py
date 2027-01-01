"""What the Trader may do, and which reviews are accepted."""
from datetime import UTC, date, datetime, timedelta

import pytest

from agents.sources.edgar import Filing, FilingsUnavailable
from agents.trader.cases import CaseFilings, CaseTools, load_cases, run_cases
from agents.trader.tools import MOST_PARTS, WEB, TraderTools, definitions

SEC = "https://www.sec.gov/Archives/edgar/data/77/q1.htm"
NEWS = "https://news.example/a"
GOOD = {"verdict": "buy", "skip_reason": None, "proof": None, "summary": "Fine.", "reasons_for": [],
        "would_prove_it_wrong": "Orders fall.",
        "reasons_against": [{"text": "One customer.", "source": "briefing.stock.factors.return_12m"}]}
FOR = {"text": "Orders grew.", "source": NEWS}
QUOTE = "The boards of both companies signed the agreement."
PROOF = {"text": "The takeover is signed.", "source": NEWS, "quote": QUOTE}
TAKEOVER = {"verdict": "skip", "skip_reason": "being_acquired", "proof": PROOF}


class OneFiling:
    def __init__(self, text="Item 1. Business\nWe sell tools."):
        self.content, self.since = text, None

    def filings(self, symbol, since):
        self.since = since
        return "MADE UP INC", [Filing("1-2", "10-Q", "2024-05-10", "2024-03-31", "quarterly report", SEC, SEC)]

    def text(self, filing):
        return self.content


def make(action="buy", filings=None, too_concentrated=False):
    briefing = {"signal": {"action": action, "is_trial": True, "date": "2024-07-01"}, "strategy": {"status": "paper"},
                "stock": {"symbol": "S02", "name": "Made Up Inc", "factors": {"return_12m": 0.4, "return_6m": None},
                          "quarters": [{"net_margin": 0.1}]}, "similar_stocks": [{"id": 5, "symbol": "S05",
                                                                                  "name": "Five"}],
                "concentration": {"too_concentrated": too_concentrated} if action == "buy" else None}
    return TraderTools(briefing, 1, date(2024, 7, 2), filings or OneFiling(), lambda number: {"looked up": number}, WEB)


def submit(tools, **changes):
    return tools.use("submit_review", {**GOOD, **changes})


def test_a_good_review_ends_the_run():
    tools = make()
    tools.page_opened("", "https://NEWS.example/a/#top")
    assert submit(tools, reasons_for=[FOR]).ends_run and tools.review.verdict == "buy" and tools.review.run_id == 1


@pytest.mark.parametrize("action, changes, problem", [
    ("buy", {"verdict": "sell"}, "must be buy or skip"), ("sell", {"verdict": "buy"}, "must be sell or hold"),
    ("buy", {"verdict": "skip"}, "skip_reason is needed"), ("buy", {"skip_reason": "wrong_data"}, "only for them"),
    ("buy", {"verdict": "skip", "skip_reason": "being_acquired"}, "needs proof"),
    ("buy", {"verdict": "skip", "skip_reason": "too_concentrated"}, "would not make"),
    ("sell", {"verdict": "hold", "skip_reason": "accounting_or_fraud"}, "never a reason to hold"),
    ("sell", {"verdict": "hold", "skip_reason": "too_concentrated"}, "never a reason to hold"),
    ("buy", {"reasons_against": []}, "reasons_against"), ("buy", {"summary": "x" * 801},
                                                          "summary: 801 characters, and at most 800 are allowed. "
                                                          "Leave out at least 11 words"),
    ("buy", {"reasons_for": [FOR]}, f"did not open {NEWS}"),  # Such as a search result, or an invented link.
    ("buy", {"reasons_for": [{**FOR, "source": "javascript:x"}]}, "reasons_for.0.source"),
    ("buy", {"reasons_for": [{**FOR, "source": None}]}, "reasons_for.0.source"),  # News without a link.
    ("buy", {"reasons_for": [{**FOR, "source": "briefing.stock.news"}]}, "'briefing.stock.news' is neither"),
    ("buy", {"reasons_for": [{**FOR, "source": "briefing.stock"}]},
     "A whole section, a list or a sentence is too much"),
    ("buy", {"reasons_for": [{**FOR, "source": "briefing.stock.quarters[0]"}]}, "reasons_for.0.source"),
    ("buy", {"reasons_for": [{**FOR, "source": "briefing.stock.quarters[1].net_margin"}]}, "reasons_for.0.source"),
    ("buy", {"reasons_for": [{**FOR, "source": "briefing.stock.name"}]}, "reasons_for.0.source"),
    ("buy", {"reasons_for": [{**FOR, "source": "nothing_found"}]}, "reasons_for.0: nothing_found is only for"),
    ("buy", {"reasons_against": [{**FOR, "source": "nothing_found"}, GOOD["reasons_against"][0]]},
     "Delete this whole reason"),
    ("buy", {"reasons_for": ["Orders grew."]}, "reasons_for.0")])
def test_a_bad_review_goes_back_once(action, changes, problem):
    tools = make(action)
    first, second = submit(tools, **changes), submit(tools, **changes)
    assert first.is_error and problem in first.text and first.failed is None and not first.ends_run
    assert problem in second.failed and tools.review is None


def test_a_corrected_review_is_accepted():
    tools = make()
    assert submit(tools, reasons_against=[]).is_error
    assert submit(tools).ends_run and tools.review


@pytest.mark.parametrize("source", [
    "briefing.stock.factors.return_12m", "briefing.stock.factors.return_6m", "briefing.stock.quarters.0.net_margin",
    "briefing.stock.quarters[0].net_margin", "briefing.signal.is_trial", "briefing.signal.date",
    "briefing.strategy.status", "nothing_found"])
def test_a_reason_can_name_a_figure_of_the_service_instead_of_a_link(source):
    tools = make()
    assert submit(tools, reasons_against=[{"text": "x", "source": source}]).ends_run
    assert tools.review.reasons_against[0].source is None  # The service keeps only links.


def test_a_search_without_a_result_can_be_deleted_from_the_reasons():
    """In the real run of 2026-12-29 two right reviews were lost, because the answer did not say what to do instead."""
    tools, searched = make(), {"text": "The news showed no takeover.", "source": "nothing_found"}
    refused = submit(tools, reasons_against=[*GOOD["reasons_against"], searched]).text
    assert "reasons_against.1: nothing_found is only for a review that has no other reason" in refused
    assert "neither" not in refused and submit(tools).ends_run


def test_every_problem_is_named_at_once():
    """There is only one more try, so a problem that is named only then would fail the review."""
    text = submit(make(), summary="x" * 900, reasons_for=[{"text": "Orders grew.", "source": None}]).text
    assert "summary: 900 characters" in text and "reasons_for.0.source" in text


def test_a_summary_a_little_longer_than_asked_for_is_accepted():
    """In the first real run of the cases, 7 of 20 reviews were lost to a summary of 603 to 666 characters."""
    assert submit(make(), summary="word " * 133).ends_run


def test_too_concentrated_follows_the_services_own_figure():
    assert submit(make(too_concentrated=True), verdict="skip", skip_reason="too_concentrated").ends_run


def test_wrong_data_needs_the_companys_filing():
    tools = make(filings=OneFiling("Item 1. Business\nRevenue was $804 million, almost unchanged."))
    wrong = {"verdict": "skip", "skip_reason": "wrong_data"}
    proof = {"text": "Revenue did not grow.", "source": "https://notsec.gov/a",
             "quote": "Revenue was $804 million, almost unchanged."}
    tools.page_opened(proof["quote"], proof["source"])
    assert "at the SEC" in submit(tools, **wrong, proof=proof).text
    tools.use("list_filings", {})
    tools.use("read_filing", {"number": "1-2", "section": None, "part": 1})
    assert submit(tools, **wrong, proof={**proof, "source": SEC}).ends_run


@pytest.mark.parametrize("page", [
    f"News. {QUOTE} More.", "The boards of **both companies** [signed](https://x.example/a_b) the\nagreement!",
    "THE BOARDS OF BOTH COMPANIES \u201csigned\u201d the\u00a0agreement."])
def test_the_quote_is_found_whatever_the_page_looks_like(page):
    tools = make()
    tools.page_opened(page, NEWS)
    assert submit(tools, **TAKEOVER).ends_run and tools.review.proof.quote == QUOTE


@pytest.mark.parametrize("page, problem", [
    ("The boards of both companies talked about an agreement.", "these words are not in the part of the page"),
    ("Signed the agreement. The boards of both companies.", "these words are not"), ("", "cannot be checked"),
    (None, "did not open")])
def test_a_quote_that_is_not_on_the_page_proves_nothing(page, problem):
    """A link alone does not have to support the reason to skip."""
    tools = make()
    tools.page_opened(QUOTE, "https://news.example/another")
    if page is not None:
        tools.page_opened(page, NEWS)
    answer = submit(tools, **TAKEOVER)
    assert answer.is_error and "- proof." in answer.text and problem in answer.text


def test_a_quote_can_come_from_any_part_of_a_filing_that_was_read():
    tools = make(filings=OneFiling("Item 1. Business\n" + "word " * 6_000 + "\nItem 1A. Risk Factors\n" + QUOTE))
    tools.use("list_filings", {})
    tools.use("read_filing", {"number": "1-2", "section": None, "part": 1})
    from_filing = {**TAKEOVER, "proof": {**PROOF, "source": SEC}}
    assert submit(tools, **from_filing).is_error
    tools.use("read_filing", {"number": "1-2", "section": None, "part": 2})
    assert submit(tools, **from_filing).ends_run


def test_another_page_of_the_same_site_does_not_count():
    tools = make()
    tools.page_opened("", "https://news.example/a?id=1")
    assert "did not open" in submit(tools, reasons_for=[{**FOR, "source": "https://news.example/a?id=2"}]).text


def test_only_similar_stocks_can_be_looked_up():
    tools = make()
    assert tools.use("get_stock_facts", {"symbol": "s05"}).text == '{"looked up": 5}'
    answer = tools.use("get_stock_facts", {"symbol": "S09"})
    assert answer.is_error and "Only these stocks can be looked up: S05" in answer.text


def test_filings_are_listed_and_read_in_parts():
    source = OneFiling("Item 1. Business\n" + "a" * 30_000 + "\nItem 1A. Risk Factors\nSteel.")
    tools = make(filings=source)
    listed = tools.use("list_filings", {}).text
    assert "MADE UP INC. If this is not Made Up Inc" in listed and "1-2 | 10-Q | filed 2024-05-10" in listed
    assert source.since == date(2023, 5, 29)
    second = tools.use("read_filing", {"number": "1-2", "section": None, "part": 2}).text
    assert "Part 2 of 2" in second and second.endswith("Steel.") and SEC in second
    assert tools.use("read_filing", {"number": "1-2", "section": "risk factors",
                                     "part": 1}).text.endswith("Part 1 of 1\n\nItem 1A. Risk Factors\nSteel.")


@pytest.mark.parametrize("given, problem", [({"number": "9-9"}, "from list_filings"),
                                            ({"section": "Dividends"}, "No section title"),
                                            ({"part": 2}, "between 1 and 1")])
def test_a_wrong_request_for_a_filing_is_explained_and_opens_nothing(given, problem):
    tools = make()
    tools.use("list_filings", {})
    answer = tools.use("read_filing", {"number": "1-2", "section": None, "part": 1, **given})
    assert answer.is_error and problem in answer.text
    assert "did not open" in submit(tools, reasons_for=[{**FOR, "source": SEC}]).text


def test_reading_filings_has_a_limit():
    tools = make()
    tools.use("list_filings", {})
    answers = [tools.use("read_filing", {"number": "1-2", "section": None, "part": 1}) for _ in range(MOST_PARTS + 1)]
    assert [answer.is_error for answer in answers] == [False] * MOST_PARTS + [True]


def test_claude_hears_when_the_sec_is_not_available():
    class Broken(OneFiling):
        def filings(self, symbol, since):
            raise FilingsUnavailable("The SEC could not be reached")
    answer = make(filings=Broken()).use("list_filings", {})
    assert answer.is_error and answer.text == "The SEC could not be reached"


def test_the_tools_can_only_read_and_hand_in():
    for action, verdicts, reasons in (("buy", ["buy", "skip"], 6), ("sell", ["sell", "hold"], 3)):
        tools = {tool["name"]: tool for tool in definitions(action, WEB)}
        assert set(tools) == {"get_stock_facts", "list_filings", "read_filing", "web_search", "web_fetch",
                              "submit_review"}
        given = tools["submit_review"]["input_schema"]["properties"]
        assert given["verdict"]["enum"] == verdicts and len(given["skip_reason"]["anyOf"][0]["enum"]) == reasons
    assert tools["web_search"]["max_uses"] == 6 and tools["web_fetch"]["max_uses"] == 8
    assert tools["web_search"]["allowed_callers"] == tools["web_fetch"]["allowed_callers"] == ["direct"]


# The made-up cases for the real AI

def test_every_case_can_be_solved_with_its_own_pages():
    """A right answer must exist: the proof can be opened, and the checks accept it."""
    cases = load_cases(date(2026, 7, 2))
    assert len(cases) == 20 and len({case.name for case in cases}) == 20
    for case in cases:
        for verdict in case.verdicts:
            for reason in case.reasons or [None]:
                tools = CaseTools(case, date(2026, 7, 2))
                listed = tools.use("list_filings", {}).text
                for number in range(len(case.filings)):
                    assert f"0000000000-26-{number:06}" in listed
                    assert not tools.use("read_filing", {"number": f"0000000000-26-{number:06}", "section": None,
                                                         "part": 1}).is_error
                found = tools.use("search_news", {"query": "x"}).text
                links = [f"https://www.sec.gov/Archives/edgar/data/0/made-up-{n}.htm" for n in range(len(case.filings))]
                for page in case.pages:
                    assert page["url"] in found and page["text"] in tools.use("open_page", {"url": page["url"]}).text
                    links.append(page["url"])
                against = [{"text": "x", "source": link} for link in links[:5]]
                proof = {"text": "x", "source": links[0], "quote": case.filings[0]["text"][:80].rsplit(" ", 1)[0]}
                needs_proof = reason not in (None, "too_concentrated")
                assert submit(tools, verdict=verdict, skip_reason=reason, proof=proof if needs_proof else None,
                              reasons_against=against).ends_run, case.name


def test_case_dates_never_get_old():
    text = str(load_cases(date(2030, 1, 31)))
    assert "days ago}" not in text and "2030-01-28" in text


def test_a_case_page_that_was_not_found_cannot_be_opened():
    tools = CaseTools(load_cases(date(2026, 7, 2))[0], date(2026, 7, 2))
    assert tools.use("open_page", {"url": "https://other.example"}).is_error
    for _ in range(6):
        last = tools.use("search_news", {"query": "x"})
    assert not last.is_error and tools.use("search_news", {"query": "x"}).is_error


def test_unknown_case_names_are_refused():
    from agents import AgentError
    assert [case.name for case in load_cases(date(2026, 7, 2), ["slow-quarter"])] == ["slow-quarter"]
    with pytest.raises(AgentError, match="no case nope"):
        load_cases(date(2026, 7, 2), ["nope", "slow-quarter"])


def test_cases_are_marked_right_or_wrong(tmp_path):
    from fake_claude import FakeClaude, says, tool

    from agents.budget import Month
    from agents.settings import Settings
    from quant_service.config import AgentSettings, Effort
    settings = Settings(AgentSettings("claude-haiku-5-5", Effort.HIGH, 10, 0.5, 15, 2, 0.6), tmp_path / "logs", "", "", "")

    def clock():
        return datetime(2026, 7, 2, tzinfo=UTC)
    cases = load_cases(date(2026, 7, 2), ["ordinary-good-company", "too-much-in-one-sector",
                                          "signed-takeover-for-cash"])
    skip = {**GOOD, "verdict": "skip", "skip_reason": "too_concentrated"}
    claude = FakeClaude(says(tool("submit_review", **GOOD)), says(tool("submit_review", **GOOD)), says(stop="refusal"))
    results = {case.name: outcome for case, outcome in run_cases(settings, claude.client, cases, clock)}
    assert [results[name].is_right for name in ("ordinary-good-company", "signed-takeover-for-cash",
                                                "too-much-in-one-sector")] == [True, False, False]
    assert "declined" in results["too-much-in-one-sector"].said
    [(_, outcome)] = run_cases(settings, FakeClaude(says(tool("submit_review", **skip))).client,
                               load_cases(date(2026, 7, 2), ["too-much-in-one-sector"]),
                                lambda: clock() + timedelta(seconds=1))
    assert outcome.is_right and outcome.cost_usd > 0
    assert CaseFilings(cases[0]).filings("x", date(2026, 1, 1))[0] == "Brellwick Tools Inc"
    assert Month(settings.spending_file, settings.agents).spent(clock()) == pytest.approx(
        outcome.cost_usd + sum(result.cost_usd for result in results.values()))
