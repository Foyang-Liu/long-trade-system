import re
from datetime import date

import pytest
from conftest import TREND_RULE
from fake_sharadar import NOW
from fastapi.testclient import TestClient
from market import make_rule
from scanning import evening, put_on, scan_days

from quant_service.api.app import create_app
from quant_service.db import connect
from quant_service.jobs.practice import practice_config, practise
from quant_service.portfolio.trades import record_trade
from quant_service.scanner.signals import list_signals

RULE = make_rule(idea="Always <b>buy</b>", buy_when={"all": [{"factor": "price_vs_avg_200d", "op": ">", "value": -10}]}, max_positions=2,
                 sell_when={"any": [{"factor": "price_vs_avg_200d", "op": "<", "value": -10}]}, rank_by="price_vs_avg_200d")


def test_practice_leaves_everything_real_alone(conn, market):
    record_trade(conn, "S02", "buy", 1, 50, 1, NOW, date(2024, 6, 3))
    before = list(conn.iterdump())
    first = practise(market, TREND_RULE, 30)
    result = practise(market, TREND_RULE, 30)  # Again gives the same, from a fresh copy.
    assert list(conn.iterdump()) == before
    assert (result.signals, len(result.days), result.days[-1]) == (first.signals, 30, date(2024, 7, 1)) and result.signals > 0
    assert all("[Trial]" in path.read_text() for path in result.emails)
    copy = connect(practice_config(market).database)
    assert copy.execute("SELECT status FROM strategy_versions").fetchone()[0] == "paper"
    assert copy.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 0
    for config, marked in ((market, False), (practice_config(market), True)):
        page = TestClient(create_app(config), base_url="http://localhost").get("/signals").text
        assert ("Practice copy" in page) is marked


@pytest.fixture
def client(conn, market):
    """Two weeks of a trial, one of its signals followed."""
    put_on(conn, RULE)
    scan_days(conn, market, "2024-06-14", "2024-06-28")
    signal = list_signals(conn)[-1]
    record_trade(conn, signal["symbol"], "buy", 3, 50, 1, evening("2024-06-18"), date(2024, 6, 18), signal["id"])
    conn.execute("UPDATE instruments SET name = 'Fish & <i>Chips</i>'")
    conn.commit()
    return TestClient(create_app(market), base_url="http://localhost")


def test_pages_show_signals_portfolio_and_model(client):
    signals = client.get("/signals").text
    assert "(trial)" in signals and "Your decision: buy" in signals and "Fish &amp; &lt;i&gt;Chips" in signals and "<i>Chips" not in signals
    portfolio = client.get("/portfolio").text
    assert "test-rule version 1" in portfolio and "2024-09-18" in portfolio
    strategy = client.get("/strategies/test-rule").text
    assert "Model portfolio" in strategy and "Months on paper" in strategy and "Not yet" in strategy and "<b>buy" not in strategy
    status = client.get("/status").text
    assert "Latest daily scans" in status and re.search(r"Daily scan</td><td><b", status)


def test_empty_pages_say_what_to_do(config):
    empty = TestClient(create_app(config), base_url="http://localhost")
    assert "No signals yet" in empty.get("/signals").text and "Record one with" in empty.get("/portfolio").text


def test_the_api_has_the_same(client):
    signals = client.get("/v1/signals").json()
    assert {s["is_trial"] for s in signals} == {True} and len(client.get("/v1/signals", params={"status": "decided"}).json()) == 1
    assert client.get(f"/v1/signals/{signals[0]['id']}").json() == signals[0]
    assert client.get("/v1/portfolio").json()["stocks"][0]["cost"] == 151
    assert client.get("/v1/trades").json()[0]["shares"] == 3
    assert [j["decision"] for j in client.get("/v1/journal").json()].count("buy") == 1
    performance = client.get("/v1/versions/1/performance").json()
    assert len(performance["values"]) == 10 and len(performance["positions"]) == 2 and performance["checks"][0]["passed"] is False
    assert {e["type"] for e in client.get("/v1/events", params={"status": "pending"}).json()} == {"signal.created"}
    assert len(client.get("/v1/monitor/history", params={"days": 100000}).json()["scans"]) == 10
    assert client.get("/v1/monitor/alerts").json() == client.get("/v1/monitor/checks").json() == []
    for path in ("signals/99", "jobs/99", "versions/99/performance"):
        assert client.get(f"/v1/{path}").json()["error"]["code"] == "NOT_FOUND"
