"""Research rounds at the service: when they run, their limits, the background jobs, and what the Researcher sees."""
import json
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from clients import owner, researcher
from conftest import TREND_RULE
from fake_sharadar import NOW
from scanning import Inbox, put_on

from quant_service.advice import BudgetUsedUp, LimitReached, Refused, RoundOver
from quant_service.advice.programs import SignOfLife, save_sign_of_life
from quant_service.advice.research import (
    NewNote,
    RoundEnd,
    close_late_round,
    close_round,
    open_due_round,
    open_practice_round,
    open_round,
    save_draft,
    save_note,
    start_final_test,
    start_training,
    tell_researcher,
    what_is_left,
)
from quant_service.advice.research_facts import experiment_facts, research_briefing
from quant_service.advice.research_report import all_rounds, research_page
from quant_service.advice.runs import NewRun, RunResult, finish_run, start_run
from quant_service.config import AgentSettings, Effort, PassMarks
from quant_service.jobs import queue, service, worker
from quant_service.jobs.worker import Tools, run_next
from quant_service.monitor.checks import Name, run_checks
from quant_service.notifier.deliver import deliver
from quant_service.notifier.events import list_events
from quant_service.portfolio.trades import record_trade
from quant_service.registry import experiments, store
from quant_service.registry.store import NotAllowed
from quant_service.roles import Role
from quant_service.rules.engine import Side

R = Role.RESEARCHER
SATURDAY = datetime(2024, 7, 6, 9, tzinfo=UTC)  # The first of the month. 05:00 in New York.
RULE = """
strategy: NAME
market: US
idea: Stocks that rose keep rising
min_holding_months: 3
max_positions: 5
confirm_days: DAYS
rank_by: return_12m_rank
buy_when: {all: [{factor: return_12m_rank, op: ">=", value: {param: buy}}]}
sell_when: {any: [{factor: return_12m_rank, op: "<", value: 0.5}]}
params: {buy: {choices: [0.6, 0.7], default: 0.7}}
"""


def rule(name="us-idea", days=1):
    return RULE.replace("NAME", name).replace("DAYS", str(days))


def idea(conn, text="An idea"):
    return save_note(conn, NewNote(kind="idea", text=text, sources=["https://a.example/study"]), NOW)


def in_use(conn, now=NOW):
    """The agent program of the Researcher runs."""
    save_sign_of_life(conn, R, SignOfLife(spent_usd=0, started=True), now)


def work_off(conn, config, now=NOW):
    """The background jobs, as the daily service does them."""
    while run_next(conn, config, Tools(None, None), now):
        tell_researcher(conn, now)


def drafted(conn, name="us-idea", days=1):
    return save_draft(conn, R, rule(name, days), NOW)["id"]


def check(conn, config, name, now):
    return next((c.status, c.detail) for c in run_checks(conn, config, now) if c.name == name)


@pytest.fixture
def current(conn):
    return open_practice_round(conn, NOW)


@pytest.fixture
def easy(market, monkeypatch):
    """Marks that every rule reaches."""
    monkeypatch.setattr(experiments.checks, "_above_zero",
                        lambda name, value: experiments.CheckResult(name, value, 0, True))
    return replace(market, pass_marks=PassMarks(-9, 0, 99, 0, 0, 3))


# When a round runs

def test_a_round_starts_on_the_first_weekend_of_the_month_and_once(conn):
    open_due_round(conn, SATURDAY - timedelta(hours=12))  # Friday evening in New York.
    assert open_round(conn) is None
    open_due_round(conn, SATURDAY)
    first = open_round(conn)
    assert first["name"] == "2024-07" and first["ends_at"] == "2024-07-07T22:00:00+00:00"  # Sunday, 18:00.
    assert [(e["type"], e["payload"]) for e in list_events(conn, R)] == [("research.due", {"round_id": first["id"]})]
    close_round(conn, first["id"], RoundEnd(report="Done"), SATURDAY)
    for days in (0, 1, 7):
        open_due_round(conn, SATURDAY + timedelta(days=days))
    assert open_round(conn) is None
    open_due_round(conn, datetime(2024, 9, 1, 12, tzinfo=UTC))  # This Sunday belongs to a weekend of August.
    assert open_round(conn)["name"] == "2024-08"


def test_a_mac_that_was_off_starts_the_round_a_week_later(conn):
    open_due_round(conn, datetime(2024, 7, 7, 17, tzinfo=UTC))  # Only 5 hours are left.
    assert open_round(conn) is None
    open_due_round(conn, SATURDAY + timedelta(days=7))
    assert open_round(conn)["name"] == "2024-07"


