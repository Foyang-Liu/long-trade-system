"""What the service offers to the Researcher."""
from dataclasses import dataclass

from agents.service import Service
from quant_service.advice.research import NewNote, RoundEnd
from quant_service.notifier.events import FOR_RESEARCHER


@dataclass(frozen=True)
class WaitingResearch:
    event_id: int
    round_id: int


class ResearchService(Service):
    def research(self) -> WaitingResearch | None:
        """What to work on: the newest event of the open round."""
        events = [event for event in self._call("GET", "/v1/events", params={"status": "pending"})
                  if event["type"] in FOR_RESEARCHER]
        if not events:
            return None
        newest = max(events, key=lambda event: event["id"])
        return WaitingResearch(newest["id"], newest["payload"]["round_id"])

    def confirm_up_to(self, event_id: int) -> None:
        """The briefing holds everything that happened before, so older events need no run of their own."""
        for event in self._call("GET", "/v1/events", params={"status": "pending"}):
            if event["id"] <= event_id:
                self.confirm(event["id"])

    def research_briefing(self) -> dict:
        return self._call("GET", "/v1/research/briefing")

    def save_note(self, note: NewNote) -> dict:
        return self._call("POST", "/v1/research/notes", json=note.model_dump(mode="json"))

    def check_rule(self, rule: str) -> dict:
        return self._call("POST", "/v1/strategies/validate", json={"rule": rule})

    def save_rule(self, rule: str) -> dict:
        """The version. The same rule again gives the same version."""
        return self._call("POST", "/v1/strategies", json={"rule": rule})

    def train(self, version_id: int) -> None:
        self._call("POST", f"/v1/versions/{version_id}/experiments")

    def submit(self, version_id: int) -> None:
        self._call("POST", f"/v1/versions/{version_id}/submit")

    def experiment(self, experiment_id: int) -> dict:
        return self._call("GET", f"/v1/experiments/{experiment_id}")

    def finish_round(self, round_id: int, end: RoundEnd) -> None:
        self._hand_in(f"/v1/research/rounds/{round_id}/finish", end.model_dump(mode="json"))

    def open_practice_round(self) -> int:
        return self._call("POST", "/v1/practice/round")["id"]
