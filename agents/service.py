"""Calls the service's API with an agent's key. This is the agents' only way to the service."""
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import httpx

from agents import AgentError
from quant_service.advice.programs import SignOfLife
from quant_service.advice.reviews import Review
from quant_service.advice.runs import NewRun, RunResult
from quant_service.notifier.events import EventType
from quant_service.rules.engine import Side

TRIES, SECONDS_BETWEEN = 6, 20  # To hand in finished work. A restart of the service takes less than this.


class ServiceUnavailable(AgentError):
    """It does not answer, or not properly. Later it may."""


class ServiceRefused(AgentError):
    """The service answered no. `code` is the one from its answer, such as BUDGET_USED_UP."""

    def __init__(self, code: str, message: str):
        super().__init__(f"The service refused: {message}")
        self.code = code


@dataclass(frozen=True)
class WaitingSignal:
    event_id: int
    signal_id: int
    is_sale: bool


@dataclass(frozen=True)
class StartedRun:
    id: int
    most_usd: float  # What it may cost.


class Service:
    def __init__(self, client: httpx.Client, sleep: Callable[[float], None] = time.sleep):
        """`client` knows the address and sends the key."""
        self._client, self._sleep = client, sleep

    def is_practice(self) -> bool:
        return self._call("GET", "/v1/health").get("is_practice", False)

    def signals(self) -> list[int]:
        """The numbers of the signals that the Trader was told about, newest first."""
        return list(dict.fromkeys(signal.signal_id for signal in self._events()))

    def waiting(self) -> list[WaitingSignal]:
        """The signals that still need a review. Sales first, then the oldest."""
        return sorted(self._events(status="pending"), key=lambda signal: (not signal.is_sale, signal.event_id))

    def confirm(self, event_id: int) -> None:
        """The Trader is done with it. Your email does not wait for it any longer."""
        self._call("POST", f"/v1/events/{event_id}/confirm")

    def briefing(self, signal_id: int) -> dict:
        return self._call("GET", f"/v1/signals/{signal_id}/briefing")

    def stock(self, instrument_id: int, as_of: date) -> dict:
        return self._call("GET", f"/v1/instruments/{instrument_id}/summary", params={"as_of": as_of.isoformat()})

    def start_run(self, key: str, model: str, prompt_version: str, by_hand: bool = False,
                  round_id: int | None = None) -> StartedRun:
        run = NewRun(key=key, model=model, prompt_version=prompt_version, by_hand=by_hand, round_id=round_id)
        started = self._call("POST", "/v1/agent-runs", json=run.model_dump(mode="json"))
        return StartedRun(started["id"], started["cost_usd"])

    def save_review(self, signal_id: int, review: Review) -> None:
        self._hand_in(f"/v1/signals/{signal_id}/review", review.model_dump(mode="json"))

    def finish_run(self, run_id: int, result: RunResult, tries: int = TRIES) -> None:
        self._hand_in(f"/v1/agent-runs/{run_id}/finish", result.model_dump(mode="json"), tries)

    def sign_of_life(self, sign: SignOfLife) -> None:
        self._call("POST", "/v1/agent-program", json=sign.model_dump(mode="json"))

    def practice_emails(self, reviews: Mapping[int, Review | None]) -> list[Path]:
        """The files with the emails that you would get."""
        content = {number: review and review.model_dump(mode="json") for number, review in reviews.items()}
        return [Path(path) for path in self._call("POST", "/v1/practice/email", json=content)["paths"]]

    def _events(self, **params: str) -> list[WaitingSignal]:
        events = self._call("GET", "/v1/events", params=params)
        return [WaitingSignal(event["id"], event["payload"]["signal_id"], event["payload"].get("action") == Side.SELL)
                for event in events if event["type"] == EventType.SIGNAL_CREATED]

    def _hand_in(self, path: str, content: dict, tries: int = TRIES) -> None:
        """This was paid for, so a restart of the service must not lose it."""
        for tries_left in reversed(range(tries)):
            try:
                self._call("POST", path, json=content)
                return
            except ServiceUnavailable:
                if not tries_left:
                    raise
                self._sleep(SECONDS_BETWEEN)

    def _call(self, method: str, path: str, **content):
        try:
            answer = self._client.request(method, path, **content)
        except httpx.HTTPError as error:
            raise ServiceUnavailable(
                f"The service does not answer at {self._client.base_url} ({type(error).__name__}). Start it with: "
                "deploy/mac.sh start. Or the practice copy with: uv run quant --practice serve") from None
        if answer.is_success:
            return answer.json()
        if answer.status_code == 401:  # A restart of the service corrects it, so this is no reason to stop.
            raise ServiceUnavailable("The service does not accept this key from .env.agents. Run: uv run quant keys. "
                                     "Then restart the service: deploy/mac.sh start")
        try:
            problem = answer.json()["error"]
        except (ValueError, KeyError, TypeError):
            message = f"The service had a problem (HTTP {answer.status_code}). See its own log"
            raise ServiceUnavailable(message) from None
        raise ServiceRefused(problem["code"], problem["message"])
