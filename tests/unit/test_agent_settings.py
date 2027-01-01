"""The agents' own key file and the `agents` command."""
import re
import shutil
import sys
from pathlib import Path

import pytest

from agents import AgentError, main
from agents.budget import PRICES
from agents.settings import load_settings
from quant_service.config import PRACTICE_PORT, create_keys, load_config, read_env_file, share_agent_keys

PROJECT = Path(__file__).parents[2]
EVERYTHING = ("ANTHROPIC_API_KEY", "TRADER_KEY", "SEC_CONTACT")


@pytest.fixture
def folder(tmp_path):
    for name in ("config.yaml", ".env.agents.example"):
        shutil.copy(PROJECT / name, tmp_path)
    return tmp_path


@pytest.fixture
def filled(folder):
    (folder / ".env.agents").write_text("ANTHROPIC_API_KEY=sk-ant-x\nTRADER_KEY=abc\nSEC_CONTACT=me@example.com\n")
    return folder


def run_command(monkeypatch, folder, *words):
    monkeypatch.chdir(folder)
    monkeypatch.setattr(sys, "argv", ["agents", *words])
    main.main()


def test_the_agents_get_only_their_own_keys(folder):
    (folder / ".env").write_text("SMTP_PASSWORD=secret\n")
    create_keys(folder)
    assert share_agent_keys(folder) and not share_agent_keys(folder)
    path = folder / ".env.agents"
    text, service = path.read_text(), read_env_file(folder / ".env")
    assert read_env_file(path) == {"ANTHROPIC_API_KEY": "", "SEC_CONTACT": "", "TRADER_KEY": service["TRADER_KEY"],
                                   "RESEARCHER_KEY": service["RESEARCHER_KEY"]}
    assert service["OWNER_KEY"] not in text and "secret" not in text and "platform.claude.com" in text
    assert path.stat().st_mode & 0o777 == 0o600


def test_a_changed_key_is_copied_and_the_rest_stays(filled):
    (filled / ".env").write_text("TRADER_KEY=new\nRESEARCHER_KEY=other\n")
    assert share_agent_keys(filled)
    assert read_env_file(filled / ".env.agents") == {"ANTHROPIC_API_KEY": "sk-ant-x", "SEC_CONTACT": "me@example.com",
                                                     "TRADER_KEY": "new", "RESEARCHER_KEY": "other"}


def test_settings_come_from_the_agents_file_only(filled, monkeypatch):
    (filled / ".env").write_text("ANTHROPIC_API_KEY=wrong\n")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "wrong too")
    settings = load_settings(filled, EVERYTHING)
    assert (settings.anthropic_key, settings.trader_key, settings.sec_contact) == ("sk-ant-x", "abc", "me@example.com")
    assert settings.logs == filled / "data" / "agent-runs" and settings.agents == load_config(filled).agents
    assert not any(secret in repr(settings) for secret in ("sk-ant-x", "abc", "me@example.com"))


def test_the_chosen_model_and_limits():
    """Decided on 2026-12-26 for the three months' test."""
    limits = load_config(PROJECT).agents
    assert (limits.model, limits.effort, limits.monthly_budget_usd, limits.review_budget_usd) == ("claude-haiku-5-5",
                                                                                                  "high", 10, 0.5)
    assert limits.model in PRICES


def test_an_unknown_effort_is_explained_by_the_agents_and_the_service(filled):
    path = filled / "config.yaml"
    path.write_text(path.read_text().replace("effort: high", "effort: hihg"))
    for load in (lambda: load_settings(filled, EVERYTHING), lambda: load_config(filled)):
        with pytest.raises(SystemExit, match=r"agents\.effort must be low, medium, high, xhigh, max"):
            load()


@pytest.mark.parametrize("line, problem", [("SEC_CONTACT=\n", "has no SEC_CONTACT"),
                                           ("SEC_CONTACT=me\n", "must be an email address")])
def test_a_missing_or_wrong_line_is_explained(filled, line, problem):
    (filled / ".env.agents").write_text(f"ANTHROPIC_API_KEY=x\nTRADER_KEY=y\n{line}")
    with pytest.raises(AgentError, match=problem):
        load_settings(filled, EVERYTHING)
    assert load_settings(filled, ("ANTHROPIC_API_KEY",)).anthropic_key == "x"


def test_no_file_at_all_is_explained(folder, tmp_path_factory):
    with pytest.raises(AgentError, match="quant keys"):
        load_settings(folder, EVERYTHING)
    with pytest.raises(AgentError, match="project folder"):
        load_settings(tmp_path_factory.mktemp("empty"), EVERYTHING)


def test_secret_files_are_never_committed():
    ignored = (PROJECT / ".gitignore").read_text().splitlines()
    assert ".env" in ignored and ".env.agents" in ignored
    assert set(read_env_file(PROJECT / ".env.agents.example").values()) == {""}


def test_the_agents_never_open_the_services_secrets():
    code = "".join(path.read_text() for path in (PROJECT / "agents").rglob("*.py"))
    assert not re.search(r"load_config|['\"]\.env['\"]|OWNER_KEY|os\.environ", code)


# The command

def test_the_command_explains_what_is_missing(folder, monkeypatch):
    with pytest.raises(SystemExit, match="has no ANTHROPIC_API_KEY and no TRADER_KEY and no SEC_CONTACT"):
        run_command(monkeypatch, folder, "practice")
    with pytest.raises(SystemExit, match="has no ANTHROPIC_API_KEY"):
        run_command(monkeypatch, folder, "cases")


def test_the_command_says_when_the_practice_copy_is_not_running(filled, monkeypatch):
    with pytest.raises(SystemExit, match="--practice serve"):
        run_command(monkeypatch, filled, "practice", "--address", "http://127.0.0.1:9")
    with pytest.raises(SystemExit, match="1 or more"):
        run_command(monkeypatch, filled, "practice", "--count", "0")


def folder_with(folder):
    (folder / "email.txt").write_text("Subject: Buy signal: ABC")
    return folder / "email.txt"


def test_the_practice_command_goes_to_the_practice_copy(filled, monkeypatch):
    seen = []
    monkeypatch.setattr(main.httpx, "Client", lambda **given: seen.append(given.get("base_url")))
    monkeypatch.setattr("agents.trader.practice.practise", lambda *given: iter([folder_with(filled)]))
    run_command(monkeypatch, filled, "practice")
    assert "http://localhost:8322" in seen and PRACTICE_PORT == 8322


def test_the_cases_command_counts_and_adds_up(filled, monkeypatch, capsys):
    from fake_claude import FakeClaude, says, tool
    review = {"verdict": "buy", "skip_reason": None, "proof": None, "summary": "Fine.", "reasons_for": [],
              "would_prove_it_wrong": "x",
              "reasons_against": [{"text": "x", "source": "nothing_found"}]}
    monkeypatch.setattr(main, "connect", lambda key: FakeClaude(says(tool("submit_review", **review), read=0,
                                                                     written=16_000)).client)
    run_command(monkeypatch, filled, "cases", "--model", "claude-opus-5-6", "--limit", "2", "--only", "slow-quarter",
                "signed-takeover-for-cash")
    out = capsys.readouterr().out
    assert "2 made-up signals for claude-opus-5-6. Each costs at most 2.00 USD" in out
    assert "right  slow-quarter: buy\n" in out
    assert "WRONG  signed-takeover-for-cash: buy. Expected skip because of being_acquired" in out
    assert "1 of 2 right. Cost: 0.64 USD" in out  # 2 x 16,000 tokens at 20 USD per million.
