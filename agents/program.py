"""What the daily work of both agents has in common: look for work every minute, do it in threads, and tell the service
that the program is alive."""
import logging
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta

from agents import AgentError
from agents.budget import Month
from agents.service import Service, ServiceRefused, ServiceUnavailable, StartedRun
from agents.settings import Settings
from quant_service.advice import AlreadyDone, BudgetUsedUp, TriedEnough
from quant_service.advice.programs import SignOfLife
from quant_service.advice.runs import RunResult
from quant_service.errors import trace
from quant_service.jobs.awake import kept_awake, rest

TRY_AGAIN = timedelta(minutes=10)
LOOK_EVERY_SECONDS, LOOK_WHEN_BUSY_SECONDS = 60, 10
AFTER_SLEEP_SECONDS = 60  # Wi-Fi needs a moment to come back.
NO_MORE_TRIES = {AlreadyDone.code, BudgetUsedUp.code, TriedEnough.code}
PROBLEM_LENGTH = 500  # Characters
SECONDS_TO_LEAVE = 20
log = logging.getLogger(__name__)


@dataclass
class Job[Work, Result]:
    """One run in a thread of its own."""
    work: Work
    run: StartedRun | None = None
    result: Result | None = None
    error: Exception | None = None
    is_over: bool = False

    @property
    def run_id(self) -> int | None:
        return self.run and self.run.id


class Program[Work, Result](ABC):
    """One agent. `turn` is its work: hand in what is ready and start what is due."""
    name: str  # For the log.

    def __init__(self, service: Service, settings: Settings, clock: Callable[[], datetime]):
        self._service, self._clock = service, clock
        self._month = Month(settings.spending_file, settings.agents)
        self._jobs: dict[int, Job[Work, Result]] = {}  # By the number of what it works on.
        self._not_before: dict[int, datetime] = {}
        self._problem: str | None = None
        self._is_known = False  # The service heard that this program started.
        self._is_silent = False

    @abstractmethod
    def turn(self) -> None:
        """Called every minute."""

    @abstractmethod
    def _do(self, job: Job[Work, Result]) -> Result:
        """The run itself, in its own thread. It saves the started run in `job`."""

    def _start(self, number: int, work: Work) -> None:
        job = self._jobs[number] = Job(work)
        threading.Thread(target=self._run_job, args=(job,), name=f"{self.name}-{number}", daemon=True).start()

    def _run_job(self, job: Job[Work, Result]) -> None:
        try:
            with kept_awake():
                job.result = self._do(job)
        except Exception as error:  # Looked at by `turn`, in the main thread of this agent. Other runs go on.
            job.error = error
        finally:
            job.is_over = True

    def _finished(self) -> Iterator[Job[Work, Result]]:
        for number in [number for number, job in self._jobs.items() if job.is_over]:
            yield self._jobs.pop(number)

    def run(self, stop: threading.Event) -> None:
        """Until `stop` is set, or until you or the operating system stop the program. Any other end is a problem that
        the service must show you, so then it does not say that it was stopped."""
        try:
            while not stop.is_set():
                self._look()
                is_busy = self._jobs or not self._is_known
                rest(stop, self._clock, LOOK_WHEN_BUSY_SECONDS if is_busy else LOOK_EVERY_SECONDS, AFTER_SLEEP_SECONDS)
        except (KeyboardInterrupt, SystemExit):
            self._leave("The program was stopped", on_purpose=True)
            raise
        except Exception as error:
            log.error("The agents stop because of an error: %s", trace(error))
            self._problem = f"The program ended because of an error: {reason_of(error)}"[:PROBLEM_LENGTH]
            self._leave("The program ended because of an error", on_purpose=False)
            raise
        self._leave("The program was stopped", on_purpose=True)

    def _look(self) -> None:
        try:
            self.turn()
        except ServiceUnavailable as error:
            if not self._is_silent:  # Once is enough for the log.
                log.warning("%s: %s. Trying again every minute", self.name, error)
            self._is_silent = True
        else:
            if self._is_silent:
                log.info("%s: the service answers again", self.name)
            self._is_silent = False

    def _show_life(self) -> None:
        self._sign_of_life(started=not self._is_known)
        self._is_known = True

    def _later(self, number: int, what: str, error: Exception | None) -> None:
        """This work failed and is tried again. A problem that every run would have is shown to you."""
        self._not_before[number] = self._clock() + TRY_AGAIN
        if error and not isinstance(error, AgentError):
            log.error("%s: %s", what, trace(error))
        elif isinstance(error, AgentError) and not isinstance(error, ServiceRefused | ServiceUnavailable):
            self._problem = str(error)[:PROBLEM_LENGTH]

    def _sign_of_life(self, started: bool = False, stopped: bool = False) -> None:
        self._service.sign_of_life(SignOfLife(
            spent_usd=self._month.spent(self._clock()), problem=self._problem, started=started, stopped=stopped,
            running=[run.id for run in _open_runs(self._jobs.values())]))

    def _leave(self, why: str, on_purpose: bool) -> None:
        """Tell the service. Runs that are cut off here start again next time. What they used is not known, so only
        the most that they may cost is reported."""
        try:
            for run in _open_runs(self._jobs.values()):
                result = RunResult(status="failed", error=why, cost_usd=run.most_usd)
                with suppress(ServiceRefused):  # It was handed in at this very moment.
                    self._service.finish_run(run.id, result, tries=1)
            self._sign_of_life(stopped=on_purpose)
        except AgentError as error:
            log.warning("Stopped without telling the service: %s", error)


def reason_of(error: Exception | None) -> str:
    return str(error) if isinstance(error, AgentError) else type(error).__name__


def _open_runs(jobs: Iterable[Job]) -> list[StartedRun]:
    return [job.run for job in jobs if job.run is not None and not job.is_over]


def run_together(programs: Sequence[Program], stop: threading.Event) -> None:
    """The first one runs here, the others in threads. If one ends, all end, so that the operating system can start the
    whole program again."""
    problems: list[Exception] = []

    def beside(program: Program) -> None:
        try:
            program.run(stop)
        except Exception as error:  # Raised again below, in the main thread.
            problems.append(error)
        finally:
            stop.set()
    threads = [threading.Thread(target=beside, args=(program,), name=type(program).__name__, daemon=True)
               for program in programs[1:]]
    for thread in threads:
        thread.start()
    try:
        programs[0].run(stop)
    finally:
        stop.set()
        for thread in threads:
            thread.join(timeout=SECONDS_TO_LEAVE)
    if problems:
        raise problems[0]
