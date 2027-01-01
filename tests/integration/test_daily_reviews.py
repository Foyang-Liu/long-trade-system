"""The Trader in the daily run: the real service, its API and the real agent program, with a pretend Claude."""
import json
import sqlite3
import threading
import time
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from clients import owner, trader
from fake_claude import FakeClaude, page, problem, says, tool
from fake_sec import FakeSec
from fake_sharadar import NOW
from market import make_rule
from scanning import Inbox, evening, put_on, scan_days

from agents import AgentError, runner
from agents.service import Service
from agents.settings import Settings
from agents.sources.edgar import Edgar
from agents.trader import daily as daily_module
from agents.trader.daily import Daily
from agents.trader.record import Trader
from quant_service.advice.programs import SignOfLife, save_sign_of_life
from quant_service.advice.runs import NewRun, RunResult, start_run
from quant_service.config import AgentSettings, Effort
from quant_service.jobs.service import work
from quant_service.jobs.worker import Tools
from quant_service.monitor.checks import Name, run_checks
from quant_service.monitor.weekly import weekly_summary
from quant_service.notifier.deliver import ReviewWait, deliver
from quant_service.portfolio.trades import record_trade
from quant_service.roles import Role
from quant_service.scanner.signals import list_signals

RULE = make_rule(buy_when={"all": [{"factor": "price_vs_avg_200d", "op": ">", "value": -10}]}, max_positions=2,
                 sell_when={"any": [{"factor": "price_vs_avg_200d", "op": "<", "value": -10}]},
                 rank_by="price_vs_avg_200d")
NEWS = "https://news.example/a"
REVIEW = {"verdict": "buy", "skip_reason": None, "proof": None, "summary": "The trend goes on.", "reasons_for": [],
          "would_prove_it_wrong": "Orders fall.",
          "reasons_against": [{"text": "It rose fast.", "source": "briefing.stock.factors.return_12m"}]}
BUY = says(tool("submit_review", **REVIEW))
QUOTE = "Both boards signed the merger agreement."
SKIP = says(page(NEWS, text=f"Today. {QUOTE}"), tool("submit_review", **{
    **REVIEW, "verdict": "skip", "skip_reason": "being_acquired",
    "proof": {"text": "A takeover was signed.", "source": NEWS, "quote": QUOTE}}))
LIMITS = AgentSettings("claude-haiku-5-5", Effort.HIGH, 10, 0.5, 15, 2, 0.6)
DAY = "2024-06-14"
MADE = evening(DAY)  # When the signals were made.


@pytest.fixture
def used(market):
    return replace(market, agents=LIMITS)


@pytest.fixture
def signals(conn, market):
    """Two buy signals of a rule on trial."""
    put_on(conn, RULE)
    scan_days(conn, market, DAY, DAY)
    return list_signals(conn, "new")


@pytest.fixture
def inbox():
    return Inbox()


@pytest.fixture
def agents(used, signals, tmp_path):
    """Call with Claude's answers. `now` is the clock of the agent program."""
    def start(*script, limits=LIMITS):
        start.claude = FakeClaude(*script)
        settings = Settings(limits, tmp_path / "agent-runs", "", "", "")
        service = Service(trader(used), sleep=lambda _: None)
        return Daily(Trader(settings, service, start.claude.client, Edgar("me@example.com", FakeSec().transport),
                            lambda: start.now))
    start.now = MADE
    return start


def finish(program):
    """Let the reviews that were started come to their end, and hand them in."""
    wait_for(lambda: all(job.is_over for job in program._jobs.values()))
    program.turn()


def wait_for(condition):
    for _ in range(500):
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("Waited too long")


def after(**time):
    return MADE + timedelta(**time)


def rows(conn, query):
    return [tuple(row) for row in conn.execute(query)]


def check(conn, used, name, now):
    return next((c.status, c.detail) for c in run_checks(conn, used, now) if c.name == name)


# One email with the reviews

