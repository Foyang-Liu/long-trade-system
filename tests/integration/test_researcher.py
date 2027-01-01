"""The Researcher's program with the real service and its background jobs, and a pretend Claude."""
import json
import shutil
import sys
import threading
import time
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from clients import researcher, trader
from fake_claude import FakeClaude, fetch, page, problem, says, tool
from test_research_rounds import rule

from agents import AgentError, main
from agents.program import Job, run_together
from agents.researcher.daily import Rounds
from agents.researcher.practice import practise_round
from agents.researcher.record import Researcher
from agents.researcher.service import ResearchService
from agents.runner import ENOUGH_READ
from agents.service import Service, StartedRun
from agents.settings import Settings, load_settings
from quant_service.advice.research import RoundEnd, close_round, open_practice_round
from quant_service.config import AgentSettings, Effort
from quant_service.db import connect
from quant_service.jobs.practice import ResearchWorker
from quant_service.jobs.worker import Tools

LIMITS = AgentSettings("claude-haiku-5-5", Effort.HIGH, 10, 0.5, 15, 2, 0.6)
PAPER = "https://research.example/momentum"
IDEA = says(fetch(PAPER), page(PAPER), tool("save_idea", text="News spreads slowly", sources=[PAPER]))
TRAIN = says(tool("train_rule", rule=rule()))
LESSON = says(tool("save_note", kind="lesson", text="Too few stocks", version_id=1))
FINISH = says(tool("finish_round", report="One idea, dropped."))


@pytest.fixture
def used(market):
    return replace(market, mode="sample", agents=LIMITS, is_practice=True)


@pytest.fixture
def program(conn, used, tmp_path):
    """Call with Claude's answers. A practice round is open."""
    def start(*script, limits=LIMITS):
        start.claude = FakeClaude(*script)
        service = ResearchService(researcher(replace(used, agents=limits)), sleep=lambda _: None)
        start.researcher = Researcher(Settings(limits, tmp_path / "agent-runs", "", "", ""), service,
                                      start.claude.client, lambda: datetime.now(UTC) + start.later)
        return Rounds(start.researcher)
    start.later = timedelta()
    return start


@pytest.fixture
def background(used):
    with ResearchWorker(used, Tools(None, None), lambda: datetime.now(UTC), seconds=0.02):
        yield


def wait_for(condition):
    for _ in range(1_000):
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("Waited too long")


def turn(program):
    """Start what is due, let it end, and hand it in."""
    program.turn()
    wait_for(lambda: all(job.is_over for job in program._jobs.values()))
    program.turn()


def rows(conn, query):
    return [tuple(row) for row in conn.execute(query)]


def closed(conn):
    return rows(conn, "SELECT report, unfinished_because FROM research_rounds WHERE status = 'closed'")


def test_a_whole_round_from_the_idea_to_the_report(conn, program, background):
    open_practice_round(conn, datetime.now(UTC))
    rounds = program(IDEA, TRAIN, LESSON, FINISH)
    turn(rounds)
    wait_for(lambda: rows(conn, "SELECT COUNT(*) FROM events WHERE type = 'experiment.finished'") == [(1,)])
    turn(rounds)
    assert closed(conn) == [("One idea, dropped.", None)]
    assert rows(conn, "SELECT kind, text, sources FROM research_notes") == [
        ("idea", "News spreads slowly", json.dumps([PAPER])), ("lesson", "Too few stocks", "[]")]
    assert rows(conn, "SELECT agent, status, key FROM agent_runs") == [("researcher", "done", "research:1-1"),
                                                                       ("researcher", "done", "research:1-2")]
    assert {status for status, in rows(conn, "SELECT status FROM events WHERE recipient = 'researcher'")} <= {
        "confirmed", "expired"}
    first, second = program.claude.requests[0]["messages"][0]["content"], program.claude.requests[2]["messages"][0]["content"]
    assert "Nothing was trained yet" in first and "The newest result is there" in second and '"kind": "train"' in second
    asked = len(program.claude.requests)
    turn(rounds)
    assert len(program.claude.requests) == asked  # Nothing is left to do.


def test_an_idea_can_be_saved_and_trained_after_much_reading(conn, program):
    open_practice_round(conn, datetime.now(UTC))
    turn(program({**IDEA, "usage": says(read=ENOUGH_READ + 1)["usage"]}, TRAIN))
    assert rows(conn, "SELECT kind FROM research_notes") == [("idea",)]
    assert rows(conn, "SELECT kind, status FROM jobs") == [("train", "queued")]


