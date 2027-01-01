"""The limits and the conversation of one agent run, against a pretend Claude."""
import json
from dataclasses import replace
from datetime import UTC, datetime

import httpx2
import pytest
from anthropic.types import Usage
from anthropic.types.beta import BetaMessage, BetaServerToolUseBlock, BetaWebSearchToolResultBlock
from fake_claude import FakeClaude, fetch, no_page, page, problem, says, tool

from agents import AgentError
from agents.budget import Month, NextRequest, Spending, price_of
from agents.run_log import RunLog, new_folder
from agents.runner import ENOUGH_READ, Answer, Assignment, Claude, WebLimits, run
from quant_service.advice.run_files import delete_old_run_files, run_files_folder
from quant_service.config import AgentSettings, Effort

LIMITS = AgentSettings(model="claude-haiku-5-5", effort=Effort.HIGH, monthly_budget_usd=10, review_budget_usd=0.5,
                       run_minutes=15, round_budget_usd=2,
                       research_run_budget_usd=0.6)
HELLO = {"type": "text", "text": "Hello"}
NOW = datetime(2026, 7, 2, tzinfo=UTC)
WEB = ({"name": "web_search", "type": "web_search_20260318", "max_uses": 3},
       {"name": "web_fetch", "type": "web_fetch_20260318", "max_uses": 2, "max_content_tokens": 5_000})


class Tools:
    definitions = ({"name": "look", "input_schema": {"type": "object"}},
                   {"name": "finish", "input_schema": {"type": "object"}})
    final, saving, page_tokens = ("finish",), ("keep",), 5_000
    answer = "Seen"

    def __init__(self):
        self.used, self.opened = [], []

    def use(self, name, given):
        self.used.append((name, given))
        return Answer("Saved", ends_run=True) if name == "finish" else Answer(self.answer)

    def page_opened(self, text, *addresses):
        self.opened.append((text, *addresses))


@pytest.fixture
def go(tmp_path):
    """Runs a script and returns why it failed, or None."""
    def go(*script, limits=LIMITS, clock=lambda: 0.0, web=(), answer="Seen"):
        go.claude, go.tools, go.spending = FakeClaude(*script), Tools(), Spending(limits.model,
                                                                                  limits.review_budget_usd)
        go.tools.definitions, go.tools.answer = [*Tools.definitions, *web], answer
        go.log, go.waits = tmp_path / "run.jsonl", []
        return run(Claude(go.claude.client, limits, clock, go.waits.append),
                   Assignment("Be careful", "Do it", go.tools), go.spending, RunLog(go.log, lambda: NOW))
    return go


def test_tools_are_used_until_the_result_is_handed_in(go):
    assert go(says(tool("look", at="A"), tool("look", at="B")), says(tool("finish"), tool("look", at="C"))) is None
    assert go.tools.used == [("look", {"at": "A"}), ("look", {"at": "B"}), ("finish", {})]  # Nothing after the end.
    first, second = go.claude.requests
    assert first["model"] == "claude-haiku-5-5" and first["output_config"] == {"effort": "high"}
    assert first["messages"] == [{"role": "user", "content": "Do it"}]
    assert second["messages"][:1] == first["messages"] and second["messages"][1]["role"] == "assistant"
    assert [(r["type"], r["content"]) for r in go.claude.results] == [("tool_result", "Seen")] * 2
    assert [r["tool_use_id"] for r in go.claude.results] == [block["id"] for block in second["messages"][1]["content"]]


def test_it_is_reminded_once(go):
    assert go(says(HELLO), says(tool("finish"))) is None
    assert "with finish" in go.claude.requests[1]["messages"][-1]["content"]
    assert go(says(HELLO)) == "It ended without handing in a result" and len(go.claude.requests) == 2


def test_an_empty_answer_is_not_sent_back(go):
    assert go(says(), says(tool("finish"))) is None
    assert [m["role"] for m in go.claude.requests[1]["messages"]] == ["user", "user"]


def test_a_paused_search_goes_on(go):
    assert go(says(HELLO, stop="pause_turn"), says(tool("finish"))) is None
    assert [m["role"] for m in go.claude.requests[1]["messages"]] == ["user", "assistant"]


@pytest.mark.parametrize("stop, text", [("refusal", "declined"), ("max_tokens", "too long"),
                                        ("model_context_window_exceeded", "stopped early")])
def test_other_endings_fail_and_run_no_tool(go, stop, text):
    assert text in go(says(tool("finish"), stop=stop)) and go.tools.used == []


def test_a_wrong_shape_is_asked_for_once_more(go):
    bad = says(tool("finish", x=1), stop="schema_enforcement_failed")
    assert go(bad, says(tool("finish"))) is None
    assert go.claude.requests[0]["messages"] == go.claude.requests[1]["messages"] and go.tools.used == [("finish", {})]
    assert go(bad) == "The answer had the wrong shape twice"