def test_the_email_waits_for_the_reviews_and_comes_once(conn, used, agents, inbox):
    program = agents(BUY)
    program.turn()
    assert deliver(conn, inbox, after(minutes=1), ReviewWait()) == 0
    finish(program)
    assert deliver(conn, inbox, after(minutes=2), ReviewWait()) == 2 and deliver(conn, inbox, after(hours=4),
                                                                                 ReviewWait()) == 0
    [(subject, text)] = inbox.emails
    assert subject.startswith("[Trial] 2 buy signals:") and text.count("The Trader's advice: BUY") == 2
    assert "Not reviewed" not in text
    assert rows(conn, "SELECT DISTINCT recipient, status, without_review FROM events") == [("owner", "confirmed", 0),
                                                                                           ("trader", "confirmed", 0)]
    assert rows(conn, "SELECT status, attempt FROM agent_runs") == [("done", 1)] * 2 and program._jobs == {}
    assert check(conn, used, Name.TRADER, after(hours=4))[0] == "ok"


def test_without_the_ai_every_signal_comes_after_three_hours(conn, used, agents, inbox):
    agents(BUY)._sign_of_life(started=True)  # It showed up once, and then nothing.
    assert deliver(conn, inbox, after(hours=2, minutes=59), ReviewWait()) == 0
    assert deliver(conn, inbox, after(hours=3), ReviewWait()) == 2
    assert inbox.emails[0][1].count("Not reviewed by the Trader") == 2
    status, detail = check(conn, used, Name.TRADER, after(hours=4))
    assert status == "warning" and "2 signals of 2024-06-14" in detail
    late = agents(BUY)
    late.turn()
    assert late._jobs == {}  # You already have the signals, so nothing is spent on them.


def test_a_day_with_only_skips_waits_for_the_weekly_summary(conn, agents, inbox):
    program = agents(SKIP)
    program.turn()
    finish(program)
    assert deliver(conn, inbox, after(hours=1), ReviewWait()) == 0 and inbox.emails == []
    assert deliver(conn, inbox, after(hours=5), ReviewWait()) == 0 and inbox.emails == []
    conn.execute("UPDATE trader_reviews SET created_at = ?", (MADE.isoformat(),))
    text = weekly_summary(conn, datetime(2024, 6, 16, 12, tzinfo=UTC))[1]
    assert "Skipped by the Trader this week" in text and text.count(f'the company is being acquired. A takeover was '
                                                                    f'signed. The page says: "{QUOTE}" [1]') == 2
    assert "Skipped" not in weekly_summary(conn, datetime(2024, 6, 23, 12, tzinfo=UTC))[1]


def test_a_sale_always_arrives_and_is_reviewed_first(conn, used, market, agents, inbox):
    day = "2024-06-17"
    # So its price is far below the loss limit.
    record_trade(conn, "S05", "buy", 10, 100_000, 1, MADE, date(2024, 6, 14))
    scan_days(conn, market, day, day)
    sale = next(s for s in list_signals(conn, "new") if s["action"] == "sell")
    assert agents(BUY)._trader.service.waiting()[0].signal_id == sale["id"]
    conn.execute("UPDATE events SET status = 'expired' WHERE recipient = 'trader' AND json_extract(payload, "
                 "'$.signal_id') = ?", (sale["id"],))
    conn.commit()
    deliver(conn, inbox, evening(day) + timedelta(hours=1), ReviewWait())
    assert any(subject.startswith("Sell signal: S05") for subject in inbox.subjects)


@pytest.mark.parametrize("asleep, awake, sent", [
    (None, 3, True), (5, 5.4, False), (5, 5.5, True),   # Half an hour for the Trader after a sleep.
    (5.8, 5.9, False), (5.8, 6, True), (1, 3, True)])   # Never more than 6 hours in all.
def test_a_sleeping_mac_gives_the_trader_a_little_longer(conn, signals, inbox, asleep, awake, sent):
    woke = after(hours=asleep) if asleep else None
    assert bool(deliver(conn, inbox, after(hours=awake), ReviewWait(woke))) is sent