def test_a_restart_during_a_training_run_waits_for_its_result(conn, program):
    """The program was stopped after the training was started, and before the event was confirmed."""
    open_practice_round(conn, datetime.now(UTC))
    turn(program(IDEA, TRAIN))
    with conn:
        conn.execute("UPDATE events SET status = 'pending'")
    turn(program(FINISH))
    assert program.claude.requests == [] and closed(conn) == []
    assert rows(conn, "SELECT status FROM events") == [("confirmed",)]


def test_a_failed_run_is_tried_again_later_and_then_the_round_ends(conn, program):
    open_practice_round(conn, datetime.now(UTC))
    rounds = program(says(stop="refusal"))
    for tries in (1, 2, 3):
        turn(rounds)
        turn(rounds)  # Not before 10 minutes have passed.
        assert rows(conn, "SELECT COUNT(*) FROM agent_runs WHERE status = 'failed'") == [(tries,)]
        program.later += timedelta(minutes=11)
    turn(rounds)
    [(report, reason)] = closed(conn)
    assert report is None and "failed 3 times" in reason


def test_a_used_up_budget_ends_the_round_with_a_report(conn, program):
    open_practice_round(conn, datetime.now(UTC))
    turn(program(IDEA, limits=replace(LIMITS, round_budget_usd=0.01)))
    assert "used its 0.01 USD" in closed(conn)[0][1] and program.claude.requests == []


def test_a_lasting_problem_is_shown_to_you(conn, program):
    open_practice_round(conn, datetime.now(UTC))
    turn(program(problem(401, "authentication_error")))
    assert rows(conn, "SELECT agent, problem FROM agent_programs") == [
        ("researcher", "Anthropic does not accept the ANTHROPIC_API_KEY in .env.agents")]
    assert closed(conn) == []


def test_a_round_that_ends_during_a_run_costs_no_second_run(conn, used, program):
    current_id = open_practice_round(conn, datetime.now(UTC))["id"]
    rounds = program(IDEA, TRAIN)
    service = program.researcher.service

    def too_late(note):
        with closing(connect(used.database)) as own:  # This is another thread.
            close_round(own, current_id, RoundEnd(unfinished_because="Its time was over"), datetime.now(UTC))
        return ResearchService.save_note(service, note)
    service.save_note = too_late
    turn(rounds)
    turn(rounds)
    assert closed(conn) == [(None, "Its time was over")] and rows(conn, "SELECT * FROM jobs") == []
    assert rows(conn, "SELECT status, error FROM agent_runs") == [("failed", "The round ended during this run")]
    assert len(program.claude.requests) == 1


def test_a_run_that_ends_while_the_program_stops_does_not_hide_the_stop(conn, program):
    """Otherwise the status page would show a problem that is none."""
    open_practice_round(conn, datetime.now(UTC))
    rounds = program(FINISH)
    turn(rounds)
    rounds._jobs[1] = Job(work=None, run=StartedRun(1, 0.5))  # The service has its result already.
    stop = threading.Event()
    stop.set()
    rounds.run(stop)
    assert rows(conn, "SELECT stopped_at IS NOT NULL FROM agent_programs") == [(1,)]


def test_the_practice_command_shows_every_step(conn, used, program, background):
    submit = says(tool("submit_rule", version_id=1))
    program(IDEA, TRAIN, submit, FINISH)
    assert list(practise_round(program.researcher, lambda _: time.sleep(0.02))) == [
        "Training of us-idea version 1 started", "Final test of version number 1 started", "The round is finished"]
    folder = used.database.parent / "emails"
    wait_for(lambda: list(folder.glob("*.txt")))
    text = next(folder.glob("*.txt")).read_text()
    assert "Practice round" in text and "One idea, dropped." in text and "practice on the free sample" in text
    assert rows(conn, "SELECT status FROM strategy_versions") == [("draft",)]  # Practice changes no status.


def test_practice_gives_up_after_three_failures(conn, program):
    program(says(stop="refusal"))
    lines = list(practise_round(program.researcher, lambda _: None))
    assert lines == ["This run failed. Claude declined to answer"] * 3
    assert closed(conn)[0][1].startswith("3 runs in a row failed")


def test_practice_never_touches_the_real_service(conn, market, program):
    real = program(FINISH)._researcher
    real = replace(real, service=ResearchService(researcher(market)))
    with pytest.raises(AgentError, match="real service"):
        list(practise_round(real))
    assert researcher(market).post("/v1/practice/round").status_code == 404


# Both agents in one program

