"""The Trader on practice signals: the real service and the real agent program, with a pretend Claude and a pretend
SEC."""
import json
from datetime import UTC, date, datetime

import pytest
from clients import owner, trader
from conftest import TREND_RULE
from fake_claude import FakeClaude, fetch, page, says, tool
from fake_sec import FakeSec

from agents import AgentError
from agents.service import Service, ServiceRefused
from agents.settings import Settings
from agents.sources import edgar
from agents.sources.edgar import Edgar
from agents.trader.practice import practise as review_practice
from agents.trader.record import Trader
from quant_service.advice.briefing import similar_stocks
from quant_service.config import AgentSettings, Effort
from quant_service.db import connect
from quant_service.jobs.practice import practice_config, practise

NEWS = "https://news.example/a"
REVIEW = {"verdict": "buy", "skip_reason": None, "proof": None, "summary": "The trend goes on.",
          "reasons_for": [{"text": "Orders grew.", "source": NEWS}],
          "reasons_against": [{"text": "It rose fast.", "source": "briefing.stock.factors.return_12m"}],
          "would_prove_it_wrong": "Orders fall."}


@pytest.fixture
def copy(market):
    practise(market, TREND_RULE, 30)
    return practice_config(market)


@pytest.fixture
def go(copy, tmp_path, monkeypatch):
    monkeypatch.setattr(edgar, "SECONDS_BETWEEN", 0)

    def go(*script, count=1, config=copy, limits=None, now=datetime(2026, 7, 2, tzinfo=UTC)):
        go.claude, go.sec = FakeClaude(*script), FakeSec()
        settings = Settings(limits or AgentSettings("claude-haiku-5-5", Effort.HIGH, 10, 0.5, 15, 2, 0.6),
                            tmp_path / "agent-runs", "", "", "")
        files = list(review_practice(Trader(settings, Service(trader(config)), go.claude.client,
                                            Edgar("me@example.com", go.sec.transport), lambda: now), count))
        go.emails = [file for file in files if file.parent.name == "emails"]
        return files[:-len(go.emails)]
    return go


def test_from_a_practice_signal_to_a_review_in_a_file(go, copy):
    [path] = go(says(tool("list_filings"), fetch(NEWS)), says(page(NEWS), tool("submit_review", **REVIEW), searches=2))
    newest = owner(copy).get("/v1/signals").json()[0]
    text = path.read_text()
    assert path.name == f"{newest['id']}-{newest['symbol']}.txt"
    assert text.startswith(f"BUY {newest['symbol']}") or text.startswith(f"SELL {newest['symbol']}")
    assert "The Trader's advice: BUY" in text and "Orders grew. [1]" in text and f"[1] {NEWS}" in text
    assert "2 searches" in text
    [run] = owner(copy).get("/v1/agent-runs").json()
    assert (run["status"], run["model"], run["searches"], run["error"]) == ("done", "claude-haiku-5-5", 2,
                                                                            None) and run["cost_usd"] > 0.02
    assert connect(copy.database).execute("SELECT COUNT(*) FROM trader_reviews").fetchone()[0] == 0  # Practice only.
    assert path.with_suffix(".jsonl").exists()


def test_practising_again_reviews_the_same_signals(go, copy):
    answer = says(tool("submit_review", **{**REVIEW, "reasons_for": []}))
    first = go(answer, count=2)
    second = go(answer, count=2, now=datetime(2030, 1, 1, tzinfo=UTC))
    assert [path.name for path in first] == [path.name
                                             for path in second] and len(owner(copy).get("/v1/agent-runs").json()) == 4


def test_claude_sees_no_dollar_amounts_keys_or_addresses(go, copy, conn):
    from quant_service.portfolio.trades import record_trade
    record_trade(connect(copy.database), "S03", "buy", 1234.5, 61.73, 1, datetime(2024, 6, 30, tzinfo=UTC),
                 date(2024, 6, 3))
    go(says(tool("list_filings")), says(tool("submit_review", **{**REVIEW, "reasons_for": []})))
    sent = json.dumps(go.claude.requests)
    assert '\\"holdings\\": [{\\"symbol\\": \\"S03\\"' in sent
    for secret in ("1234.5", "61.73", copy.keys.owner, copy.keys.trader, "me@example.com", "sk-ant"):
        assert secret not in sent
    assert "Today is 20" in sent and "submit_review" in sent


def test_a_failed_review_is_recorded_and_the_next_one_goes_on(go, copy):
    texts = [path.read_text() for path in go(says(stop="refusal"),
                                             says(tool("submit_review", **{**REVIEW, "reasons_for": []})), count=2)]
    assert "Not reviewed: Claude declined to answer" in texts[0] and "advice: BUY" in texts[1]
    runs = owner(copy).get("/v1/agent-runs").json()
    assert [(run["status"], run["error"]) for run in runs] == [("done", None), ("failed", "Claude declined to answer")]