@pytest.mark.parametrize("is_used, switch, waits", [(True, True, True), (False, True, False), (True, False, False)])
def test_signals_wait_only_if_you_use_the_trader(conn, used, signals, inbox, is_used, switch, waits):
    if is_used:
        save_sign_of_life(conn, Role.TRADER, SignOfLife(spent_usd=0), MADE)
    used = replace(used, agents=replace(used.agents, review_signals=switch))
    conn.execute("UPDATE jobs SET status = 'done'")
    conn.executemany("INSERT INTO jobs (key, kind, payload, status, next_try_at, created_at) VALUES (?, 'daily', "
                     "'{}', 'done', '', '')",
                     [("daily:US:2024-06-14",), ("backup:2024-06-14",)])
    conn.commit()
    work(conn, used, Tools(None, inbox), lambda: MADE, awake_since=MADE)
    assert bool(inbox.emails) is not waits
    assert waits or "Trader" not in inbox.emails[0][1]
    work(conn, used, Tools(None, inbox), lambda: MADE)  # `quant daily` never waits.
    assert len(inbox.emails) == 1


def test_signals_that_slept_through_the_weekend_still_come(conn, signals, inbox):
    """Closed on Saturday, opened on Monday: the Trader is too late, but the plain email comes at once."""
    assert deliver(conn, inbox, after(days=2), ReviewWait(after(days=2))) == 2
    assert inbox.emails[0][1].count("Not reviewed by the Trader") == 2
    assert rows(conn, "SELECT recipient, status, without_review FROM events GROUP BY 1, 2, 3") == [
        ("owner", "confirmed", 1), ("trader", "expired", 0)]


def test_the_wifi_that_is_not_back_yet_loses_nothing(conn, signals, inbox):
    inbox.broken = True
    assert deliver(conn, inbox, after(days=2)) == 0
    inbox.broken = False
    assert deliver(conn, inbox, after(days=2, minutes=5)) == 2


def test_only_sales_come_after_the_signals_are_closed(conn, signals, inbox):
    """Away for three weeks. A buy is of no use any more, but a sale still is."""
    conn.execute("UPDATE signals SET status = 'expired'")
    conn.execute("UPDATE signals SET action = 'sell', facts = json_set(facts, '$.bought_on', '2024-01-02', "
                 "'$.average_price', 5.0) WHERE id = ?", (signals[0]["id"],))
    conn.commit()
    assert deliver(conn, inbox, after(days=21)) == 1 and inbox.subjects == [f"[Trial] Sell signal: "
                                                                            f"{signals[0]['symbol']}"]


def test_what_belongs_to_one_email_is_saved_together(conn, signals, inbox):
    """The program is cut off while it saves. Then nothing of it is saved, not a part."""
    conn.execute("CREATE TRIGGER cut_off BEFORE UPDATE OF without_review ON events BEGIN SELECT RAISE(ABORT, 'cut "
                 "off'); END")
    with pytest.raises(sqlite3.IntegrityError, match="cut off"):
        deliver(conn, inbox, after(hours=3), ReviewWait())
    assert rows(conn, "SELECT DISTINCT status FROM events") == [("pending",)]


# When something goes wrong

def test_claude_is_down_and_comes_back(conn, agents, inbox, monkeypatch):
    monkeypatch.setattr(runner, "SECONDS_BEFORE_RETRY", 0)
    program = agents(problem(529, "overloaded_error"))
    for minutes in range(0, 40, 10):  # More often than a run that costs money may fail.
        agents.now = after(minutes=minutes)
        program.turn()
        finish(program)
    assert rows(conn, "SELECT status, cost_usd, COUNT(*) FROM agent_runs") == [("failed", 0, 8)]
    agents.now = after(minutes=39)
    program.turn()
    assert program._jobs == {}  # Not before 10 minutes have passed.
    agents.claude.script, agents.now = [BUY], after(minutes=45)
    program.turn()
    finish(program)
    assert deliver(conn, inbox, after(minutes=50), ReviewWait()) == 2 and "advice: BUY" in inbox.emails[0][1]


