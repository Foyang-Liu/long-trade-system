"""What the Trader does through the API, from the event to the saved review."""
import json
from dataclasses import replace
from datetime import date, timedelta

import pytest
from clients import owner, trader
from fake_sharadar import NOW, report
from market import make_rule
from scanning import evening, put_on, scan_days

from quant_service.advice import BudgetUsedUp, Refused
from quant_service.advice.briefing import concentration, holdings, signal_briefing, stock_summary
from quant_service.advice.runs import NewRun, RunResult, finish_run, list_runs, spent_this_month, start_run
from quant_service.db.queries import find_instrument
from quant_service.ingestion.load import update
from quant_service.jobs.practice import EMPTIED
from quant_service.portfolio.trades import record_trade
from quant_service.scanner.signals import get_signal, list_signals

RULE = make_rule(buy_when={"all": [{"factor": "price_vs_avg_200d", "op": ">", "value": -10}]}, max_positions=2,
                 sell_when={"any": [{"factor": "price_vs_avg_200d", "op": "<", "value": -10}]},
                 rank_by="price_vs_avg_200d")
RESULT = {"status": "done", "input_tokens": 70000, "cached_tokens": 480000, "output_tokens": 10000, "searches": 4,
          "cost_usd": 0.7}
RUN = {"key": "review:1", "model": "claude-opus-5-6", "prompt_version": "1"}
REVIEW = {"verdict": "buy", "summary": "The <b>trend</b> goes on.",
          "reasons_for": [{"text": "Orders grew.", "source": "https://www.sec.gov/a"}],
          "reasons_against": [{"text": "One large customer."}], "would_prove_it_wrong": "Orders fall."}


@pytest.fixture
def signals(conn, market):
    """Two buy signals of a rule on trial."""
    put_on(conn, RULE)
    scan_days(conn, market, "2024-06-14", "2024-06-14")
    return list_signals(conn, "new")


@pytest.fixture
def agent(signals, market):
    return trader(market)


# Events and reviews

def test_from_event_to_review(conn, agent, market):
    event = agent.get("/v1/events", params={"status": "pending"}).json()[-1]
    signal_id = event["payload"]["signal_id"]
    briefing = agent.get(f"/v1/signals/{signal_id}/briefing").json()
    assert briefing["signal"]["action"] == "buy" and briefing["strategy"]["status"] == "paper"
    run = agent.post("/v1/agent-runs", json={**RUN, "key": f"review:{signal_id}"})
    assert run.status_code == 201 and run.json()["attempt"] == 1
    review = {**REVIEW, "run_id": run.json()["id"]}
    saved = agent.post(f"/v1/signals/{signal_id}/review", json=review)
    assert saved.status_code == 201 and saved.json()["verdict"] == "buy"
    # The answer was lost: asking again is safe.
    assert agent.post(f"/v1/signals/{signal_id}/review", json=review).json() == saved.json()
    assert agent.post(f"/v1/agent-runs/{run.json()['id']}/finish", json=RESULT).json()["cost_usd"] == 0.7
    assert agent.post(f"/v1/events/{event['id']}/confirm").json()["status"] == "confirmed"
    assert event["id"] not in [e["id"] for e in agent.get("/v1/events", params={"status": "pending"}).json()]
    assert get_signal(conn, signal_id)["status"] == "new"  # Only you decide.
    page = owner(market).get("/signals").text
    assert "The Trader's advice: buy" in page
    assert "The &lt;b&gt;trend" in page and "<b>trend" not in page and 'href="https://www.sec.gov/a"' in page
    assert owner(market).get("/v1/agent-runs").json()[0]["status"] == "done"


def test_each_side_sees_and_confirms_only_its_own_events(conn, agent, market):
    yours = owner(market).get("/v1/events").json()
    assert {e["recipient"] for e in yours} == {"owner"} and {e["recipient"]
                                                             for e in agent.get("/v1/events").json()} == {"trader"}
    assert agent.post(f"/v1/events/{yours[0]['id']}/confirm").status_code == 404
    assert owner(market).get("/v1/events").json() == yours


