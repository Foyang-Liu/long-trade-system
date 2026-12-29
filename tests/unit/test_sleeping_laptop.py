"""What the daily service does on a laptop that sleeps between its jobs."""
import os
import sys
from datetime import UTC, datetime, timedelta

import pytest

from quant_service.jobs import awake
from quant_service.jobs.awake import kept_awake
from quant_service.jobs.service import Service

START = datetime(2024, 7, 2, 22, tzinfo=UTC)


class Naps:
    """A clock and a stop signal in one: every wait takes as long as planned, plus the next nap."""

    def __init__(self, *naps: timedelta):
        self.now, self.naps, self.waits = START, list(naps), []

    def wait(self, seconds):
        self.waits.append(seconds)
        self.now += timedelta(seconds=seconds) + (self.naps.pop(0) if self.naps else timedelta())

    def is_set(self):
        return False


@pytest.mark.parametrize("naps, waits", [
    ([], [60]),
    ([timedelta(minutes=2)], [60]),                               # A busy machine is not a sleeping one.
    ([timedelta(hours=9)], [60, 300]),
    ([timedelta(hours=1), timedelta(hours=8)], [60, 300, 300])])  # Awake for only a moment in between.
def test_after_a_sleep_the_service_waits_until_the_machine_is_really_back(config, naps, waits):
    clock = Naps(*naps)
    service = Service(config, tools=None, clock=lambda: clock.now)
    service._stop = clock
    service._rest(60, after_sleep=300)
    assert clock.waits == waits


@pytest.fixture
def commands(monkeypatch):
    seen = []

    class Process:
        def __init__(self, command):
            seen.append(command)

        def terminate(self):
            seen.append("ended")

        def wait(self):
            pass
    monkeypatch.setattr(awake.subprocess, "Popen", Process)
    return seen


def test_a_mac_is_kept_awake_only_during_the_job(monkeypatch, commands):
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(ValueError, match="broken"), kept_awake():
        assert commands == [["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())]]
        raise ValueError("broken")
    assert commands[1:] == ["ended"]


def test_other_systems_need_nothing(monkeypatch, commands):
    monkeypatch.setattr(sys, "platform", "linux")
    with kept_awake():
        pass
    assert commands == []