def test_a_review_that_keeps_failing_is_given_up_after_three_paid_tries(conn, agents, inbox):
    program = agents(says(stop="refusal"))
    for minutes in range(0, 50, 10):
        agents.now = after(minutes=minutes)
        program.turn()
        finish(program)
    assert rows(conn, "SELECT MAX(attempt), COUNT(*) FROM agent_runs") == [(3, 6)]
    assert deliver(conn, inbox, after(minutes=50), ReviewWait()) == 2  # Nothing to wait for any more.
    assert "Not reviewed by the Trader" in inbox.emails[0][1]


def test_a_refused_key_is_shown_on_the_status_page(conn, used, agents):
    program = agents(problem(401))
    program.turn()
    finish(program)
    program.turn()
    status, detail = check(conn, used, Name.AGENTS, datetime.now(UTC))
    assert status == "warning" and "does not accept the ANTHROPIC_API_KEY" in detail
    assert "does not accept" in owner(used).get("/status").text


@pytest.mark.parametrize("limits", [LIMITS, replace(LIMITS, monthly_budget_usd=0.4)])
def test_at_the_months_limit_the_plain_email_comes_at_once(conn, used, agents, inbox, limits):
    """Whether the service's count or the agents' own count reaches it."""
    program = agents(BUY, limits=limits)
    if limits is LIMITS:
        conn.execute("INSERT INTO agent_runs (key, agent, status, attempt, model, prompt_version, cost_usd, "
                     "started_at) "
                     "VALUES ('practice:1', 'trader', 'done', 1, 'x', 'x', 9.8, ?)", (datetime.now(UTC).isoformat(),))
        conn.commit()
    program.turn()
    finish(program)
    assert agents.claude.requests == [] and deliver(conn, inbox, after(minutes=5), ReviewWait()) == 2
    assert inbox.emails[0][1].count("Not reviewed") == 2


def test_at_most_three_reviews_at_the_same_time(conn, agents, monkeypatch):
    # 4 waiting signals.
    conn.execute("UPDATE events SET recipient = 'trader', payload = json_set(payload, '$.signal_id', id)")
    conn.commit()
    gate = threading.Event()

    def slow(trader, number, *args, **kwargs):
        gate.wait(5)
        raise httpx.ReadError("private")
    monkeypatch.setattr(daily_module, "review_run", slow)
    program = agents(BUY)
    program.turn()
    program.turn()
    assert len(program._jobs) == 3
    gate.set()


def test_an_unexpected_error_does_not_stop_the_others(conn, agents, monkeypatch, caplog):
    program, real, detail = agents(BUY), daily_module.review_run, "a private detail"

    def broken(trader, number, *args, **kwargs):
        if number == 1:
            raise ZeroDivisionError(detail)
        return real(trader, number, *args, **kwargs)
    monkeypatch.setattr(daily_module, "review_run", broken)
    program.turn()
    finish(program)
    assert rows(conn, "SELECT signal_id FROM trader_reviews") == [(2,)]
    assert "ZeroDivisionError" in caplog.text and detail not in caplog.text


# No double work

def test_a_restart_in_the_middle_starts_the_review_again_at_once(conn, agents, monkeypatch):
    gate = threading.Event()
    program, real = agents(BUY), daily_module.review_run

    def cut_off(trader, number, *args, started, **kwargs):
        started(trader.service.start_run(f"review:{number}", "x", "x"))
        gate.wait(5)
        return None, None
    monkeypatch.setattr(daily_module, "review_run", cut_off)
    program.turn()
    wait_for(lambda: len([job for job in program._jobs.values() if job.run_id]) == 2)
    program._sign_of_life()  # The last one before the power failed.
    monkeypatch.setattr(daily_module, "review_run", real)
    second = agents(BUY)
    second.turn()
    finish(second)
    gate.set()
    assert rows(conn, "SELECT attempt, status, COUNT(*) FROM agent_runs GROUP BY 1, 2") == [(1, "failed", 2),
                                                                                            (2, "done", 2)]
    assert rows(conn, "SELECT COUNT(*) FROM trader_reviews") == [(2,)]