def test_a_stopped_program_still_records_the_cost(go, copy):
    with pytest.raises(AgentError):
        go(says(tool("list_filings")), __import__("fake_claude").problem(401))
    [run] = owner(copy).get("/v1/agent-runs").json()
    assert run["status"] == "failed" and 0 < run["cost_usd"] < 0.01


def test_the_months_budget_stops_it(go, copy):
    from dataclasses import replace
    poor = replace(copy, agents=replace(copy.agents, monthly_budget_usd=1))  # One run may cost 3 in the tests.
    with pytest.raises(ServiceRefused, match=r"agents used 0\.00 of 1\.00") as error:
        go(says(tool("submit_review", **REVIEW)), config=poor)
    assert error.value.code == "BUDGET_USED_UP" and go.claude.requests == []


def test_practice_counts_in_the_agents_own_month(go, copy):
    answer = says(tool("submit_review", **{**REVIEW, "reasons_for": []}), read=80_000, written=1_000)
    limits = AgentSettings("claude-haiku-5-5", Effort.HIGH, 0.505, 0.5, 15, 2, 0.6)
    with pytest.raises(AgentError, match="practice included"):
        go(answer, count=3, limits=limits)
    runs = owner(copy).get("/v1/agent-runs").json()
    assert [run["status"] for run in runs] == ["gave_up", "done"] and runs[0]["cost_usd"] == 0


def test_the_real_service_is_refused(go, market):
    with pytest.raises(AgentError, match="your real service"):
        go(says(tool("submit_review", **REVIEW)), config=market)


def test_an_empty_practice_copy_is_explained(go, copy):
    conn = connect(copy.database)
    conn.execute("DELETE FROM events")
    conn.commit()
    with pytest.raises(AgentError, match="no signals"):
        go(says(tool("submit_review", **REVIEW)))


# What the service adds for the agents

def test_similar_stocks_are_of_the_same_sector_and_size(conn, market):
    """Volume times price is what counts. Without changes, every stock trades about the same number of shares."""
    ids = dict(conn.execute("SELECT symbol, id FROM instruments"))
    for symbol, factor in (("S03", 2), ("S04", 3), ("S05", 5), ("S06", 8), ("S07", 13), ("S08", 1000), ("S09", 2)):
        conn.execute("UPDATE daily_prices SET volume = 1000000.0 * ? / close WHERE instrument_id = ?",
                     (factor, ids[symbol]))
    conn.execute("UPDATE daily_prices SET volume = 1000000.0 / close WHERE instrument_id = ?", (ids["S02"],))
    for symbol in ("S00", "S01", "S09", "S10", "S11"):
        conn.execute("UPDATE instruments SET sector = 'Energy' WHERE id = ?", (ids[symbol],))
    found = similar_stocks(conn, ids["S02"], date(2024, 6, 28))
    assert [stock["symbol"] for stock in found] == ["S03", "S04", "S05", "S06",
                                                    "S07"] and set(found[0]) == {"id", "symbol", "name"}
    assert similar_stocks(conn, ids["S02"], date(2019, 1, 2)) == []


def test_similar_stocks_ignore_prices_that_cannot_be_right(conn, market):
    """A negative price or volume must not decide the size of a stock, or stop the briefing."""
    ids = dict(conn.execute("SELECT symbol, id FROM instruments"))
    first = similar_stocks(conn, ids["S02"], date(2024, 6, 28))[0]
    conn.execute("UPDATE daily_prices SET volume = -volume WHERE instrument_id = ? AND date <= '2024-06-28'",
                 (first["id"],))
    assert first not in similar_stocks(conn, ids["S02"], date(2024, 6, 28))


def test_only_the_practice_copy_says_so(copy, market):
    assert owner(copy).get("/v1/health").json()["is_practice"] is True
    assert owner(market).get("/v1/health").json()["is_practice"] is False


def test_practice_ends_with_the_emails_you_would_get(go, copy):
    go(says(stop="refusal"), says(tool("submit_review", **{**REVIEW, "reasons_for": []})), count=2)
    signals = {signal["date"] for signal in owner(copy).get("/v1/signals").json()[:2]}
    assert len(go.emails) == len(signals) and go.emails[0].parent == copy.database.parent / "emails"
    text = "".join(path.read_text() for path in go.emails)
    assert "Not reviewed by the Trader" in text and "The Trader's advice: BUY" in text
    assert "localhost:8322/signals" in text