def test_the_service_opens_rounds_only_if_they_can_prove_something(conn, market, monkeypatch):
    missed = []
    monkeypatch.setattr(service, "missed_days", lambda *_: missed)
    monkeypatch.setattr(worker, "plan", lambda *_: None)

    def turn(config=market, awake_since=SATURDAY):
        service.work(conn, config, Tools(None, None), lambda: SATURDAY, awake_since)
        return open_round(conn) is not None
    assert not turn()  # The Researcher was never started.
    in_use(conn)
    assert not turn(replace(market, mode="sample")) and not turn(awake_since=None)
    assert not turn(replace(market, agents=replace(market.agents, find_rules=False)))
    missed.append("2024-07-05")
    assert not turn()  # Friday's scan comes first.
    missed.clear()
    assert turn()


def test_a_late_round_is_closed_with_a_report_before_it_trains_again(conn, market, monkeypatch):
    monkeypatch.setattr(worker, "plan", lambda *_: None)
    open_due_round(conn, SATURDAY)
    idea(conn)
    start_training(conn, R, drafted(conn), NOW)
    inbox = Inbox()
    service.work(conn, market, Tools(None, inbox), lambda: SATURDAY + timedelta(days=3))
    assert open_round(conn) is None and conn.execute("SELECT COUNT(*) FROM experiments").fetchone()[0] == 0
    assert {e["status"] for e in list_events(conn, R)} == {"expired"}
    [(subject, text)] = inbox.emails
    assert subject == "Research round 2024-07 (not finished): 1 rule trained, no final test"
    assert "did not finish this round. Its time was over. This is what it did." in text
    assert "Stopped. The research round ended" in text and "  An idea" in text


# Limits

def test_each_new_strategy_needs_an_idea_and_there_are_two(conn, current):
    with pytest.raises(Refused, match="Save the idea"):
        drafted(conn)
    idea(conn)
    assert drafted(conn) == drafted(conn)  # The same rule is the same version.
    with pytest.raises(Refused, match="idea of its own"):
        drafted(conn, "us-other", 5)
    assert store.get_version(conn, drafted(conn, days=2))["version"] == 2  # An improvement needs no new idea.
    idea(conn)
    idea(conn)
    drafted(conn, "us-other", 3)
    with pytest.raises(LimitReached, match="already has 2 new strategies"):
        drafted(conn, "us-third", 4)
    assert store.created_by(conn, drafted(conn)) == "researcher"
    save_draft(conn, Role.OWNER, rule("yours", 9), NOW)  # The limits are not yours.


def test_six_training_runs_and_one_at_a_time(conn, market, current):
    version = save_draft(conn, Role.OWNER, rule(), NOW)["id"]
    for left in reversed(range(6)):
        start_training(conn, R, version, NOW)
        with pytest.raises(Refused, match="still busy"):
            start_training(conn, R, version, NOW)
        assert what_is_left(conn, current, NOW)["training_runs"] == left
        with conn:
            conn.execute("UPDATE jobs SET status = 'done'")
    with pytest.raises(LimitReached, match="No training runs are left"):
        start_training(conn, R, version, NOW)
    with pytest.raises(LimitReached, match="All 6 training runs"):
        drafted(conn, "us-more", 2)
    start_training(conn, Role.OWNER, version, NOW)


def test_a_new_name_gives_no_extra_final_tests(conn, easy):
    """The most important limit: every final test uses up the reserved years, whatever the rule is called."""
    def round_with_final_test(number, now):
        current = open_practice_round(conn, now)
        idea(conn)
        version = drafted(conn, f"us-idea-{number}", number)
        start_training(conn, R, version, now)
        work_off(conn, easy, now)
        job = start_final_test(conn, easy, R, version, now)
        work_off(conn, easy, now)
        assert job["key"] == f"final:{version}:1" and store.get_version(conn, version)["status"] == "paper"
        return current
    current = round_with_final_test(1, NOW)
    idea(conn)
    version = drafted(conn, "us-renamed", 7)
    start_training(conn, R, version, NOW)
    work_off(conn, easy)
    with pytest.raises(LimitReached, match="No final tests are left"):  # One in a round.
        start_final_test(conn, easy, R, version, NOW)
    for number in (2, 3, 4):
        current = round_with_final_test(number, NOW + timedelta(days=30 * number))
    assert what_is_left(conn, current, NOW + timedelta(days=150))["final_tests"] == 0
    current = open_practice_round(conn, NOW + timedelta(days=150))
    assert what_is_left(conn, current, NOW + timedelta(days=150))["final_tests"] == 0  # Four in a year.
    assert what_is_left(conn, current, NOW + timedelta(days=370))["final_tests"] == 1


