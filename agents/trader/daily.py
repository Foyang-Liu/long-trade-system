"""`agents run`: all day, it reviews every new signal, so that your email about it has the Trader's advice.

It may be stopped at any moment. A signal waits at the service until its review is done, and the service never lets the
same review be done twice.
"""
import logging

from agents.budget import MonthUsedUp
from agents.program import NO_MORE_TRIES, Job, Program, reason_of
from agents.run_log import new_folder
from agents.service import ServiceRefused, StartedRun, WaitingSignal
from agents.trader.record import Trader, review_run
from agents.trader.review import Result

MOST_AT_ONCE = 3
log = logging.getLogger(__name__)


class Daily(Program[WaitingSignal, Result]):
    """Its jobs are kept by signal."""
    name = "Trader"

    def __init__(self, trader: Trader):
        super().__init__(trader.service, trader.settings, trader.clock)
        self._trader = trader

    def turn(self) -> None:
        """Hand in what is ready, show a sign of life, and start new reviews."""
        for job in self._finished():
            self._close(job)
        self._show_life()
        now, waiting = self._trader.clock(), self._trader.service.waiting()
        for signal in waiting:
            if len(self._jobs) >= MOST_AT_ONCE:
                return
            if signal.signal_id not in self._jobs and self._not_before.get(signal.signal_id, now) <= now:
                self._start(signal.signal_id, signal)

    def _do(self, job: Job[WaitingSignal, Result]) -> Result:
        def started(run: StartedRun) -> None:
            job.run = run
            log.info("Signal %d: the review starts", number)
        number = job.work.signal_id
        folder = new_folder(self._trader.settings.logs, "review", self._trader.clock())
        _, result = review_run(self._trader, number, f"review:{number}", folder, save=True, started=started)
        return result

    def _close(self, job: Job[WaitingSignal, Result]) -> None:
        number, error = job.work.signal_id, job.error
        if job.result and job.result.review:
            self._problem = None
            log.info("Signal %d is reviewed: %s", number, job.result.review.verdict)
            self._confirm(job.work)
        elif isinstance(error, MonthUsedUp) or (isinstance(error, ServiceRefused) and error.code in NO_MORE_TRIES):
            log.warning("Signal %d gets no further try. %s", number, error)
            self._confirm(job.work)
        else:
            self._later(number, f"Signal {number}", error)
            log.warning("Signal %d is not reviewed yet. %s. Next try in 10 minutes, while your email waits", number,
                        job.result.error if job.result else reason_of(error))

    def _confirm(self, signal: WaitingSignal) -> None:
        self._not_before.pop(signal.signal_id, None)
        self._trader.service.confirm(signal.event_id)