def test_a_refused_key_does_not_stop_the_other_agent(conn, program, caplog):
    """The agents were started again with a new key, but the service was not."""
    open_practice_round(conn, datetime.now(UTC))
    rounds = program(FINISH)
    client = rounds._service._client
    right, client.headers["authorization"] = client.headers["authorization"], "Bearer unknown"
    rounds._look()
    rounds._look()
    assert caplog.text.count("does not accept this key") == 1 and "Researcher: " in caplog.text
    client.headers["authorization"] = right
    rounds._look()
    assert rows(conn, "SELECT agent FROM agent_programs") == [("researcher",)]


def test_a_restart_during_a_run_starts_it_again(conn, program):
    open_practice_round(conn, datetime.now(UTC))
    service = program(FINISH)._service
    service.start_run("research:1-1", "x", "x", round_id=1)  # The program ended here without a word.
    conn.execute("UPDATE agent_runs SET seen_at = started_at")
    conn.commit()
    turn(program(FINISH))
    assert rows(conn, "SELECT attempt, status FROM agent_runs") == [(1, "failed"), (2, "done")]
    assert closed(conn) == [("One idea, dropped.", None)]


class Fake:
    def __init__(self, work):
        self.work, self.ended = work, False

    def run(self, stop):
        self.work(stop)
        self.ended = True


def test_if_one_agent_ends_with_an_error_the_whole_program_ends():
    def broken(stop):
        raise ZeroDivisionError
    first = Fake(lambda stop: stop.wait(5))
    with pytest.raises(ZeroDivisionError):
        run_together([first, Fake(broken)], threading.Event())
    assert first.ended
    second = Fake(lambda stop: stop.wait(5))
    with pytest.raises(ZeroDivisionError):
        run_together([Fake(broken), second], threading.Event())
    assert second.ended


@pytest.fixture
def folder(tmp_path, used, monkeypatch):
    shutil.copy(Path(__file__).parents[2] / "config.yaml", tmp_path)
    (tmp_path / ".env.agents").write_text("ANTHROPIC_API_KEY=x\nTRADER_KEY=a\nRESEARCHER_KEY=b\nSEC_CONTACT=me@a.example\n")
    monkeypatch.chdir(tmp_path)
    config = replace(used, agents=load_settings(tmp_path, ()).agents)
    monkeypatch.setattr(main, "_service", lambda *_: Service(trader(config), sleep=lambda _: None))
    monkeypatch.setattr(main, "_research_service", lambda *_: ResearchService(researcher(config), sleep=lambda _: None))
    monkeypatch.setattr(main, "connect", lambda key: FakeClaude(FINISH).client)
    monkeypatch.setattr("agents.program.LOOK_WHEN_BUSY_SECONDS", 0.05)
    monkeypatch.setattr("signal.signal", lambda *_: None)
    return tmp_path


def command(monkeypatch, *words):
    monkeypatch.setattr(sys, "argv", ["agents", *words])
    main.main()


def test_run_works_for_both_agents(conn, used, folder, monkeypatch, capsys):
    open_practice_round(conn, datetime.now(UTC))
    stop = threading.Event()
    monkeypatch.setattr(main, "threading", type("T", (), {"Event": staticmethod(lambda: stop)}))

    def wait():
        with closing(connect(used.database)) as own:
            wait_for(lambda: closed(own) and rows(own, "SELECT 1 FROM agent_programs WHERE agent = 'trader'"))
        stop.set()
    threading.Thread(target=wait, daemon=True).start()
    command(monkeypatch, "run")
    assert rows(conn, "SELECT agent, stopped_at IS NOT NULL FROM agent_programs ORDER BY agent") == [("researcher", 1),
                                                                                                     ("trader", 1)]
    command(monkeypatch, "status")
    assert "Research round: none is open" in capsys.readouterr().out


def test_without_its_key_only_the_trader_runs(conn, used, folder, monkeypatch, capsys):
    path = folder / ".env.agents"
    path.write_text(path.read_text().replace("RESEARCHER_KEY=b\n", ""))
    ran = []
    monkeypatch.setattr("agents.program.run_together", lambda programs, stop: ran.extend(programs))
    command(monkeypatch, "run")
    assert [type(program).__name__ for program in ran] == ["Daily"]
    assert "has no RESEARCHER_KEY. Run: uv run quant keys" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="RESEARCHER_KEY"):
        command(monkeypatch, "practice-round")


def test_the_researcher_can_be_switched_off(folder, monkeypatch, capsys):
    path = folder / "config.yaml"
    path.write_text(path.read_text().replace("find_rules: true", "find_rules: false").replace("review_signals: true",
                                                                                              "review_signals: false"))
    command(monkeypatch, "run")
    out = capsys.readouterr().out
    assert "The Trader is switched off" in out and "The Researcher is switched off" in out