def test_a_review_needs_its_own_running_run(conn, agent, signals):
    first, second = signals[1]["id"], signals[0]["id"]
    run = agent.post("/v1/agent-runs", json={**RUN, "key": f"review:{first}"}).json()["id"]
    wrong = agent.post(f"/v1/signals/{second}/review", json={**REVIEW, "run_id": run})
    assert wrong.status_code == 409 and "not a running review" in wrong.json()["error"]["message"]
    agent.post(f"/v1/agent-runs/{run}/finish", json={**RESULT, "status": "failed", "error": "Test"})
    assert agent.post(f"/v1/signals/{first}/review", json={**REVIEW, "run_id": run}).status_code == 409
    again = agent.post("/v1/agent-runs", json={**RUN, "key": f"review:{first}"}).json()
    assert again["attempt"] == 2
    assert agent.post(f"/v1/signals/{first}/review", json={**REVIEW, "run_id": again["id"]}).status_code == 201
    assert conn.execute("SELECT COUNT(*) FROM trader_reviews").fetchone()[0] == 1


def test_bad_answers_are_refused_and_not_saved(conn, agent, signals):
    number = signals[0]["id"]
    run = agent.post("/v1/agent-runs", json={**RUN, "key": f"review:{number}"}).json()["id"]
    for changes in ({"verdict": "sell"}, {"verdict": "skip"}, {"reasons_against": []},
                    {"verdict": "skip", "skip_reason": "too_concentrated"}):
        answer = agent.post(f"/v1/signals/{number}/review", json={**REVIEW, "run_id": run, **changes})
        assert answer.status_code == 422 and answer.json()["error"]["code"] == "REQUEST_INVALID"
    conn.execute("UPDATE signals SET status = 'expired'")
    conn.commit()
    assert "expired" in agent.post(f"/v1/signals/{number}/review",
                                   json={**REVIEW, "run_id": run}).json()["error"]["message"]
    assert conn.execute("SELECT COUNT(*) FROM trader_reviews").fetchone()[0] == 0


# Runs and budget

def run(conn, config, key="review:1", now=NOW):
    return start_run(conn, "trader", NewRun(**{**RUN, "key": key}), now, config.agents)


def finish(conn, started, now=NOW, **changes):
    return finish_run(conn, "trader", started["id"], RunResult(**{**RESULT, **changes}), now)


def test_the_same_work_is_not_done_twice(conn, config):
    started = run(conn, config)
    with pytest.raises(Refused, match="already running"):
        run(conn, config)
    finish(conn, started)
    with pytest.raises(Refused, match="already done"):
        run(conn, config)
    with pytest.raises(Refused, match="no running run"):
        finish(conn, started, cost_usd=0)
    assert list_runs(conn)[0]["cost_usd"] == 0.7


def test_a_run_that_was_cut_off_can_be_tried_again_and_stays_paid_for(conn, config):
    run(conn, config)
    with pytest.raises(Refused, match="already running"):
        run(conn, config, now=NOW + timedelta(minutes=15))
    second = run(conn, config, now=NOW + timedelta(minutes=16))
    assert second["attempt"] == 2 and list_runs(conn)[1]["status"] == "failed"
    finish(conn, second)
    assert spent_this_month(conn, NOW) == pytest.approx(3.7)


def test_a_run_that_was_cut_off_after_its_review_is_done(conn, market, agent, signals):
    number = signals[0]["id"]
    started = run(conn, market, f"review:{number}")
    assert agent.post(f"/v1/signals/{number}/review", json={**REVIEW, "run_id": started["id"]}).status_code == 201
    with pytest.raises(Refused, match="already done"):
        run(conn, market, f"review:{number}", NOW + timedelta(hours=1))


