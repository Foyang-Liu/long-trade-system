"""One research round on the practice copy, from the idea to the report, while you watch."""
import time
from collections.abc import Callable, Iterator
from datetime import timedelta

from agents import AgentError
from agents.budget import MonthUsedUp
from agents.program import NO_MORE_TRIES
from agents.researcher.daily import end_early
from agents.researcher.record import Researcher, research_run
from agents.run_log import new_folder
from agents.service import ServiceRefused
from quant_service.advice import RoundOver

LOOK_EVERY_SECONDS = 2
MOST_FAILURES = 3  # In a row
LONGEST_TRAINING = timedelta(minutes=30)  # On the free sample it takes less than a minute.


def practise_round(researcher: Researcher, sleep: Callable[[float], None] = time.sleep) -> Iterator[str]:
    """Gives a line for every step."""
    service, clock = researcher.service, researcher.clock
    if not service.is_practice():
        raise AgentError("This is your real service, not the practice copy. Start the copy with: "
                         "uv run quant --practice serve")
    round_id, folder = service.open_practice_round(), new_folder(researcher.settings.logs, "research", clock())
    waiting_since, failures = clock(), 0
    while (current := service.research_briefing()["round"]) and current["id"] == round_id:
        work = service.research()
        if work is None:
            if clock() - waiting_since > LONGEST_TRAINING:
                raise AgentError("The training does not end. Look at the window with: uv run quant --practice serve")
            sleep(LOOK_EVERY_SECONDS)
            continue
        try:
            result = research_run(researcher, work, folder)
        except (MonthUsedUp, ServiceRefused) as error:
            if isinstance(error, ServiceRefused) and error.code not in {*NO_MORE_TRIES, RoundOver.code}:
                raise
            end_early(researcher, work, error)
            yield f"The round ends early. {error}"
            continue
        waiting_since = clock()
        if result.error is None:
            failures = 0
            service.confirm_up_to(work.event_id)
            yield result.outcome[:1].upper() + result.outcome[1:]
            continue
        failures += 1
        yield f"This run failed. {result.error}"
        if failures == MOST_FAILURES:
            end_early(researcher, work, AgentError(f"{MOST_FAILURES} runs in a row failed. {result.error}"))
