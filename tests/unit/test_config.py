from pathlib import Path

import pytest

from quant_service.config import load_config

PROJECT = Path(__file__).parents[2]


@pytest.fixture
def folder(tmp_path, monkeypatch) -> Path:
    monkeypatch.delenv("SHARADAR_API_KEY", raising=False)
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
