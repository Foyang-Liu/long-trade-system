"""The commands `agents run`, `agents review` and `agents status`, with the real service behind them and a pretend
Claude."""
import os
import shutil
import signal
import sys
import threading
import time
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from clients import trader
from fake_claude import FakeClaude, says, tool
from market import make_rule
from scanning import put_on, scan_days

from agents import main
from agents.budget import Month
from agents.service import Service
from agents.settings import load_settings
from quant_service.db import connect
from quant_service.lock import hold
from quant_service.scanner.signals import list_signals

RULE = make_rule(buy_when={"all": [{"factor": "price_vs_avg_200d", "op": ">", "value": -10}]}, max_positions=2,
                 sell_when={"any": [{"factor": "price_vs_avg_200d", "op": "<", "value": -10}]},
                 rank_by="price_vs_avg_200d")
BUY = says(tool("submit_review", verdict="buy", skip_reason=None, proof=None, summary="The trend goes on.",
                reasons_for=[],
                reasons_against=[{"text": "I looked at the news.", "source": "nothing_found"}],
                would_prove_it_wrong="Orders fall."))


@pytest.fixture
def folder(tmp_path):
    """A project folder with the settings of the agents."""
    shutil.copy(Path(__file__).parents[2] / "config.yaml", tmp_path)
    (tmp_path / ".env.agents").write_text("ANTHROPIC_API_KEY=sk-ant-x\nTRADER_KEY=abc\nSEC_CONTACT=me@example.com\n")
    return tmp_path


@pytest.fixture
def command(conn, market, folder, monkeypatch):
    """Runs `agents ...` in that folder. Two signals wait at the service."""
    put_on(conn, RULE)
    scan_days(conn, market, "2024-06-14", "2024-06-14")

    def command(*words, claude=BUY):
        command.claude = FakeClaude(claude)
        monkeypatch.setattr(sys, "argv", ["agents", *words])
        main.main()
    command.signals = [signal["id"] for signal in list_signals(conn, "new")]
    monkeypatch.chdir(folder)
    config = replace(market, agents=load_settings(folder, ()).agents)
    monkeypatch.setattr(main, "_service", lambda settings, address: Service(trader(config), sleep=lambda _: None))
    monkeypatch.setattr(main, "connect", lambda key: command.claude.client)
    return command


@pytest.fixture
def old_handler():
    before = signal.getsignal(signal.SIGTERM)
    yield
    signal.signal(signal.SIGTERM, before)


def values(conn, query):
    return [tuple(row) for row in conn.execute(query)]


def stop_when_reviewed(database, count):
    """What the operating system does when the Mac shuts down, or `deploy/mac.sh stop`."""
    confirmed = "SELECT COUNT(*) FROM events WHERE recipient = 'trader' AND status = 'confirmed'"

    def wait():
        with closing(connect(database)) as conn:
            for _ in range(1_000):
                if values(conn, confirmed) == [(count,)]:
                    break
                time.sleep(0.01)
        os.kill(os.getpid(), signal.SIGTERM)
    threading.Thread(target=wait, daemon=True).start()


def switch_off(folder):
    path = folder / "config.yaml"
    path.write_text(path.read_text().replace("review_signals: true", "review_signals: false"))


def test_run_reviews_until_it_is_stopped_and_says_goodbye(conn, market, command, old_handler, monkeypatch, capsys):
    monkeypatch.setattr("agents.program.LOOK_WHEN_BUSY_SECONDS", 0.05)
    stop_when_reviewed(market.database, 2)
    with pytest.raises(SystemExit) as end:
        command("run")
    assert end.value.code == 0 and "The agents are running, with claude-haiku-5-5" in capsys.readouterr().out
    assert values(conn, "SELECT COUNT(*) FROM trader_reviews") == [(2,)]
    assert values(conn, "SELECT stopped_at IS NOT NULL FROM agent_programs") == [(1,)]


def test_run_does_nothing_when_the_trader_is_switched_off(conn, command, folder, old_handler, capsys):
    switch_off(folder)
    command("run")
    assert "switched off" in capsys.readouterr().out and values(conn, "SELECT COUNT(*) FROM agent_programs") == [(0,)]


def test_run_starts_only_once(command, folder, old_handler):
    with hold(load_settings(folder, ()).lock_file, ""), pytest.raises(SystemExit, match="already running"):
        command("run")


def test_review_saves_and_shows_the_review_of_one_signal(conn, command, capsys):
    number = command.signals[0]
    command("review", str(number))
    out = capsys.readouterr().out
    assert f"Reviewing signal {number} with claude-haiku-5-5" in out and "The Trader's advice: BUY" in out
    assert "http://localhost:8321/signals" in out
    assert values(conn, "SELECT signal_id, verdict FROM trader_reviews") == [(number, "buy")]


def test_review_shows_why_there_is_none(conn, command, capsys):
    command("review", str(command.signals[0]), claude=says(stop="refusal"))
    assert "Not reviewed: Claude declined to answer" in capsys.readouterr().out
    assert values(conn, "SELECT COUNT(*) FROM trader_reviews") == [(0,)]
    with pytest.raises(SystemExit, match="service refused"):
        command("review", "99")


def test_status_shows_the_state_the_costs_and_what_waits(command, folder, capsys):
    settings, now = load_settings(folder, ()), datetime.now(UTC)
    month = Month(settings.spending_file, settings.agents)
    month.start("practice/1", now, 0.5)
    month.finish("practice/1", now, 0.25)
    command("status")
    out = capsys.readouterr().out
    assert "Agent program: not running" in out and "Spent this month: 0.25 of 10.00 USD" in out
    first, second = sorted(command.signals)
    assert f"Signals waiting for a review: {first}, {second}" in out
    with hold(settings.lock_file, ""):
        command("status")
    assert "Agent program: running" in capsys.readouterr().out
    switch_off(folder)
    command("status")
    assert "Agent program: switched off in config.yaml" in capsys.readouterr().out