def test_only_its_own_rules_that_pass_are_submitted(conn, market, current):
    idea(conn)
    yours, own = save_draft(conn, Role.OWNER, rule("yours", 9), NOW)["id"], drafted(conn)
    with pytest.raises(Refused, match="made yourself"):
        start_final_test(conn, market, R, yours, NOW)
    with pytest.raises(NotAllowed, match="must be trained first"):
        start_final_test(conn, market, R, own, NOW)
    start_training(conn, R, own, NOW)
    work_off(conn, market)
    with pytest.raises(NotAllowed, match="reserved years stay unused"):
        start_final_test(conn, market, R, own, NOW)
    assert what_is_left(conn, current, NOW)["final_tests"] == 1  # The refusal cost nothing.


def test_nothing_can_be_done_without_an_open_round(conn, current):
    idea(conn)
    version = drafted(conn)
    close_round(conn, current["id"], RoundEnd(report="Done"), NOW)
    for work in (lambda: idea(conn), lambda: drafted(conn, days=4), lambda: start_training(conn, R, version, NOW),
                 lambda: close_round(conn, current["id"], RoundEnd(report="Again"), NOW)):
        with pytest.raises(RoundOver):
            work()


def test_an_older_strategy_can_be_improved_without_a_new_idea(conn, market, current):
    idea(conn)
    start_training(conn, R, drafted(conn), NOW)
    work_off(conn, market)
    later = NOW + timedelta(days=30)
    open_practice_round(conn, later)
    improved = save_draft(conn, R, rule(days=2), later)
    assert improved["version"] == 2 and start_training(conn, R, improved["id"], later)["status"] == "queued"


def test_after_its_time_nothing_new_starts_in_a_round(conn, market, current):
    """The Mac wakes up on Monday, and the daily service has not closed the round yet."""
    idea(conn)
    version, late = drafted(conn), datetime.fromisoformat(current["ends_at"])
    run = NewRun(key="research:1-1", round_id=current["id"], model="x", prompt_version="x")
    for work in (lambda: start_training(conn, R, version, late), lambda: save_draft(conn, R, rule(days=4), late),
                 lambda: save_note(conn, NewNote(kind="lesson", text="x"), late),
                 lambda: start_run(conn, R, run, late, market.agents)):
        with pytest.raises(RoundOver, match="time of this research round is over"):
            work()
    start_training(conn, R, version, late - timedelta(seconds=1))
    close_round(conn, current["id"], RoundEnd(report="A report may be a little late"), late)


def test_a_training_run_that_waits_when_the_time_ends_is_cancelled(conn, market, monkeypatch):
    """Another job was busy until then."""
    open_due_round(conn, SATURDAY)
    idea(conn)
    times = iter([SATURDAY] * 4)
    late = SATURDAY + timedelta(days=2)
    monkeypatch.setattr(worker, "plan", lambda *_: queue.add_job(conn, "backup:x", queue.JobKind.BACKUP, {}, NOW))
    monkeypatch.setattr(worker, "_run", lambda conn, config, tools, job, now: ran.append(job["kind"]))
    ran = []
    service.work(conn, market, Tools(None, None), lambda: next(times, late))
    start_after = conn.execute("SELECT status FROM research_rounds").fetchone()[0]
    assert ran == ["backup"] and start_after == "closed"


def test_a_run_that_was_cut_off_does_not_use_up_the_round(conn, current):
    """A restart: nobody knows what the run used, so the most it may cost counts. That is 0.60 and not all 2.00."""
    settings = AgentSettings("x", Effort.HIGH, 10, 0.5, 15, 2, 0.6)
    run = NewRun(key="research:1-1", round_id=current["id"], model="x", prompt_version="x")
    for tries in (1, 2, 3):
        started = start_run(conn, R, run, NOW, settings)
        assert (started["attempt"], started["cost_usd"]) == (tries, 0.6)
        finish_run(conn, R, started["id"], RunResult(status="failed", cost_usd=0.6), NOW)
    left = start_run(conn, R, run.model_copy(update={"key": "research:1-2"}), NOW, settings)
    assert left["cost_usd"] == pytest.approx(0.2)


