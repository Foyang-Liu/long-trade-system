from argparse import Namespace
from dataclasses import replace
from pathlib import Path

import pytest

from quant_service import cli
from quant_service.config import create_keys, load_config

PROJECT = Path(__file__).parents[2]


@pytest.fixture
def folder(tmp_path, monkeypatch) -> Path:
    for name in ("SHARADAR_API_KEY", "SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "EMAIL_TO", "EMAIL_FROM",
                 "WATCHER_ALIVE_URL", "WATCHER_DAILY_URL", "OWNER_KEY", "TRADER_KEY", "RESEARCHER_KEY"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "config.yaml").write_text((PROJECT / "config.yaml").read_text())
    return tmp_path


def test_the_projects_own_settings_are_valid(folder):
    config = load_config(folder)
    assert config.mode in ("sample", "full") and config.api_key == "test-api-key"
    assert 0 < config.backtest.loss_limit < 1


def test_the_key_comes_from_the_env_file(folder):
    (folder / ".env").write_text("# my key\nSHARADAR_API_KEY = 'abc=123'\n")
    assert load_config(folder).api_key == "abc=123"


def test_a_wrong_mode_is_refused(folder):
    path = folder / "config.yaml"
    path.write_text(path.read_text().replace("mode: sample", "mode: everything"))
    with pytest.raises(SystemExit, match=r"provider\.mode"):
        load_config(folder)


def test_a_missing_file_is_explained(tmp_path):
    with pytest.raises(SystemExit, match=r"config\.yaml not found"):
        load_config(tmp_path)


EMAIL = "SMTP_HOST=smtp.example.com\nSMTP_USER=me@example.com\nSMTP_PASSWORD=secret\nEMAIL_TO=you@example.com\n"


def test_the_example_env_file_means_no_emails(folder):
    (folder / ".env").write_text((PROJECT / ".env.example").read_text())
    config = load_config(folder)
    assert config.email is None and config.watcher is None and config.api_key == "test-api-key"


def test_email_settings_come_from_the_env_file(folder):
    (folder / ".env").write_text(EMAIL + "WATCHER_ALIVE_URL=https://watcher.example/abc\n")
    config = load_config(folder)
    assert (config.email.port, config.email.sender, config.watcher.daily_url) == (587, "me@example.com", None)
    assert "secret" not in repr(config) and "abc" not in repr(config)


@pytest.mark.parametrize("text, message", [
    (EMAIL.replace("EMAIL_TO=you@example.com", ""), "also need EMAIL_TO"),
    (EMAIL + "SMTP_PORT=mail", "SMTP_PORT must be a number"),
    ("WATCHER_ALIVE_URL=http://watcher.example", "must start with https")])
def test_incomplete_settings_are_explained(folder, text, message):
    (folder / ".env").write_text(text)
    with pytest.raises(SystemExit, match=message):
        load_config(folder)


def test_new_keys_are_random_and_keep_the_rest_of_the_file(folder):
    path = folder / ".env"
    path.write_text(EMAIL + "OWNER_KEY=\n# a note\n")
    assert create_keys(folder) == ["OWNER_KEY", "TRADER_KEY", "RESEARCHER_KEY"]
    config, text = load_config(folder), path.read_text()
    assert len(config.keys.owner) >= 40 and config.keys.owner != config.keys.trader
    assert text.startswith(EMAIL + "# a note\n") and text.count("OWNER_KEY=") == 1
    assert path.stat().st_mode & 0o077 == 0  # Other users of the machine cannot read it.
    assert config.keys.owner not in repr(config) and config.keys.trader not in repr(config)
    assert create_keys(folder) == [] and path.read_text() == text


def test_keys_can_be_made_without_an_env_file(folder):
    create_keys(folder)
    assert load_config(folder).keys.owner


@pytest.mark.parametrize("owner, trader", [("short", ""), ("k" * 40, "k" * 40)])
def test_weak_keys_are_refused_without_showing_them(folder, owner, trader):
    (folder / ".env").write_text(f"OWNER_KEY={owner}\nTRADER_KEY={trader}\n")
    with pytest.raises(SystemExit, match="must differ and have at least 32") as error:
        load_config(folder)
    assert owner not in str(error.value)


@pytest.mark.parametrize("is_practice, asked, port", [(False, None, 8321), (True, None, 8322), (True, 9000, 9000)])
def test_the_service_and_its_practice_copy_have_their_own_ports(config, monkeypatch, is_practice, asked, port):
    """So that both can be open at once."""
    used = []
    monkeypatch.setattr("uvicorn.run", lambda app, **given: used.append((given["host"], given["port"])))
    cli._serve(replace(config, is_practice=is_practice), Namespace(port=asked))
    assert used == [("127.0.0.1", port)]