def test_stopped_after_saving_and_before_confirming(conn, agents, inbox):
    """The review is there, so it is neither paid for twice nor waited for."""
    program = agents(BUY)
    program.turn()
    wait_for(lambda: all(job.is_over for job in program._jobs.values()))
    asked = len(agents.claude.requests)
    assert rows(conn, "SELECT DISTINCT status FROM events WHERE recipient = 'trader'") == [("pending",)]
    assert deliver(conn, inbox, after(minutes=1), ReviewWait()) == 2
    conn.execute("UPDATE events SET status = 'pending' WHERE recipient = 'trader'")
    conn.commit()
    second = agents(BUY)
    second.turn()
    finish(second)
    assert agents.claude.requests == [] and asked == 2
    assert rows(conn, "SELECT DISTINCT status FROM events WHERE recipient = 'trader'") == [("confirmed",)]


def test_stopping_by_hand_tells_the_service(conn, used, agents, monkeypatch):
    gate, stop, program = threading.Event(), threading.Event(), agents(BUY)

    def slow(trader, number, *args, started, **kwargs):
        started(trader.service.start_run(f"review:{number}", "x", "x"))
        gate.wait(5)
    monkeypatch.setattr(daily_module, "review_run", slow)
    threading.Thread(target=program.run, args=(stop,)).start()
    wait_for(lambda: len([job for job in program._jobs.values() if job.run_id]) == 2)
    stop.set()
    wait_for(lambda: rows(conn, "SELECT stopped_at IS NOT NULL FROM agent_programs") == [(1,)])
    gate.set()
    status, detail = check(conn, used, Name.AGENTS, datetime.now(UTC))
    assert status == "warning" and "Stopped by hand" in detail
    assert rows(conn, "SELECT DISTINCT status, error, input_tokens, searches, cost_usd FROM agent_runs") == [
        ("failed", "The program was stopped", None, None, 0.5)]  # What it used is not known, so it is not 0.


@pytest.mark.parametrize("stop, is_stopped", [(KeyboardInterrupt, 1), (SystemExit, 1), (ZeroDivisionError, 0),
                                              (AgentError, 0)])
def test_only_a_stop_on_purpose_is_shown_as_one(conn, used, agents, monkeypatch, stop, is_stopped):
    program = agents(BUY)
    program.turn()
    finish(program)

    def end(self):
        raise stop("private")
    monkeypatch.setattr(Daily, "_look", end)
    with pytest.raises(stop):
        program.run(threading.Event())
    assert rows(conn, "SELECT stopped_at IS NOT NULL FROM agent_programs") == [(is_stopped,)]
    if not is_stopped:
        now = datetime.now(UTC)
        assert "The program ended because of an error" in check(conn, used, Name.AGENTS, now)[1]
        # Not "stopped by hand" for ever.
        assert check(conn, used, Name.AGENTS, now + timedelta(hours=2))[0] == "problem"


def test_a_run_that_slept_is_not_lost(conn, used):
    """The clock went on for hours, but the program says that it is still working on it."""
    first = start_run(conn, Role.TRADER, NewRun(key="review:1", model="x", prompt_version="x"), MADE, LIMITS)
    save_sign_of_life(conn, Role.TRADER, SignOfLife(spent_usd=0, running=[first["id"]]), after(hours=5))
    start_run(conn, Role.TRADER, NewRun(key="review:2", model="x", prompt_version="x"), after(hours=5, minutes=1),
              LIMITS)
    assert rows(conn, "SELECT status FROM agent_runs") == [("running",)] * 2


def test_the_service_restarts_while_a_review_is_handed_in():
    answers = [httpx.ConnectError("x"), httpx.Response(500), httpx.Response(201, json={})]

    def answer(request):
        given = answers.pop(0)
        if isinstance(given, Exception):
            raise given
        return given
    waits = []
    service = Service(httpx.Client(base_url="http://localhost", transport=httpx.MockTransport(answer)), waits.append)
    service.finish_run(1, RunResult(status="done", cost_usd=0))
    assert answers == [] and waits == [20, 20]


def test_a_service_that_is_away_is_logged_once(agents, used, caplog):
    program = agents(BUY)
    program._trader.service._client = httpx.Client(base_url="http://localhost",
                                                   transport=httpx.MockTransport(lambda _: httpx.Response(502)))
    for _ in range(3):
        program._look()
    assert caplog.text.count("Trying again every minute") == 1