def test_the_runs_of_a_round_share_its_budget(conn, market, current):
    settings = AgentSettings("x", Effort.HIGH, 10, 0.5, 15, 2, 2)

    def begin(event, round_id=current["id"], limits=settings):
        run = NewRun(key=f"research:{round_id}-{event}", round_id=round_id, model="x", prompt_version="x")
        return start_run(conn, R, run, NOW, limits)
    first = begin(1)
    assert first["cost_usd"] == 2
    finish_run(conn, R, first["id"], RunResult(status="done", cost_usd=1.25), NOW)
    second = begin(2)
    assert second["cost_usd"] == 0.75
    finish_run(conn, R, second["id"], RunResult(status="done", cost_usd=0.72), NOW)
    with pytest.raises(BudgetUsedUp, match=r"research round used its 2\.00 USD"):
        begin(3)
    with pytest.raises(BudgetUsedUp, match="this month"):
        begin(3, limits=replace(settings, round_budget_usd=12, research_run_budget_usd=12))
    with pytest.raises(RoundOver):
        begin(3, round_id=99)


# Training in the background

def test_a_training_run_ends_with_an_event_for_the_researcher(conn, market, current):
    idea(conn)
    job = start_training(conn, R, drafted(conn), NOW)
    assert store.experiments(conn, 1) == []
    work_off(conn, market)
    [run] = store.experiments(conn, 1)
    assert (run["status"], run["job_id"]) == ("done", job["id"])
    tell_researcher(conn, NOW)  # Once is enough.
    assert [e["payload"] for e in list_events(conn, R) if e["type"] == "experiment.finished"] == [
        {"round_id": current["id"], "job_id": job["id"]}]
    with conn:  # The program was stopped after the result was saved, but before the job was.
        conn.execute("UPDATE jobs SET status = 'queued'")
    work_off(conn, market)
    assert len(store.experiments(conn, 1)) == 1


def test_a_training_run_that_crashes_is_given_up_and_the_researcher_hears_of_it(conn, market, current, monkeypatch):
    monkeypatch.setattr(experiments, "train", lambda *_: 1 / 0)
    idea(conn)
    start_training(conn, R, drafted(conn), NOW)
    for minutes in range(0, 30, 10):
        assert not any(e["type"] == "experiment.finished" for e in list_events(conn, R))
        work_off(conn, market, NOW + timedelta(minutes=minutes))
    assert list_events(conn, R)[0]["type"] == "experiment.finished"
    facts = research_briefing(conn, market, NOW)["round"]
    [tried] = facts["training_runs_and_final_tests"]
    assert tried["status"] == "failed" and "ZeroDivisionError" in tried["error"] and not facts["is_busy"]


def test_a_rule_that_cannot_be_trained_is_not_tried_again(conn, market, current, monkeypatch):
    idea(conn)
    version = drafted(conn)
    start_training(conn, R, version, NOW)
    with conn:
        conn.execute("UPDATE strategy_versions SET status = 'failed'")
    work_off(conn, market)
    assert conn.execute("SELECT status, attempts FROM jobs").fetchone()[:] == ("failed", 1)


def test_the_researchers_events_wait_for_the_whole_round(conn):
    open_due_round(conn, SATURDAY)
    for mailer in (None, Inbox()):
        deliver(conn, mailer, SATURDAY + timedelta(hours=36))
    assert list_events(conn, R)[0]["status"] == "pending"


# What it sees

def test_of_a_final_test_it_sees_only_passed_or_failed(conn, easy):
    open_practice_round(conn, datetime.now(UTC))
    idea(conn)
    version = drafted(conn)
    api, yours = researcher(easy), owner(easy)
    assert api.post(f"/v1/versions/{version}/experiments").status_code == 202
    work_off(conn, easy, datetime.now(UTC))
    training = api.get("/v1/experiments/1").json()
    assert training["on_unseen_years"]["closed_trades"] > 0 and len(training["checks"]) == 6
    assert len(training["each_variation_on_all_unseen_years"]) == 2
    assert api.post(f"/v1/versions/{version}/submit").status_code == 202
    work_off(conn, easy, datetime.now(UTC))
    assert api.get("/v1/experiments/2").json() == {
        "id": 2, "version_id": version, "kind": "final", "status": "done", "strategy": "us-idea", "version": 1,
        "is_practice": False, "result": "passed"}
    assert api.get("/v1/experiments/3").status_code == 404
    figures = yours.get("/v1/experiments/2").json()["summary"]
    seen = api.get("/v1/research/briefing").text
    for name in ("yearly_return", "total_return", "index_total_return", "worst_fall"):
        assert str(figures[name]) not in seen and str(round(figures[name], 4)) not in seen, name
    assert api.get("/v1/research/briefing").json()["strategies"][0]["final_test"] == {"result": "passed",
                                                                                     "is_practice": False}
    for address in ("/reports/2", "/v1/versions/1/checks", "/v1/strategies/us-idea", "/v1/portfolio", "/v1/signals"):
        assert api.get(address).status_code == 403, address
    history = conn.execute("SELECT to_status, changed_by FROM strategy_status_history ORDER BY id").fetchall()
    assert [tuple(row) for row in history] == [("draft", "researcher"), ("testing", "researcher"), ("paper", "checks")]


