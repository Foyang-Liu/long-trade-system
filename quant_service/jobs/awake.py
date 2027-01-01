"""Living with a laptop that sleeps: keep it awake while a job runs, and notice when it slept in a break.

A closed lid still puts it to sleep, also during a job.
"""
import logging
import os
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta

CAFFEINATE = "/usr/bin/caffeinate"  # Part of macOS.
SLEPT = timedelta(minutes=2)  # A pause that takes this much longer than planned means that the machine was asleep.
log = logging.getLogger(__name__)


@contextmanager
def kept_awake() -> Iterator[None]:
    """Between jobs the Mac may sleep as usual. On other systems this does nothing."""
    if sys.platform != "darwin":
        yield
        return
    keeper = subprocess.Popen([CAFFEINATE, "-i", "-w", str(os.getpid())])  # -w: it also ends if this program is killed.
    try:
        yield
    finally:
        keeper.terminate()
        keeper.wait()


def rest(stop: threading.Event, clock: Callable[[], datetime], seconds: float, after_sleep: float) -> bool:
    """Wait for the next turn. If the machine slept meanwhile, wait again until it has been awake for a moment.

    Returns whether it slept.
    """
    slept = False
    while not stop.is_set():
        began = clock()
        stop.wait(seconds)
        if clock() - began <= timedelta(seconds=seconds) + SLEPT:
            break
        log.info("The machine was asleep. Going on in %d seconds", after_sleep)
        seconds, slept = after_sleep, True
    return slept