def test_only_pages_that_really_opened_count(go):
    go(says(fetch("https://a.example/1"), page("https://a.example/one"), fetch("https://b.example", "srv_2"),
            no_page("srv_2")), says(tool("finish")))
    assert go.tools.opened == [("The page", "https://a.example/one", "https://a.example/1")]


def test_a_page_that_arrives_with_the_next_answer_counts(go):
    """Claude asked for a page and for one of our tools at once: the page is loaded after our answer."""
    assert go(says(fetch("https://a.example/1"), tool("look")),
              says(page("https://a.example/one"), tool("finish"))) is None
    assert go.tools.opened == [("The page", "https://a.example/one", "https://a.example/1")]
    assert {r["type"] for r in go.claude.results} == {"tool_result"}  # Anything else in it would be refused.


# Limits

def test_a_run_that_keeps_going_is_stopped(go):
    assert go(says(tool("look"))) == "It needed more than 25 steps" and len(go.claude.requests) == 25


def test_the_cost_limit_stops_it_before_the_next_step(go):
    """80,000 tokens stored cost 0.01 and 16,000 written 0.008. The next step could cost 0.012 + 0.008."""
    script = says(tool("look"), read=0, stored=80_000, written=16_000)
    assert "limit of 0.05 USD" in go(script, limits=replace(LIMITS, review_budget_usd=0.05))
    assert len(go.claude.requests) == 2 and go.spending.cost_usd == pytest.approx(0.036)


def test_the_time_limit_stops_it(go):
    times = iter([0, 0, 300, 800, 841])
    assert "longer than 15 minutes" in go(says(tool("look")),
                                          clock=lambda: next(times)) and len(go.claude.requests) == 3


def test_after_enough_reading_only_the_final_tool_works(go):
    assert go(says(tool("look"), read=ENOUGH_READ + 1), says(tool("finish"), read=ENOUGH_READ + 1)) is None
    assert go.tools.used == [("finish", {})]
    assert go.claude.results[0]["is_error"] and "read enough" in go.claude.results[0]["content"]


def test_after_enough_reading_the_result_can_still_be_prepared(go):
    """The Researcher cannot hand in a rule before its idea is saved."""
    assert go(says(tool("look"), tool("keep"), read=ENOUGH_READ + 1), says(tool("finish"))) is None
    assert [name for name, _ in go.tools.used] == ["keep", "finish"]
    assert [r["is_error"] for r in go.claude.results] == [True, False]
    assert "still work before that: keep" in go.claude.results[0]["content"]


def test_long_answers_of_one_step_count_before_the_next_tool_runs(go):
    """69,100 tokens so far. Five more texts at once would pass 100,000, where Haiku costs five times as much."""
    looks = [tool("look", part=n) for n in range(5)]
    assert go(says(*looks, read=69_000), says(tool("finish")), answer="x" * 20_000) is None
    assert [r["is_error"] for r in go.claude.results] == [False, True, True, True, True] and len(go.tools.used) == 2


def search(number):
    return {"type": "server_tool_use", "id": number, "name": "web_search", "input": {"query": "x"}}


def found(number):
    return {"type": "web_search_tool_result", "tool_use_id": number, "content": []}


TAKEN_AWAY = {"role": "system", "content": [
    {"type": "tool_removal", "tool": {"type": "tool_reference", "name": name}} for name in ("web_search", "web_fetch")]}


def test_after_a_reminder_there_are_no_new_searches(go):
    """Anthropic would count `max_uses` from 0 again. The list of tools stays as it was, or old thinking is refused."""
    assert go(says(search("srv_1"), found("srv_1"), HELLO), says(tool("finish")), web=WEB) is None
    first, second = go.claude.requests
    assert "with finish" in second["messages"][-2]["content"] and second["messages"][-1] == TAKEN_AWAY
    assert first["tools"] == second["tools"] and TAKEN_AWAY not in first["messages"]


def test_after_enough_reading_there_are_no_new_searches(go):
    long = says(tool("look"), read=ENOUGH_READ + 1)
    assert go(long, long, says(tool("finish"), read=ENOUGH_READ + 1), web=WEB) is None
    assert [request["messages"].count(TAKEN_AWAY) for request in go.claude.requests] == [0, 1, 1]
    assert go.claude.requests[1]["messages"][-1] == TAKEN_AWAY and go.claude.results[0]["is_error"]


def test_a_page_that_is_still_loading_keeps_its_tool(go):
    """Anthropic refuses a request in which the tool of an open call is missing."""
    asked = says(fetch("https://a.example/1"), tool("look"), read=ENOUGH_READ + 1)
    arrived = says(page("https://a.example/1"), tool("look"), read=ENOUGH_READ + 1)
    assert go(asked, arrived, says(tool("finish"), read=ENOUGH_READ + 1), web=WEB) is None
    assert [TAKEN_AWAY in request["messages"] for request in go.claude.requests] == [False, False, True]


