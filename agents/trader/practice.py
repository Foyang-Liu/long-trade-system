"""Reviews the newest signals of the practice copy, and shows the emails that you would get about them.

The reviews go into files: practice signals are mostly too old to save one.
"""
from collections.abc import Iterator
from pathlib import Path

from agents import AgentError
from agents.run_log import new_folder
from agents.trader.record import Trader, review_run
from quant_service.advice.reviews import Review

NEW_COPY = "uv run quant practice strategies/us-trend-12m.yaml"


def practise(trader: Trader, count: int) -> Iterator[Path]:
    """Gives the file of each review as soon as it is ready, and at the end the files with the emails."""
    if not trader.service.is_practice():
        raise AgentError("This is your real service, not the practice copy. Start the copy with: "
                         "uv run quant --practice serve")
    numbers = trader.service.signals()[:count]
    if not numbers:
        raise AgentError(f"The practice copy has no signals. Make a new one with: {NEW_COPY}")
    started = trader.clock()
    folder = new_folder(trader.settings.logs, "practice", started)
    reviews: dict[int, Review | None] = {}
    for number in numbers:
        # The time makes the key new, so that you can practise again with the same signals.
        path, result = review_run(trader, number, f"practice:{number}-{int(started.timestamp())}", folder, save=False)
        reviews[number] = result.review
        yield path
    yield from trader.service.practice_emails(reviews)
