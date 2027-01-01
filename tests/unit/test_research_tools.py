"""The Researcher's tools against a pretend service."""
import pytest

from agents.budget import NextRequest, Spending
from agents.researcher.record import _affordable_web, _what_now, prompt_version
from agents.researcher.tools import MOST_PAGES, MOST_SEARCHES, WEB, ResearchTools, definitions
from agents.runner import MOST_OUTPUT
from agents.service import ServiceRefused
from agents.web_pages import same_page

PAGE = "https://www.a.example/paper/"


class PretendService:
    """Remembers what it was asked. `refuses` is an error code."""

    def __init__(self, refuses=None):
        self.calls, self.refuses = [], refuses

    def __getattr__(self, name):
        def call(*given):
            self.calls.append((name, *given))
            if self.refuses:
                raise ServiceRefused(self.refuses, "Not now")
            return {"id": 7, "strategy_id": "us-idea", "version": 2}
        return call


@pytest.fixture
def tools():
    return ResearchTools(3, PretendService(), WEB)


def test_an_idea_names_only_pages_that_were_opened(tools):
    given = {"text": "It works because", "sources": ["https://a.example/paper"]}
    assert "did not open https://a.example/paper" in tools.use("save_idea", given).text and not tools.service.calls
    tools.page_opened("text", PAGE)
    assert tools.use("save_idea", given).text == "Saved"
    [(name, note)] = tools.service.calls
    assert (name, note.kind, note.sources) == ("save_note", "idea", ["https://a.example/paper"])


def test_an_idea_needs_research(tools):
    tools.page_opened("text", PAGE)
    answer = tools.use("save_idea", {"text": "From memory", "sources": []})
    assert answer.is_error and "at least one page" in answer.text and tools.service.calls == []


def test_without_money_for_the_web_no_new_idea_is_started():
    tools = ResearchTools(3, PretendService(), [])
    answer = tools.use("save_idea", {"text": "x", "sources": []})
    assert answer.is_error and "Too little" in answer.text and tools.service.calls == []


def test_training_saves_the_rule_and_ends_the_run(tools):
    answer = tools.use("train_rule", {"rule": "strategy: x"})
    assert answer.ends_run and tools.service.calls == [("save_rule", "strategy: x"), ("train", 7)]
    assert tools.outcome == "training of us-idea version 2 started"


def test_submitting_and_finishing_end_the_run(tools):
    assert tools.use("submit_rule", {"version_id": 7}).ends_run and tools.service.calls == [("submit", 7)]
    assert tools.use("finish_round", {"report": "Two ideas,\nboth dropped"}).ends_run
    name, round_id, end = tools.service.calls[-1]
    assert (name, round_id, end.report, end.unfinished_because) == ("finish_round", 3, "Two ideas, both dropped", None)


def test_a_refusal_of_the_service_reaches_claude():
    tools = ResearchTools(3, PretendService("LIMIT_REACHED"), [])
    for name, given in (("train_rule", {"rule": "x"}), ("submit_rule", {"version_id": 1}),
                        ("check_rule", {"rule": "x"}), ("get_experiment", {"experiment_id": 1})):
        answer = tools.use(name, given)
        assert answer.is_error and "Not now" in answer.text and not answer.ends_run and not answer.failed, name


def test_a_round_that_ended_meanwhile_ends_the_run():
    answer = ResearchTools(3, PretendService("ROUND_OVER"), []).use("train_rule", {"rule": "x"})
    assert answer.failed == "The round ended during this run"


@pytest.mark.parametrize("name, given", [
    ("save_idea", {"text": "", "sources": []}), ("save_idea", {"text": "x", "sources": ["http://plain.example"]}),
    ("save_note", {"kind": "gossip", "text": "x", "version_id": None}), ("finish_round", {"report": "x" * 2001}),
    ("submit_rule", {"version_id": "newest"}), ("get_experiment", {"experiment_id": None}), ("buy_stock", {})])
def test_bad_input_is_explained_and_changes_nothing(tools, name, given):
    answer = tools.use(name, given)
    assert answer.is_error and answer.text and tools.service.calls == []


def test_a_bug_is_not_explained_away_as_bad_input(tools, monkeypatch):
    def broken(*_):
        raise TypeError("A bug")
    monkeypatch.setattr(tools, "service", type("S", (), {"experiment": broken})())
    with pytest.raises(TypeError, match="A bug"):
        tools.use("get_experiment", {"experiment_id": 1})


def test_every_tool_has_a_description_and_the_final_ones_exist(tools):
    names = {tool["name"] for tool in tools.definitions}
    assert set(tools.final) < names and all(tool["strict"] and tool["description"] for tool in definitions([]))
    assert {"web_search", "web_fetch"} == names - {tool["name"] for tool in definitions([])}
    assert len(prompt_version()) == 12


def test_the_web_is_left_out_when_little_money_is_left():
    assert _affordable_web("claude-haiku-5-5", 2, "x" * 20_000) == WEB
    assert _affordable_web("claude-haiku-5-5", 0.1, "x" * 20_000) == []
    assert Spending("claude-haiku-5-5", 2).limit_usd == 2


def test_studies_in_pdfs_fit_the_limit_of_a_run():
    """A PDF is never shortened. Two of them had 170,000 tokens in the third practice round."""
    first = Spending("claude-haiku-5-5", 0.6)
    first.add_text("x" * 35_000)
    assert first.allows(NextRequest(MOST_OUTPUT, MOST_SEARCHES, MOST_PAGES, 125_000))
    assert not first.allows(NextRequest(MOST_OUTPUT, 10, 10, 125_000))


def test_the_task_says_where_the_round_is():
    fresh = {"newest_result": None, "training_runs_and_final_tests": []}
    assert "Nothing was trained" in _what_now(fresh)
    assert "could not be finished" in _what_now({**fresh, "training_runs_and_final_tests": [{}]})
    assert "newest result" in _what_now({**fresh, "newest_result": {"id": 1}})


def test_the_same_page_has_many_addresses():
    assert same_page(PAGE) == same_page(" https://a.example/paper") != same_page("https://a.example/paper?page=2")