def test_a_final_test_that_stopped_says_nothing_more(conn, easy, current):
    idea(conn)
    conn.execute("INSERT INTO experiments (version_id, kind, is_practice, status, code_version, config, error, started_at) "
                 "VALUES (?, 'final', 0, 'failed', 'x', '{}', 'Return was 7%', 'x')", (drafted(conn),))
    assert "7%" not in json.dumps(experiment_facts(conn, 1))


def test_the_briefing_says_nothing_about_what_you_hold(conn, market, current):
    version = put_on(conn, TREND_RULE)
    record_trade(conn, "S03", Side.BUY, 137, 41.5, 1, NOW)
    store.retire(conn, TREND_RULE.strategy, "I sold my S03", NOW)
    facts = research_briefing(conn, market, NOW)
    text = json.dumps(facts)
    assert facts["strategies"][0]["version_id"] == version and facts["strategies"][0]["status"] == "retired"
    assert not [private for private in ("S03", "137", "41.5", "holding\"", "sold") if private in text]
    assert facts["round"]["left"] == {"new_strategies": 2, "training_runs": 6, "final_tests": 1}
    assert set(facts["rule_format"]["factors"]) == set(owner(market).get("/v1/factors").json())


def test_the_example_in_the_briefing_is_a_good_rule(conn, market, current):
    api = researcher(market)
    example = api.get("/v1/research/briefing").json()["rule_format"]["example"]
    assert api.post("/v1/strategies/validate", json={"rule": example}).json()["strategy"] == "us-example"
    refused = api.post("/v1/strategies/validate", json={"rule": example.replace("months: 3", "months: 1")})
    assert refused.status_code == 422 and "min_holding_months" in refused.json()["error"]["message"]


def test_results_of_practice_are_marked_as_practice(conn, market, easy, current):
    """Otherwise a test on the free sample would later look like a real one."""
    sample = replace(easy, mode="sample")
    idea(conn)
    version = drafted(conn)
    start_training(conn, R, version, NOW)
    work_off(conn, sample)
    start_final_test(conn, sample, R, version, NOW)
    work_off(conn, sample)
    briefing = research_briefing(conn, market, NOW)
    facts = briefing["strategies"][0]
    assert facts["training"]["is_practice"] and facts["final_test"]["is_practice"] and briefing["round"]["is_practice"]


def test_later_rounds_see_the_lessons_of_earlier_ones(conn, market, current):
    idea(conn)
    save_note(conn, NewNote(kind="lesson", text="Too few trades", version_id=drafted(conn)), NOW)
    with pytest.raises(Refused, match="no version"):
        save_note(conn, NewNote(kind="lesson", text="x", version_id=77), NOW)
    close_round(conn, current["id"], RoundEnd(report="One idea, dropped"), NOW)
    assert research_briefing(conn, market, NOW)["round"] is None
    open_practice_round(conn, NOW + timedelta(minutes=1))
    [earlier] = research_briefing(conn, market, NOW)["earlier_rounds"]
    assert earlier["report"] == "One idea, dropped"
    assert [(note["kind"], note["text"]) for note in earlier["notes"]] == [("idea", "An idea"),
                                                                          ("lesson", "Too few trades")]


# What you see