def test_the_months_budget_cannot_be_exceeded(conn, config):
    """10 USD: after 3 runs that may cost 3 each, 1 is left."""
    small = replace(config, agents=replace(config.agents, monthly_budget_usd=10))
    first, *_ = [run(conn, small, f"review:{n}") for n in (1, 2, 3)]
    with pytest.raises(BudgetUsedUp, match=r"9\.00 of 10\.00"):
        run(conn, small, "review:4")
    finish(conn, first, cost_usd=0.5)  # 6.50 are used or set aside.
    run(conn, small, "review:4")
    with pytest.raises(BudgetUsedUp):
        run(conn, small, "review:5")
    assert run(conn, small, "review:5", NOW.replace(month=8, day=1, hour=0))["status"] == "running"


def test_a_used_up_budget_has_its_own_code(conn, market):
    client = trader(replace(market, agents=replace(market.agents, monthly_budget_usd=1)))
    answer = client.post("/v1/agent-runs", json=RUN)
    assert answer.status_code == 409 and answer.json()["error"]["code"] == "BUDGET_USED_UP"
    assert client.post("/v1/agent-runs", json={**RUN, "key": "anything else"}).status_code == 422


# Briefing

def test_the_briefing_holds_no_dollar_amounts_of_yours(conn, market, signals):
    for symbol, shares in (("S02", 1234.5), ("S03", 777.25)):
        record_trade(conn, symbol, "buy", shares, 61.73, 1, evening("2024-06-18"), date(2024, 6, 18))
    text = json.dumps(signal_briefing(conn, get_signal(conn, signals[0]["id"]), NOW))
    held = json.loads(text)["holdings"]
    assert [set(h) for h in held] == [{"symbol", "sector", "share", "held_days"}] * 2
    assert sum(h["share"] for h in held) == pytest.approx(1) and held[0]["held_days"] == 14
    for secret in ("1234.5", "777.25", "61.73", "cost", "gain"):
        assert secret not in text


def test_a_sell_briefing_leaves_out_your_purchase_price(conn, market, signals):
    signal = {**get_signal(conn, signals[0]["id"]), "action": "sell",
              "facts": {"close": 50.0, "average_price": 98.7654, "gain": -0.49, "bought_on": "2024-01-02"}}
    briefing = signal_briefing(conn, signal, NOW)
    assert briefing["signal"]["facts"] == {"close": 50.0, "gain": -0.49,
                                           "bought_on": "2024-01-02"} and briefing["concentration"] is None


def test_only_training_results_are_shown_not_the_final_test(conn, market, signals):
    conn.execute("INSERT INTO experiments (version_id, kind, is_practice, status, code_version, config, summary, "
                 "started_at) VALUES (1, 'final', 0, 'done', 'x', '{}', "
                 "'{\"start\": \"FINAL\", \"worst_fall\": -0.99}', "
                 "'2024-01-01')")
    strategy = signal_briefing(conn, get_signal(conn, signals[0]["id"]), NOW)["strategy"]
    assert strategy["backtest"]["start"] == "2020-01-01" and strategy["backtest"]["worst_fall"] == -0.2
    assert "FINAL" not in json.dumps(strategy)
    assert strategy["model_portfolio"]["change"] == 0  # It opened that day.


@pytest.fixture
def stocks(conn, config, provider, fake):
    """BBB costs 3 until the end of April 2024 and 6 from then on. It reports 1000 of revenue, and 1500 a year later."""
    for row in fake.tables["stocks"]:
        if row["ticker"] == "BBB" and row["date"] >= "2024-05-01":
            for name in ("open", "high", "low", "close", "closeunadj", "closeadj"):
                row[name] *= 2
    fake.tables["fundamentals"] += [
        report("BBB", "2023-05-10", "2023-03-31"), report("BBB", "2024-05-10", "2024-03-31", revenue=1500, gp=600,
                                                          netinc=-150, equity=-1),
        report("BBB", "2024-06-20", "2024-03-31", revenue=2000, gp=500, netinc=-100, equity=1400)]
    update(conn, config, provider, NOW)
    return conn


def instrument(conn, symbol):
    return find_instrument(conn, symbol)["id"]


