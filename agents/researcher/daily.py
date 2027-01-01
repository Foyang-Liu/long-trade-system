"""The Researcher in `agents run`. The service opens a round once a month and says when a training run is ready. Between
these events there is nothing to do."""
import logging

from agents.budget import MonthUsedUp
from agents.program import NO_MORE_TRIES, Job, Program, reason_of
from agents.researcher.record import Researcher, Result, research_run
from agents.researcher.service import WaitingResearch
from agents.run_log import new_folder
from agents.service import ServiceRefused, StartedRun
from quant_service.advice import RoundOver
from quant_service.advice.research import REASON_LENGTH, RoundEnd

log = logging.getLogger(__name__)


class Rounds(Program[WaitingResearch, Result]):
    """Its jobs are kept by event. There is never more than one."""
    name = "Researcher"

    def __init__(self, researcher: Researcher):
        super().__init__(researcher.service, researcher.settings, researcher.clock)
        self._researcher = researcher

    def turn(self) -> None:
        for job in self._finished():
            self._close(job)
        self._show_life()
        if self._jobs:
            return
        work, now = self._researcher.service.research(), self._researcher.clock()
        if work and self._not_before.get(work.event_id, now) <= now:
            self._start(work.event_id, work)

    def _do(self, job: Job[WaitingResearch, Result]) -> Result:
        def started(run: StartedRun) -> None:
            job.run = run
            log.info("Research round %d: a run starts", job.work.round_id)
        folder = new_folder(self._researcher.settings.logs, "research", self._researcher.clock())
        return research_run(self._researcher, job.work, folder, started)

    def _close(self, job: Job[WaitingResearch, Result]) -> None:
        work, error, service = job.work, job.error, self._researcher.service
        if job.result and not job.result.error:
            self._problem = None
            log.info("Research round %d: %s", work.round_id, job.result.outcome)
            service.confirm_up_to(work.event_id)
        elif isinstance(error, ServiceRefused) and error.code == RoundOver.code:
            log.info("Research round %d ended during a run", work.round_id)
        elif isinstance(error, MonthUsedUp) or (isinstance(error, ServiceRefused) and error.code in NO_MORE_TRIES):
            log.warning("Research round %d ends early. %s", work.round_id, error)
            end_early(self._researcher, work, error)
        else:
            self._later(work.event_id, f"Research round {work.round_id}", error)
            log.warning("Research round %d: a run failed. %s. Next try in 10 minutes", work.round_id,
                        job.result.error if job.result else reason_of(error))


def end_early(researcher: Researcher, work: WaitingResearch, why: Exception) -> None:
    """You get the report of what was done until now."""
    try:
        researcher.service.finish_round(work.round_id, RoundEnd(unfinished_because=str(why)[:REASON_LENGTH]))
    except ServiceRefused as error:
        if error.code != RoundOver.code:
            raise