def test_you_get_every_figure_in_an_email_and_on_a_page(conn, easy, current):
    idea(conn, "Momentum <script>\nNew line")
    version = drafted(conn)
    for start in (lambda: start_training(conn, R, version, NOW), lambda: start_final_test(conn, easy, R, version, NOW)):
        start()
        work_off(conn, easy)
    save_note(conn, NewNote(kind="factor_wish", text="Share buybacks", sources=["https://a.example/1"]), NOW)
    close_round(conn, current["id"], RoundEnd(report="One rule passed."), NOW)
    inbox = Inbox()
    deliver(conn, inbox, NOW)
    subject, text = next(email for email in inbox.emails if "round" in email[0])
    assert subject.startswith("Practice round 20") and subject.endswith("1 rule trained, final test passed")
    assert "The Researcher finished this round." in text and "  One rule passed." in text
    assert "Final test of us-idea version 1: Rule " in text and "Passed all 7 checks" in text
    assert re.search(r"\n    Pass: Closed trades on unseen years: \d+\. Needed: Above 0\n", text)
    assert re.search(r"\n    Pass: Return above the index fund on the reserved years: -?[\d.]+%\. Needed: Above", text)
    assert "Momentum <script> New line" in text  # In one line, so that it cannot look like the service's own words.
    assert "Share buybacks https://a.example/1" in text and "needs code" in text and "localhost:8322/research" in text
    page = owner(easy).get("/research").text
    assert "<script>" not in page.replace("<script>{", "") and "Momentum &lt;script&gt;" in page
    assert '<a href="/reports/2">Final test</a>' in page and "Passed all 7 checks" in page


def test_the_page_explains_when_there_is_nothing_yet(conn, current):
    assert "first weekend of a month" in research_page([])
    assert "is open until" in research_page(all_rounds(conn))


def test_a_report_or_a_reason_but_not_both(market, current):
    api, address = researcher(market), f"/v1/research/rounds/{current['id']}/finish"
    for wrong in ({}, {"report": "x", "unfinished_because": "y"}):
        assert api.post(address, json=wrong).status_code == 422
    assert api.post(address, json={"report": "x"}).status_code == 200
    again = api.post(address, json={"report": "x"})
    assert again.status_code == 409 and again.json()["error"]["code"] == "ROUND_OVER"


# The status page

def test_unfinished_rounds_show_on_the_status_page(conn, market):
    def state(config=market, now=SATURDAY):
        return check(conn, config, Name.RESEARCHER, now)
    assert state() == ("ok", "Never started")
    assert "free sample" in state(replace(market, mode="sample"))[1]
    in_use(conn, SATURDAY)
    assert state() == ("ok", "No round has ended yet")
    for month, status in ((0, "warning"), (28, "problem")):
        now = SATURDAY + timedelta(days=month)
        open_due_round(conn, now)
        close_late_round(conn, now + timedelta(days=2))
        assert state(now=now + timedelta(days=2))[0] == status
        assert state(now=now + timedelta(days=10))[0] == "ok"
    open_due_round(conn, now + timedelta(days=35))
    close_round(conn, open_round(conn)["id"], RoundEnd(report="x"), now + timedelta(days=35))
    assert state(now=now + timedelta(days=36)) == ("ok", "The round 2024-09 was finished")


def test_a_silent_researcher_shows_in_the_check_of_the_agent_program(conn, market):
    only_research = replace(market, agents=replace(market.agents, review_signals=False))
    in_use(conn, SATURDAY)
    assert check(conn, only_research, Name.AGENTS, SATURDAY)[0] == "ok"
    status, detail = check(conn, only_research, Name.AGENTS, SATURDAY + timedelta(hours=2))
    assert status == "problem" and "Researcher" in detail and "rounds do not go on" in detail
    save_sign_of_life(conn, R, SignOfLife(spent_usd=39.9, problem="No credit"), SATURDAY)
    assert "The Researcher cannot work now. No credit" in check(conn, only_research, Name.AGENTS, SATURDAY)[1]
    assert check(conn, only_research, Name.SPENDING, SATURDAY)[0] == "problem"


def test_a_long_training_run_does_not_look_like_a_stopped_service(conn, market):
    conn.execute("INSERT INTO service_runs (started_at, heartbeat_at, after_crash) VALUES (?, ?, 0)",
                 (NOW.isoformat(), NOW.isoformat()))
    conn.execute("INSERT INTO jobs (key, kind, payload, status, next_try_at, created_at, started_at) "
                 "VALUES ('train:1:1', 'train', '{}', 'running', 'x', 'x', ?)", (NOW.isoformat(),))
    assert check(conn, market, Name.SERVICE, NOW + timedelta(hours=5))[0] == "ok"
    assert check(conn, market, Name.SERVICE, NOW + timedelta(hours=7))[0] == "problem"