def test_month_end_changes_and_quarterly_ratios(stocks):
    summary = stock_summary(stocks, instrument(stocks, "BBB"), date(2024, 6, 28))
    changes = {m["month"]: m["change"] for m in summary["monthly_changes"]}
    assert len(changes) == 12 and changes["2024-05"] == pytest.approx(1)
    assert changes["2024-04"] == changes["2024-06"] == pytest.approx(0)
    newest, year_ago = summary["quarters"]
    assert newest == {"period_end": "2024-03-31", "published": "2024-06-20", "revenue_growth_1y": pytest.approx(1),
                      "gross_margin": 0.25,
                      "net_margin": -0.05, "debt_to_equity": 0.5}  # The corrected report counts.
    assert year_ago["revenue_growth_1y"] is None and year_ago["gross_margin"] == 0.6


def test_a_summary_does_not_see_the_future(stocks):
    summary = stock_summary(stocks, instrument(stocks, "BBB"), date(2024, 5, 15))
    assert summary["quarters"][0]["published"] == "2024-05-10"
    assert summary["quarters"][0]["revenue_growth_1y"] == pytest.approx(0.5)
    assert summary["quarters"][0]["debt_to_equity"] is None  # Equity below zero.
    old = instrument(stocks, "OLD")
    assert stock_summary(stocks, old, date(2024, 3, 1))["delisted_on"] is None
    assert stock_summary(stocks, old, date(2024, 6, 28))["delisted_on"] == "2024-03-28"


def test_a_stock_without_prices_has_an_empty_summary(stocks):
    summary = stock_summary(stocks, instrument(stocks, "BBB"), date(2020, 1, 2))
    assert summary["monthly_changes"] == summary["quarters"] == [] and set(summary["factors"].values()) == {None}


# Concentration: every stock in the made-up market is worth what the test says, 100 USD per holding.

@pytest.mark.parametrize("sectors, new, share, too_much", [
    ("", "A", 1, False),               # The first stock.
    ("AAA", "A", 1, False),            # Only 4 stocks: too few to say anything.
    ("ABCD", "A", 2 / 5, True), ("ABCD", "E", 1 / 5, False),
    ("ABCDEFGHI", "A", 2 / 10, False), ("AABCDEFGH", "A", 3 / 10, False),  # Exactly 30% is still allowed.
    ("ABCD", None, None, None)])
def test_too_much_in_one_sector(conn, config, monkeypatch, sectors, new, share, too_much):
    from types import SimpleNamespace as Fake

    from quant_service.advice import briefing
    for number, sector in enumerate([*sectors, new], 1):
        conn.execute("INSERT INTO instruments (id, market, provider_code, symbol, name, sector, kind, currency) "
                     "VALUES (?, 'US', ?, ?, 'x', ?, 'stock', 'USD')",
                     (number, str(number), f"T{number}", sector))
    held = Fake(stocks=[Fake(instrument_id=n, value=100.0) for n in range(1, len(sectors) + 1)],
                value=100.0 * len(sectors))
    monkeypatch.setattr(briefing, "portfolio", lambda conn, today: held)
    result = concentration(conn, len(sectors) + 1, date(2024, 7, 1))
    assert result["share_after_buying"] == (None if share is None
                                            else pytest.approx(share)) and result["too_concentrated"] is too_much
    # So that an agent sees why it is false.
    assert (result["stocks_after_buying"], result["applies_from_stocks"]) == (len(sectors) + 1, 5)


def test_an_unknown_value_makes_concentration_unknown(stocks):
    record_trade(stocks, "OLD", "buy", 10, 50, 1, NOW, date(2024, 3, 1))  # Delisted since, so it has no price.
    record_trade(stocks, "BBB", "buy", 10, 6, 1, NOW, date(2024, 6, 3))
    assert concentration(stocks, instrument(stocks, "AAA"), date(2024, 7, 1))["too_concentrated"] is None
    assert {h["share"] for h in holdings(stocks, date(2024, 7, 1))} == {None}


def test_a_practice_copy_starts_without_reviews_and_runs():
    assert {"trader_reviews", "agent_runs"} <= set(EMPTIED)
    assert EMPTIED.index("trader_reviews") < min(EMPTIED.index("agent_runs"), EMPTIED.index("signals"))