def test_an_answer_with_searches_is_not_asked_for_again(go):
    """It is thrown away, so Anthropic would not count its searches."""
    assert go(says(search("srv_1"), found("srv_1"), stop="schema_enforcement_failed"),
              web=WEB) == "The answer had the wrong shape"
    assert len(go.claude.requests) == 1


def test_the_next_step_can_use_only_what_is_left():
    limits = WebLimits(list(WEB), 5_000)
    assert limits.left() == {"searches": 3, "pages": 2, "page_tokens": 5_000}
    limits.count(BetaMessage.model_construct(content=[BetaServerToolUseBlock.model_construct(**search("srv_1"))]))
    assert limits.left()["searches"] == 2 and limits.take_away() == []  # Its result is still missing.
    limits.count(BetaMessage.model_construct(content=[BetaWebSearchToolResultBlock.model_construct(**found("srv_1"))]))
    assert limits.take_away() == [TAKEN_AWAY] and limits.take_away() == []
    assert limits.left() == {"searches": 0, "pages": 0, "page_tokens": 5_000}


def test_the_cost_check_counts_what_the_next_step_may_search_and_open():
    """All of it at the long price: 100,000 tokens stored, read again after each of 3 searches and 2 pages."""
    spending = Spending("claude-haiku-5-5", 1)
    spending.add_text("x" * 150_000)
    request = NextRequest(written=10_000, searches=3, pages=2, page_tokens=5_000)
    spending.add_lost(request)
    assert spending.context == 60_000
    assert spending.cost_usd == pytest.approx(0.1 * 0.625 + 0.5 * 0.05 + 0.01 * 2.5 + 3 * 0.01)
    assert spending.allows(NextRequest(written=10_000)) and not Spending("claude-haiku-5-5", 0.03).allows(request)


# The month

def test_the_month_counts_practice_cases_and_runs_that_were_cut_off(tmp_path):
    month = Month(tmp_path / "data" / "agent-spending.jsonl", replace(LIMITS, monthly_budget_usd=1.2))
    month.start("practice/1", NOW, 0.5)
    month.finish("practice/1", NOW, 0.1)
    month.start("cases/a", NOW, 0.5)  # Cut off: nobody knows its cost, so the most counts.
    assert month.spent(NOW) == pytest.approx(0.6)
    month.start("cases/b", NOW, 0.5)
    month.finish("cases/b", NOW, 0.2)
    with pytest.raises(AgentError, match=r"used 0\.80 of 1\.20 USD this month, practice included"):
        month.start("cases/c", NOW, 0.5)
    month.start("cases/c", datetime(2026, 8, 1, tzinfo=UTC), 0.5)


# Problems at Anthropic

def test_a_short_problem_fails_only_this_run(go):
    assert "HTTP 529" in go(problem(529, "overloaded_error")) and go.spending.cost_usd == 0
    assert "connection to Claude failed" in go(httpx2.ConnectError("x")) and go.spending.cost_usd == 0
    assert len(go.claude.requests) == 3 and go.waits == [2, 4]


def test_a_problem_that_passes_does_not_stop_the_run(go):
    assert go(problem(529, "overloaded_error"), httpx2.ConnectError("x"), says(tool("finish"))) is None
    assert go.claude.requests[0] == go.claude.requests[2]


@pytest.mark.parametrize("asked, waited", [("7", 7), ("900", 60), ("soon", 2)])
def test_it_waits_as_long_as_anthropic_asks(go, asked, waited):
    busy = problem(429, "rate_limit_error")
    busy.headers["retry-after"] = asked
    assert go(busy, says(tool("finish"))) is None and go.waits == [waited]


@pytest.mark.parametrize("lost, text", [(httpx2.ReadTimeout("x"), "too long"),
                                        (httpx2.ReadError("x"), "connection to Claude failed"),
                                        (httpx2.RemoteProtocolError("x"), "connection to Claude failed")])
def test_a_request_without_an_answer_counts_as_paid(go, lost, text):
    """Anthropic may have done the work, also when only the connection broke."""
    assert text in go(says(tool("look"), read=10_000), lost)
    assert go.spending.cost_usd > 0.001 + 3 * 0.008  # Three tries.


def test_lost_requests_cannot_pass_the_cost_limit(go):
    """Each may have cost 0.008. Two fit into 0.02."""
    assert "limit of 0.02 USD" in go(httpx2.ReadError("x"), limits=replace(LIMITS, review_budget_usd=0.02))
    assert len(go.claude.requests) == 2 and go.spending.cost_usd <= 0.02


@pytest.mark.parametrize("status, message, shown", [(401, "x", "does not accept the ANTHROPIC_API_KEY"),
                                                    (400, "Your credit is too low", "credit is too low"),
                                                    (404, "model sk-ant-only-for-the-tests", r"model \(key\)")])
