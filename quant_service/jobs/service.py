"""The program that runs all day: one thread for the jobs and emails, one for the checks."""
import logging
import os
import sqlite3
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager, closing
from datetime import UTC, datetime
from pathlib import Path

from quant_service.advice.programs import reviews_expected, rounds_expected
from quant_service.advice.research import close_late_round, open_due_round, tell_researcher
from quant_service.config import Config
from quant_service.db import connect
from quant_service.errors import trace
from quant_service.jobs import queue, worker
from quant_service.jobs.awake import rest
from quant_service.jobs.worker import Tools
from quant_service.lock import hold
from quant_service.monitor.alerts import email_alerts, record_checks
from quant_service.monitor.checks import Check, Level, Name, run_checks
from quant_service.monitor.service_runs import heartbeat, service_started, service_stopped
from quant_service.monitor.watcher import ping
from quant_service.notifier.deliver import ReviewWait, deliver
from quant_service.notifier.mailer import Mailer
from quant_service.scanner.scan import missed_days

WORK_EVERY_SECONDS = 60
CHECK_EVERY_SECONDS = 300
WORK_AFTER_SLEEP_SECONDS = 60     # Wi-Fi needs a moment to come back.
# First the work gets a chance to catch up. Otherwise you get alerts about the sleep itself.
CHECK_AFTER_SLEEP_SECONDS = 300
log = logging.getLogger(__name__)


def only_one(database: Path) -> AbstractContextManager[None]:
    """Held by the running service."""
    return hold(database.parent / "service.lock", "The daily service is already running, so it does this by itself. "
                                                  "See: quant status")


def work(conn: sqlite3.Connection, config: Config, tools: Tools, clock: Callable[[], datetime],
         awake_since: datetime | None = None) -> None:
    """Everything that is due now. The caller holds the `only_one` lock.

    `awake_since`: only from the service that runs all day. Then signals wait for the Trader, if you use it.
    `quant daily` sends them at once, because nobody would send them later.
    """
    def send() -> None:
        is_waiting = awake_since is not None and reviews_expected(conn, config.agents)
        deliver(conn, tools.mailer, clock(), ReviewWait(awake_since) if is_waiting else None)

    queue.recover(conn, config.service.crash_tries, clock())
    close_late_round(conn, clock())  # First, so that the Mac does not wake up days later to train for it.
    worker.plan(conn, clock())
    while worker.run_next(conn, config, tools, clock()):
        close_late_round(conn, clock())  # Before the next job, which could be a training run of it.
        tell_researcher(conn, clock())
        send()
    tell_researcher(conn, clock())  # Also about jobs that were given up at the start of this function.
    if awake_since is not None and rounds_expected(conn, config) and not missed_days(conn, worker.due_day(clock())):
        open_due_round(conn, clock())
    send()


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

    def __init__(self, config: Config, tools: Tools, clock: Callable[[], datetime] = _clock,
                 crash: Callable[[int], object] = os._exit):
        self._config, self._tools, self._clock, self._crash = config, tools, clock, crash
        self._stop = threading.Event()
        self._awake_since = clock()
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
        # Otherwise a job is cut off, which counts as a crash.
        if not any(thread.is_alive() for thread in self._threads):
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
                    if rest(self._stop, self._clock, seconds, after_sleep):
                        self._awake_since = self._clock()
        except Exception as error:  # Not raised again: this ends the whole program instead of one thread.
            log.error("The daily service stops because of an unexpected error: %s", trace(error))
            self._crash(1)

    def _work(self, conn: sqlite3.Connection) -> None:
        heartbeat(conn, self._run_id, self._clock())
        work(conn, self._config, self._tools, self._clock, self._awake_since)

    def _watch(self, conn: sqlite3.Connection) -> None:
        watch(conn, self._config, self._tools.mailer, self._clock())
