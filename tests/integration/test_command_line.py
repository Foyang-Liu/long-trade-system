"""Runs the real `quant` command against a pretend Sharadar on this machine."""
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from fake_sharadar import FakeSharadar

PROJECT = Path(__file__).parents[2]
OWNER_KEY = "owner-key-only-for-the-tests-0000000"
OWNER = {"Authorization": f"Bearer {OWNER_KEY}"}


@pytest.fixture
def server():
    fake = FakeSharadar()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            answer = fake(httpx.Request("GET", f"http://localhost{self.path}"))
            self.send_response(answer.status_code)
            self.end_headers()
            self.wfile.write(answer.content)

        def log_message(self, *args):
            pass
    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    yield fake, f"http://127.0.0.1:{http.server_port}/v1.0/data"
    http.shutdown()


@pytest.fixture
def quant(tmp_path, server):
    """Call as quant("update"). The clock stands still on 2 July 2024."""
    text = (PROJECT / "config.yaml").read_text()
    start, end = text.index("  sample_tickers:"), text.index("# Which stocks")
    (tmp_path / "config.yaml").write_text(text[:start] + "  sample_tickers: [AAA, BBB, OLD]\n\n" + text[end:])
    starter = tmp_path / "start.py"
    starter.write_text(f"""
import datetime, sys
from quant_service.ingestion import load, sharadar
from quant_service import cli
from quant_service.jobs import service
class Clock(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2024, 7, 2, 12, tzinfo=tz)
load.datetime = cli.datetime = service.datetime = Clock
sharadar.BASE_URL = {server[1]!r}
sys.argv[0] = "quant"
cli.main()
""")
    environment = {**os.environ, "PYTHONPATH": str(PROJECT), "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
    for name in ("SHARADAR_API_KEY", "SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "EMAIL_TO", "WATCHER_ALIVE_URL",
                 "WATCHER_DAILY_URL",
                 "TRADER_KEY", "RESEARCHER_KEY"):
        environment.pop(name, None)
    environment["OWNER_KEY"] = OWNER_KEY

    def call(*arguments, background=False):
        command = [sys.executable, str(starter), *arguments]
        if background:
            return subprocess.Popen(command, cwd=tmp_path, env=environment)
        return subprocess.run(command, cwd=tmp_path, env=environment, capture_output=True, text=True, timeout=60)
    return call


def test_from_first_use_to_a_working_status(quant):
    before = quant("status")
    assert before.returncode == 1 and "Nothing downloaded yet" in before.stdout
    done = quant("update")
    assert done.returncode == 0, done.stderr
    assert "OK       Market data: 100.0% of stocks updated for 2024-07-01" in quant("status").stdout


def test_a_refused_key_gives_a_clear_message(quant, server):
    server[0].key = "another-key"
    result = quant("update")
    assert result.returncode == 1 and "Sharadar refused access" in result.stderr and "Traceback" not in result.stderr


def test_backtest_explains_what_is_wrong(quant, tmp_path):
    assert "No such file" in quant("backtest", "missing.yaml").stderr
    (tmp_path / "bad.yaml").write_text("strategy: x")
    assert "Backtest failed" in quant("backtest", "bad.yaml").stderr


def test_the_status_page_is_served(quant):
    process = quant("serve", "--port", "18321", background=True)
    try:
        for _ in range(100):
            try:
                answer = httpx.get("http://127.0.0.1:18321/status", trust_env=False, headers=OWNER)
                break
            except httpx.ConnectError:
                time.sleep(0.1)
        assert answer.status_code == 200 and "Trading service status" in answer.text
    finally:
        process.terminate()
        process.wait()


def test_strategy_commands_explain_what_is_wrong(quant):
    rule = str(PROJECT / "strategies" / "us-trend-12m.yaml")
    assert "No market data yet" in quant("train", rule).stderr
    quant("update")
    assert "Not enough price history" in quant("train", rule).stderr
    assert quant("strategies").stdout == "us-trend-12m version 1: draft\n"
    assert "must be trained first" in quant("submit", "us-trend-12m").stderr
    assert "cannot become 'retired'" in quant("retire", "us-trend-12m", "--reason", "Test").stderr
    for command in (("train", "missing.yaml"), ("submit", "missing")):
        result = quant(*command)
        assert result.returncode == 1 and "Traceback" not in result.stderr


def test_a_day_with_trades(quant, tmp_path):
    done = quant("daily")
    assert done.returncode == 0, done.stderr
    assert "Daily scan: Finished for 2024-07-01" in done.stdout and "No open signals" in done.stdout
    assert "Trade 1 is saved: buy 10 AAA at 100.00 USD, fee 1 USD" in quant("buy", "aaa", "10", "100", "--date",
                                                                            "2024-06-12").stdout
    assert "Not saved: On 2024-07-01 you held 10 shares of AAA" in quant("sell", "AAA", "11", "120", "--date",
                                                                         "2024-07-01").stderr
    portfolio = quant("portfolio").stdout
    assert "value 1,200.00 USD, gain 199.00 USD. Normal sale from 2024-09-12" in portfolio
    assert "Trade 1 no longer counts" in quant("void", "1").stdout and "voided" in quant("trades").stdout
    assert "Total value 0.00 USD" in quant("portfolio").stdout
    assert quant("block", "BBB").stdout == "BBB: blocked\n" and quant("forget", "BBB").stdout == "BBB: no preference\n"
    for command, message in ((("skip", "9", "--reason", "x"), "no signal 9"), (("seen", "9"), "no open problem 9"),
                             (("test-email",), "not set up yet"),
                             (("--practice", "signals"), "no practice copy yet"),
                             (("--practice", "daily"), "Not possible with --practice")):
        result = quant(*command)
        assert result.returncode == 1 and message in result.stderr and "Traceback" not in result.stderr


def test_a_failed_daily_scan_says_why(quant, server):
    server[0].key = "another-key"
    result = quant("daily")
    assert result.returncode == 1 and "The daily scan failed: AccessDenied" in result.stderr
    assert "Traceback" not in result.stderr


def test_the_daily_service_runs_and_only_once(quant):
    process = quant("run", "--port", "18322", background=True)
    try:
        for _ in range(200):
            try:
                if httpx.get("http://127.0.0.1:18322/v1/data/status", trust_env=False,
                             headers=OWNER).json()["runs"][0]["status"] == "ok":
                    break
            except (httpx.ConnectError, IndexError):
                pass
            time.sleep(0.1)
        else:
            raise AssertionError("The service downloaded nothing")
        second = quant("run", "--port", "18323")
        assert second.returncode == 1 and "already running" in second.stderr
        assert "already running" in quant("daily").stderr
    finally:
        process.terminate()
        assert process.wait(timeout=30) in (0, -15)
    assert "Stopped by hand" in quant("status").stdout