def test_a_lasting_problem_stops_the_program_without_showing_the_key(go, status, message, shown):
    with pytest.raises(AgentError, match=shown) as error:
        go(problem(status, message=message))
    assert "sk-ant" not in str(error.value)
    # So that the log explains the stop.
    assert json.loads(go.log.read_text().splitlines()[-1])["end"] == str(error.value)


# Cost

def usage(read=0, stored=0, again=0, written=0, searches=0):
    return Usage(input_tokens=read, cache_creation_input_tokens=stored, cache_read_input_tokens=again,
                 output_tokens=written,
                 server_tool_use={"web_search_requests": searches, "web_fetch_requests": 0})


@pytest.mark.parametrize("model, used, cost", [
    ("claude-opus-5-6", usage(0, 70_000, 480_000, 10_000, 4), 0.35 + 0.096 + 0.20 + 0.04),
    ("claude-haiku-5-5", usage(10_000, 40_000, 50_000, 10_000), 0.001 + 0.005 + 0.0005 + 0.005),
    # Above 100,000 tokens: 5 times as much.
    ("claude-haiku-5-5", usage(10_000, 40_000, 50_001, 10_000), 0.005 + 0.025 + 0.00250005 + 0.025)])
def test_the_cost_of_a_request(model, used, cost):
    spending = Spending(model, 1)
    spending.add(used)
    assert spending.cost_usd == pytest.approx(cost)


def test_tokens_are_added_up():
    spending = Spending("claude-haiku-5-5", 1)
    spending.add_text("x" * 100)  # More than the 6 tokens that it really was.
    spending.add(usage(1, 2, 3, 4, 5))
    spending.add(usage(10, 20, 30, 40, 50))
    assert (spending.input_tokens, spending.cached_tokens, spending.output_tokens,
            spending.searches) == (33, 33, 44, 55)
    assert spending.context == 6 + 10 + 20 + 40


def test_rounds_of_searches_do_not_make_a_request_look_longer():
    """Numbers of the first real review. Anthropic added up 5 rounds, and the next request really had 134,373 tokens."""
    spending = Spending("claude-haiku-5-5", 1)
    for used in (usage(4, 7_873, 0, 160), usage(2, 971, 7_873, 704), usage(2, 16_988, 8_844, 946),
                 usage(10, 99_714, 340_895, 15_087)):
        spending.add(used)
    assert spending.context == 25_834 + 99_724 + 15_087
    spending.add(usage(2, 8_825, 125_546, 2_267))
    assert spending.context == 134_373 + 2_267


def test_the_first_request_can_use_what_another_run_stored():
    spending = Spending("claude-haiku-5-5", 1)
    spending.add_text("x" * 20_000)
    spending.add(usage(2, 1_000, 7_000, 100))
    assert spending.context == 8_102


def test_searches_in_the_first_answer_do_not_look_like_enough_reading():
    """Numbers of the second practice round of the Researcher. The next request really had 37,689 tokens, but 68,309
    were counted. So its idea was refused, and the round ended with nothing."""
    spending = Spending("claude-haiku-5-5", 2)
    spending.add_text("x" * 35_000)  # Instructions, tools and briefing. A guess of 14,000 tokens for about 9,000.
    spending.add(usage(8, 36_615, 31_686, 1_838))
    assert 37_689 < spending.context < 55_000
    spending.add(usage(2, 1_072, 36_615, 1_331))
    assert spending.context == 37_689 + 1_331


def test_a_model_without_a_known_price_is_refused():
    with pytest.raises(AgentError, match="price of claude-new is not known"):
        price_of("claude-new")


# Log

def test_the_log_shows_every_step_but_no_key(go):
    go(says({"type": "thinking", "thinking": "", "signature": "LONG"}, tool("look", at="A")), says(tool("finish")))
    text = go.log.read_text()
    steps = [next(key for key in json.loads(line) if key != "at") for line in text.splitlines()]
    assert steps == ["start", "claude", "tool", "claude", "tool", "end"]
    assert "Be careful" in text and "Seen" in text and "LONG" not in text and "sk-ant" not in text


def test_old_logs_are_deleted_and_nothing_else(tmp_path):
    logs = run_files_folder(tmp_path / "data" / "quant.db")
    delete_old_run_files(logs, NOW)  # The agents were never used.
    new_folder(logs, "practice", NOW)
    for name in ("20260101-120000-practice", "20260701-120000-cases", "20260101-120000 my notes", "notes"):
        (logs / name).mkdir()
    delete_old_run_files(logs, NOW)
    assert {p.name for p in logs.iterdir()} == {"20260702-000000-practice", "20260701-120000-cases",
                                                "20260101-120000 my notes", "notes"}
