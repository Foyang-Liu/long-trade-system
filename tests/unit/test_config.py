from pathlib import Path

import pytest

from quant_service.config import load_config

PROJECT = Path(__file__).parents[2]


@pytest.fixture
def folder(tmp_path, monkeypatch) -> Path:
    for name in ("SHARADAR_API_KEY", "SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "EMAIL_TO", "EMAIL_FROM",
                 "WATCHER_ALIVE_URL", "WATCHER_DAILY_URL"):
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
    (EMAIL.replace("EMAIL_TO=you@example.com", ""), "also need EMAIL_TO"), (EMAIL + "SMTP_PORT=mail", "SMTP_PORT must be a number"),
    ("WATCHER_ALIVE_URL=http://watcher.example", "must start with https")])
def test_incomplete_settings_are_explained(folder, text, message):
    (folder / ".env").write_text(text)
    with pytest.raises(SystemExit, match=message):
        load_config(folder)
