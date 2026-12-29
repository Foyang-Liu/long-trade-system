"""`agents run`: all day, it reviews every new signal, so that your email about it has the Trader's advice.

It may be stopped at any moment. A signal waits at the service until its review is done, and the service never lets the
same review be done twice.
"""
import logging
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from agents import AgentError
from agents.budget import Month, MonthUsedUp
from agents.run_log import new_folder
from agents.service import ServiceRefused, ServiceUnavailable, WaitingSignal
from agents.trader.record import Trader, review_run
from agents.trader.review import Result
from quant_service.advice import AlreadyDone, BudgetUsedUp, TriedEnough
from quant_service.advice.programs import SignOfLife
from quant_service.advice.runs import RunResult
from quant_service.errors import trace
from quant_service.jobs.awake import kept_awake, rest

MOST_AT_ONCE = 3
TRY_AGAIN = timedelta(minutes=10)
LOOK_EVERY_SECONDS, LOOK_WHEN_BUSY_SECONDS = 60, 10
AFTER_SLEEP_SECONDS = 60  # Wi-Fi needs a moment to come back.
NO_MORE_TRIES = {AlreadyDone.code, BudgetUsedUp.code, TriedEnough.code}
PROBLEM_LENGTH = 500  # Characters
log = logging.getLogger(__name__)


@dataclass
class _Job:
    """One review in a thread of its own."""
    signal: WaitingSignal
    run_id: int | None = None
    result: Result | None = None
    error: Exception | None = None
    is_over: bool = False


class Daily:
    def __init__(self, trader: Trader):
        self._trader = trader
        self._month = Month(trader.settings.spending_file, trader.settings.agents)
        self._jobs: dict[int, _Job] = {}  # By signal.
        self._not_before: dict[int, datetime] = {}
        self._problem: str | None = None
        self._is_known = False  # The service heard that this program started.
        self._is_silent = False

    def run(self, stop: threading.Event) -> None:
        """Until `stop` is set, or until you or the operating system stop the program. Any other end is a problem that
        the service must show you, so then it does not say that it was stopped."""
        try:
            while not stop.is_set():
                self._look()
                is_busy = self._jobs or not self._is_known
                rest(stop, self._trader.clock, LOOK_WHEN_BUSY_SECONDS if is_busy else LOOK_EVERY_SECONDS,
                     AFTER_SLEEP_SECONDS)
        except (KeyboardInterrupt, SystemExit):
            self._leave("The program was stopped", on_purpose=True)
            raise
        except Exception as error:
            log.error("The agents stop because of an error: %s", trace(error))
            reason = str(error) if isinstance(error, AgentError) else type(error).__name__
            self._problem = f"The program ended because of an error: {reason}"[:PROBLEM_LENGTH]
            self._leave("The program ended because of an error", on_purpose=False)
            raise
        self._leave("The program was stopped", on_purpose=True)

    def _look(self) -> None:
        try:
            self.turn()
        except ServiceUnavailable as error:
            if not self._is_silent:  # Once is enough for the log.
                log.warning("%s. Trying again every minute", error)
            self._is_silent = True
        else:
            if self._is_silent:
                log.info("The service answers again")
            self._is_silent = False

    def turn(self) -> None:
        """Hand in what is ready, show a sign of life, and start new reviews."""
        for number in [number for number, job in self._jobs.items() if job.is_over]:
            self._close(self._jobs.pop(number))
        self._sign_of_life(started=not self._is_known)
        self._is_known = True
        now, waiting = self._trader.clock(), self._trader.service.waiting()
        for signal in waiting:
            if len(self._jobs) >= MOST_AT_ONCE:
                return
            if signal.signal_id not in self._jobs and self._not_before.get(signal.signal_id, now) <= now:
                self._start(signal)

    def _start(self, signal: WaitingSignal) -> None:
        job = self._jobs[signal.signal_id] = _Job(signal)
        threading.Thread(target=self._review, args=(job,), name=f"review-{signal.signal_id}", daemon=True).start()

    def _review(self, job: _Job) -> None:
        def started(run_id: int) -> None:
            job.run_id = run_id
            log.info("Signal %d: the review starts", number)
        number = job.signal.signal_id
        try:
            folder = new_folder(self._trader.settings.logs, "review", self._trader.clock())
            with kept_awake():
                _, job.result = review_run(self._trader, number, f"review:{number}", folder, save=True, started=started)
        except Exception as error:  # Looked at in _close, in the main thread. The other reviews go on.
            job.error = error
        finally:
            job.is_over = True

    def _close(self, job: _Job) -> None:
        number, error = job.signal.signal_id, job.error
        if job.result and job.result.review:
            self._problem = None
            log.info("Signal %d is reviewed: %s", number, job.result.review.verdict)
            self._confirm(job.signal)
        elif isinstance(error, MonthUsedUp) or (isinstance(error, ServiceRefused) and error.code in NO_MORE_TRIES):
            log.warning("Signal %d gets no further try. %s", number, error)
            self._confirm(job.signal)
        else:
            self._not_before[number] = self._trader.clock() + TRY_AGAIN
            if error and not isinstance(error, AgentError):
                log.error("Signal %d: %s", number, trace(error))
            elif isinstance(error, AgentError) and not isinstance(error, ServiceRefused | ServiceUnavailable):
                # Every review would fail for this reason, so you must hear of it.
                self._problem = str(error)[:PROBLEM_LENGTH]
            unexpected = error if isinstance(error, AgentError) else type(error).__name__
            reason = job.result.error if job.result else unexpected
            log.warning("Signal %d is not reviewed yet. %s. Next try in 10 minutes, while your email waits", number,
                        reason)

    def _confirm(self, signal: WaitingSignal) -> None:
        self._not_before.pop(signal.signal_id, None)
        self._trader.service.confirm(signal.event_id)

    def _sign_of_life(self, started: bool = False, stopped: bool = False) -> None:
        self._trader.service.sign_of_life(SignOfLife(
            spent_usd=self._month.spent(self._trader.clock()), problem=self._problem, started=started, stopped=stopped,
            running=_numbers(self._jobs.values())))

    def _leave(self, why: str, on_purpose: bool) -> None:
        """Tell the service. Reviews that are cut off here start again next time. What they used is not known, so only
        the most that they may cost is reported."""
        cut_off = RunResult(status="failed", error=why, cost_usd=self._trader.settings.agents.review_budget_usd)
        try:
            for run_id in _numbers(self._jobs.values()):
                self._trader.service.finish_run(run_id, cut_off, tries=1)
            self._sign_of_life(stopped=on_purpose)
        except AgentError as error:
            log.warning("Stopped without telling the service: %s", error)


def _numbers(jobs: Iterable[_Job]) -> list[int]:
    return [job.run_id for job in jobs if job.run_id is not None and not job.is_over]
