from collections import namedtuple

import pytest

from quant_service.monitor import checks
from quant_service.monitor.checks import Check, overall


@pytest.mark.parametrize("states, expected", [
    (["ok", "ok"], "ok"), (["ok", "warning"], "warning"), (["problem", "warning", "ok"], "problem")])
def test_the_worst_check_decides(states, expected):
    assert overall([Check("x", state, "") for state in states]) == expected


@pytest.mark.parametrize("free, expected", [(50, "ok"), (15, "warning"), (5, "problem")])
def test_disk_limits(monkeypatch, tmp_path, free, expected):
    usage = namedtuple("usage", "total used free")(100, 100 - free, free)
    monkeypatch.setattr(checks.shutil, "disk_usage", lambda _: usage)
    assert checks._disk(tmp_path / "quant.db").status == expected
