"""Runs deploy/mac.sh against pretend macOS commands."""
import os
import plistlib
import shutil
import subprocess
from pathlib import Path

import pytest

PROJECT = Path(__file__).parents[2]
LABEL, AGENTS = "com.long-trade-system.quant", "com.long-trade-system.agents"
PRETEND = {
    # Remembers in files what is loaded.
    "launchctl": """name="$(basename "${3:-$2}" .plist)"
[ "$1" = print ] || echo "$1 ${name##*.}" >> "$HOME/calls"
case "$1" in
  print) [ -f "$HOME/loaded-$name" ] ;;
  bootstrap) [ -f "$3" ] && [ ! -f "$HOME/loaded-$name" ] && touch "$HOME/loaded-$name" ;;
  bootout) rm "$HOME/loaded-$name" ;;
esac""",
    "sysctl": 'case "$2" in hw.memsize) echo 17179869184 ;; *) echo 1 ;; esac',
    "df": "printf 'Filesystem 1G-blocks Used Available\\ndisk 460 226 234\\n'",
}


@pytest.fixture
def mac(tmp_path):
    """Call as mac("start"). The project's folder has a space in its name."""
    project, home, commands = tmp_path / "my project", tmp_path / "home", tmp_path / "bin"
    for folder in (project / ".venv/bin", home, commands):
        folder.mkdir(parents=True)
    shutil.copytree(PROJECT / "deploy", project / "deploy")
    for path, text in [(project / ".venv/bin/quant", ""), (project / ".venv/bin/agents", ""),
                       (project / ".venv/bin/python", "echo x86_64"),
                       *((commands / name, text) for name, text in PRETEND.items())]:
        path.write_text(f"#!/bin/bash\n{text}\n")
        path.chmod(0o755)

    def run(*words):
        return subprocess.run([project / "deploy/mac.sh", *words], capture_output=True, text=True, timeout=30,
                              env={"HOME": str(home), "PATH": f"{commands}:{os.environ['PATH']}"})
    run.project, run.home, run.agent = project, home, home / f"Library/LaunchAgents/{LABEL}.plist"
    return run


def is_loaded(mac, label):
    return (mac.home / f"loaded-{label}").exists()


def calls(mac):
    return (mac.home / "calls").read_text().splitlines()


def test_the_agents_run_too_once_they_have_a_key(mac):
    result = mac("start")
    assert "not set up" in result.stdout and not is_loaded(mac, AGENTS)
    assert "AI agents: not set up" in mac("check").stdout
    (mac.project / ".env.agents").write_text("# ANTHROPIC_API_KEY=x\nANTHROPIC_API_KEY=\n")
    mac("start")
    assert not is_loaded(mac, AGENTS)
    (mac.project / ".env.agents").write_text("ANTHROPIC_API_KEY=sk-ant-secret\n")
    result = mac("start")
    assert result.returncode == 0 and is_loaded(mac, AGENTS) and is_loaded(mac, LABEL)
    assert "sk-ant" not in result.stdout + result.stderr
    agent = plistlib.loads((mac.agent.parent / f"{AGENTS}.plist").read_bytes())
    assert agent["Label"] == AGENTS and agent["ProgramArguments"] == [f"{mac.project}/.venv/bin/agents", "run"]
    assert agent["KeepAlive"] == {"SuccessfulExit": False}
    assert agent["StandardErrorPath"] == f"{mac.project}/data/agents.log"
    assert "AI agents: in the background" in mac("check").stdout


def test_the_agents_stop_before_the_service(mac):
    """So that they can still tell it that they stop."""
    (mac.project / ".env.agents").write_text("ANTHROPIC_API_KEY=x\n")
    mac("start")
    assert mac("stop").returncode == 0
    assert calls(mac) == ["bootstrap quant", "bootstrap agents", "bootout agents", "bootout quant"]
    assert not list(mac.agent.parent.glob("*.plist")) and not is_loaded(mac, AGENTS)


def test_start_fills_in_the_folder_and_loads_the_service(mac):
    result = mac("start")
    assert result.returncode == 0, result.stderr
    agent = plistlib.loads(mac.agent.read_bytes())
    assert agent["Label"] == LABEL and agent["ProgramArguments"] == [f"{mac.project}/.venv/bin/quant", "run"]
    assert agent["WorkingDirectory"] == str(mac.project)
    assert agent["StandardOutPath"] == f"{mac.project}/data/service.log"
    assert is_loaded(mac, LABEL) and (mac.project / "data").is_dir()


def test_starting_again_replaces_the_old_one(mac):
    mac("start")
    assert mac("start").returncode == 0
    assert calls(mac) == ["bootstrap quant", "bootout quant", "bootstrap quant"]


def test_stop_removes_it_for_good(mac):
    mac("start")
    assert mac("stop").returncode == 0
    assert not mac.agent.exists() and not is_loaded(mac, LABEL)
    assert mac("stop").returncode == 0  # Already stopped.


def test_start_needs_the_installed_program(mac):
    (mac.project / ".venv/bin/quant").unlink()
    result = mac("start")
    assert result.returncode == 1 and "uv sync" in result.stderr and not mac.agent.exists()


def test_check_shows_what_the_mac_has(mac):
    text = mac("check").stdout
    assert "Memory: 16 GB" in text and "Disk: 234 GB free" in text and "made for Intel Macs" in text
    assert "not in the background" in text
    mac("start")
    assert "Service: in the background" in mac("check").stdout


def test_a_wrong_word_is_explained(mac):
    result = mac("restart")
    assert result.returncode == 2 and "check | start | stop" in result.stderr
