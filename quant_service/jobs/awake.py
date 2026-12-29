"""Keeps a Mac from falling asleep while a job runs. A closed lid still puts a laptop to sleep."""
import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager

CAFFEINATE = "/usr/bin/caffeinate"  # Part of macOS.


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