# Status checks

def test_the_checks_of_the_agent_program(conn, used, signals):
    def at(minutes):
        return check(conn, used, Name.AGENTS, after(minutes=minutes))[0]
    assert "Never started" in check(conn, used, Name.AGENTS, MADE)[1] and at(0) == "ok"
    save_sign_of_life(conn, Role.TRADER, SignOfLife(spent_usd=0, started=True), MADE)
    assert [at(m) for m in (10, 11, 60, 61)] == ["ok", "warning", "warning", "problem"]
    off = replace(used, agents=replace(used.agents, review_signals=False))
    assert check(conn, off, Name.AGENTS, after(days=2)) == ("ok", "Switched off in config.yaml. Signals come without "
                                                                  "a review")


def test_the_agents_silence_counts_from_the_start_of_the_service(conn, used, signals):
    """The Mac was off all night. The agents cannot report before the service answers."""
    from quant_service.monitor.service_runs import service_started
    save_sign_of_life(conn, Role.TRADER, SignOfLife(spent_usd=0, started=True), MADE)
    service_started(conn, after(hours=9))
    assert check(conn, used, Name.AGENTS, after(hours=9, minutes=5))[0] == "ok"


@pytest.mark.parametrize("spent, expected", [(7.9, "ok"), (8.1, "warning"), (9.6, "problem")])
def test_the_check_of_the_spending(conn, used, spent, expected):
    save_sign_of_life(conn, Role.TRADER, SignOfLife(spent_usd=spent), NOW)
    assert check(conn, used, Name.SPENDING, NOW)[0] == expected
    assert check(conn, used, Name.SPENDING, NOW + timedelta(days=31))[0] == "ok"  # A new month.


@pytest.mark.parametrize("days", [("2024-06-12", "2024-06-13", "2024-06-14"),
                                  ("2024-05-30", "2024-06-07", "2024-06-14")])
def test_three_days_without_reviews_are_a_problem(conn, used, days):
    """Also when there are weeks between them: signals are rare."""
    put_on(conn, RULE)
    save_sign_of_life(conn, Role.TRADER, SignOfLife(spent_usd=0), MADE)
    seen = []
    for number, day in enumerate(days):
        conn.execute("INSERT INTO signals (version_id, instrument_id, date, action, reason, is_trial, facts, "
                     "expires_on, created_at) VALUES (1, ?, ?, 'buy', 'rule', 0, '{}', '2024-06-28', ?)",
                     (number + 1, day, evening(day).isoformat()))
        conn.execute("INSERT INTO events (type, recipient, payload, status, next_try_at, created_at, without_review) "
                     "VALUES ('signal.created', 'owner', ?, 'confirmed', '', ?, 1)",
                     (json.dumps({"signal_id": number + 1}), evening(day).isoformat()))
        seen.append(check(conn, used, Name.TRADER, evening(day))[0])
    assert seen == ["warning", "warning", "problem"]
    assert check(conn, used, Name.TRADER, after(days=9))[0] == "ok"


# By hand, and practice

def test_one_more_try_by_hand(conn, used, agents):
    from agents.run_log import new_folder
    from agents.service import ServiceRefused
    from agents.trader.record import review_run
    program = agents(says(stop="refusal"))
    trader_, folder = program._trader, new_folder(program._trader.settings.logs, "review", MADE)
    for _ in range(3):
        review_run(trader_, 1, "review:1", folder, save=True)
    with pytest.raises(ServiceRefused, match="failed 3 times"):
        review_run(trader_, 1, "review:1", folder, save=True)
    agents.claude.script = [BUY]
    path, result = review_run(trader_, 1, "review:1", folder, save=True, by_hand=True)
    assert result.review and "advice: BUY" in path.read_text() and "advice: buy" in owner(used).get("/signals").text


def test_the_practice_email_exists_only_in_practice(used, signals):
    assert trader(used).post("/v1/practice/email", json={}).status_code == 404
