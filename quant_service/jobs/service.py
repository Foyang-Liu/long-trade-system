"""The program that runs all day: one thread for the jobs and emails, one for the checks."""
import fcntl
import logging
import os
import sqlite3
import threading
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from quant_service.config import Config
from quant_service.db import connect
from quant_service.errors import trace
from quant_service.jobs import queue, worker
from quant_service.jobs.worker import Tools
from quant_service.monitor.alerts import email_alerts, record_checks
from quant_service.monitor.checks import Check, Level, Name, run_checks
from quant_service.monitor.service_runs import heartbeat, service_started, service_stopped
from quant_service.monitor.watcher import ping
from quant_service.notifier.deliver import deliver
from quant_service.notifier.mailer import Mailer

WORK_EVERY_SECONDS = 60
CHECK_EVERY_SECONDS = 300
SLEPT = timedelta(minutes=2)  # A pause that takes this much longer than planned means that the machine was asleep.
WORK_AFTER_SLEEP_SECONDS = 60     # Wi-Fi needs a moment to come back.
CHECK_AFTER_SLEEP_SECONDS = 300   # First the work gets a chance to catch up. Otherwise you get alerts about the sleep itself.
log = logging.getLogger(__name__)


class AlreadyRunning(Exception):
    """Two services at once would do everything twice."""


@contextmanager
def only_one(database: Path) -> Iterator[None]:
    """Held by the running service. The operating system releases it, also after a crash."""
    database.parent.mkdir(parents=True, exist_ok=True)
    with (database.parent / "service.lock").open("w") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise AlreadyRunning("The daily service is already running, so it does this by itself. See: quant status") from None
        yield


def work(conn: sqlite3.Connection, config: Config, tools: Tools, clock: Callable[[], datetime]) -> None:
    """Everything that is due now. The caller holds the `only_one` lock."""
    queue.recover(conn, config.service.crash_tries, clock())
    worker.plan(conn, clock())
    while worker.run_next(conn, config, tools, clock()):
        deliver(conn, tools.mailer, clock())
    deliver(conn, tools.mailer, clock())


def watch(conn: sqlite3.Connection, config: Config, mailer: Mailer | None, now: datetime) -> list[Check]:
    """Run the checks, email what changed, and give a sign of life."""
    checks = run_checks(conn, config, now)
    if config.watcher:
        ping(config.watcher.alive_url, failed=any(c.name == Name.EMAIL and c.status == Level.PROBLEM for c in checks))
    record_checks(conn, checks, now)
    email_alerts(conn, mailer, now)
    return checks


def _clock() -> datetime:
    return datetime.now(UTC)


class Service:
    """Starts both threads. Use it in a `with` block.

    An unexpected error ends the whole program at once. The operating system starts it again, and the next start
    records the crash. If nothing restarts it, the signs of life stop and the outside watcher warns you.
    """

    def __init__(self, config: Config, tools: Tools, clock: Callable[[], datetime] = _clock, crash: Callable[[int], object] = os._exit):
        self._config, self._tools, self._clock, self._crash = config, tools, clock, crash
        self._stop = threading.Event()
        self._threads = [threading.Thread(target=self._repeat, args=step, name=step[0].__name__, daemon=True)
                         for step in ((self._work, WORK_EVERY_SECONDS, WORK_AFTER_SLEEP_SECONDS),
                                      (self._watch, CHECK_EVERY_SECONDS, CHECK_AFTER_SLEEP_SECONDS))]

    def __enter__(self) -> "Service":
        with closing(connect(self._config.database)) as conn:
            self._run_id = service_started(conn, self._clock())
            worker.plan(conn, self._clock())  # So that the first checks see that the missed scan is about to run.
        for thread in self._threads:
            thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=20)
        if not any(thread.is_alive() for thread in self._threads):  # Otherwise a job is cut off, which counts as a crash.
            with closing(connect(self._config.database)) as conn:
                service_stopped(conn, self._run_id, self._clock())

    def _repeat(self, step: Callable[[sqlite3.Connection], None], seconds: int, after_sleep: int) -> None:
        try:
            with closing(connect(self._config.database)) as conn:
                while not self._stop.is_set():
                    try:
                        step(conn)
                    except sqlite3.OperationalError as error:
                        if error.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                            raise
                        log.info("The database is busy with a large save. Trying again in %d seconds", seconds)
                    self._rest(seconds, after_sleep)
        except Exception as error:  # Not raised again: this ends the whole program instead of one thread.
            log.error("The daily service stops because of an unexpected error: %s", trace(error))
            self._crash(1)

    def _rest(self, seconds: int, after_sleep: int) -> None:
        """Wait for the next turn. If the machine slept meanwhile, wait again until it has been awake for a moment."""
        while not self._stop.is_set():
            began = self._clock()
            self._stop.wait(seconds)
            if self._clock() - began <= timedelta(seconds=seconds) + SLEPT:
                return
            log.info("The machine was asleep. Going on in %d seconds", after_sleep)
            seconds = after_sleep

    def _work(self, conn: sqlite3.Connection) -> None:
        heartbeat(conn, self._run_id, self._clock())
        work(conn, self._config, self._tools, self._clock)

    def _watch(self, conn: sqlite3.Connection) -> None:
        watch(conn, self._config, self._tools.mailer, self._clock())
