"""What the Researcher can do. The service checks every limit itself, so a mistake here cannot get around one."""
import json
from dataclasses import dataclass, field

from pydantic import ValidationError

from agents.researcher.service import ResearchService
from agents.runner import Answer
from agents.schemas import or_nothing, schema, web_tools
from agents.service import ServiceRefused
from agents.web_pages import same_page
from quant_service.advice import RoundOver
from quant_service.advice.research import MOST_SOURCES, NOTE_LENGTH, REPORT_LENGTH, NewNote, NoteKind, RoundEnd

MOST_SEARCHES, MOST_PAGES, PAGE_TOKENS = 5, 3, 5_000
# Research is often a PDF. Anthropic gives it whole, whatever PAGE_TOKENS says, and a typical one has this many tokens.
# See https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-fetch-tool
PDF_TOKENS = 125_000
WEB = web_tools(MOST_SEARCHES, MOST_PAGES, PAGE_TOKENS)
TRAIN, SUBMIT, FINISH = "train_rule", "submit_rule", "finish_round"
ENDS_RUN = "This ends the run."


def definitions(web: list[dict]) -> list[dict]:
    """The tools, as Claude sees them. `web` is empty if the round has too little money left for it."""
    text, number = {"type": "string"}, {"type": "integer"}
    rule = {**text, "description": "The whole rule as YAML, like the example in the briefing"}
    return [
        *web,
        {"name": "save_idea", "strict": True,
         "description": "Write down an idea and why it should work, before you see any result. Needed for every new "
                        "strategy. First open at least one page with research about it.",
         "input_schema": schema(
             text={**text, "description": f"The idea and its reason. At most {NOTE_LENGTH} characters"},
             sources={"type": "array", "items": text,
                      "description": f"The https links of pages that you opened, 1 to {MOST_SOURCES}"})},
        {"name": "check_rule", "strict": True, "description": "Check a rule without saving it.",
         "input_schema": schema(rule=rule)},
        {"name": TRAIN, "strict": True,
         "description": "Save the rule as a draft and train it in the background. The same strategy name as before "
                        f"makes the next version of it. {ENDS_RUN}",
         "input_schema": schema(rule=rule)},
        {"name": "get_experiment", "strict": True,
         "description": "Read the result of an earlier training run: its checks, each variation, and each test period.",
         "input_schema": schema(experiment_id={**number, "description": "From the briefing"})},
        {"name": SUBMIT, "strict": True,
         "description": "Start the final test on the reserved years. It cannot be undone. Only for a rule of yours "
                        f"whose newest training passed every check. {ENDS_RUN}",
         "input_schema": schema(version_id={**number, "description": "From the briefing"})},
        {"name": "save_note", "strict": True, "description": "Keep something for later rounds.",
         "input_schema": schema(
             kind={**text, "enum": [NoteKind.LESSON, NoteKind.FACTOR_WISH]},
             text={**text, "description": f"At most {NOTE_LENGTH} characters"},
             version_id=or_nothing({**number, "description": "The version that it is about, or null"}))},
        {"name": FINISH, "strict": True,
         "description": "Hand in the report for the investor. This ends the whole round, so save your lessons first.",
         "input_schema": schema(
             report={**text, "description": f"3 to 6 plain sentences. At most {REPORT_LENGTH} characters"})},
    ]


class _NotANumber(Exception):
    """Claude gave something else."""


def _number(given: dict, name: str) -> int:
    try:
        return int(given.get(name))
    except (TypeError, ValueError):
        raise _NotANumber(name) from None


@dataclass
class ResearchTools:
    """The tools of one run. `outcome` says how it ended, and is empty until then."""
    round_id: int
    service: ResearchService
    web: list[dict]
    outcome: str = ""
    _opened: set[str] = field(default_factory=set)

    final, saving = (TRAIN, SUBMIT, FINISH), ("save_idea", "check_rule", "save_note")
    page_tokens = PDF_TOKENS

    def __post_init__(self) -> None:
        self.definitions = definitions(self.web)

    def use(self, name: str, given: dict) -> Answer:
        known = {"save_idea": self._save_idea, "check_rule": self._check_rule, TRAIN: self._train,
                 "get_experiment": self._experiment, SUBMIT: self._submit, "save_note": self._save_note,
                 FINISH: self._finish}
        if name not in known:
            return Answer(f"There is no tool {name}", is_error=True)
        try:
            return known[name](given)
        except ServiceRefused as error:
            is_over = error.code == RoundOver.code
            return Answer(str(error), is_error=True, failed="The round ended during this run" if is_over else None)
        except ValidationError as error:
            problems = [f"{'.'.join(map(str, e['loc'])) or 'input'}: {e['msg']}" for e in error.errors()]
            return Answer(f"Not accepted: {'; '.join(problems)}", is_error=True)
        except _NotANumber:
            return Answer("Use a number from the briefing", is_error=True)

    def page_opened(self, text: str, *addresses: str) -> None:
        self._opened |= {same_page(address) for address in addresses if address}

    def _save_idea(self, given: dict) -> Answer:
        if not self.web:
            return Answer("Too little of the round's money is left to look for research, so no new idea can be started. "
                          "Go on with the rules that you have, or finish the round", is_error=True)
        note = NewNote(kind=NoteKind.IDEA, text=given.get("text"), sources=given.get("sources") or [])
        unknown = [link for link in note.sources if same_page(link) not in self._opened]
        if unknown:
            return Answer(f"You did not open {', '.join(unknown)} in this run. Open it, or leave it out", is_error=True)
        self.service.save_note(note)
        return Answer("Saved")

    def _save_note(self, given: dict) -> Answer:
        self.service.save_note(NewNote(kind=given.get("kind"), text=given.get("text"),
                                       version_id=given.get("version_id")))
        return Answer("Saved")

    def _check_rule(self, given: dict) -> Answer:
        self.service.check_rule(str(given.get("rule")))
        return Answer("The rule fits the format and the limits")

    def _train(self, given: dict) -> Answer:
        version = self.service.save_rule(str(given.get("rule")))
        self.service.train(version["id"])
        return self._ended(f"training of {version['strategy_id']} version {version['version']} started")

    def _experiment(self, given: dict) -> Answer:
        return Answer(json.dumps(self.service.experiment(_number(given, "experiment_id"))))

    def _submit(self, given: dict) -> Answer:
        version_id = _number(given, "version_id")
        self.service.submit(version_id)
        return self._ended(f"final test of version number {version_id} started")

    def _finish(self, given: dict) -> Answer:
        self.service.finish_round(self.round_id, RoundEnd(report=given.get("report")))
        return self._ended("the round is finished")

    def _ended(self, outcome: str) -> Answer:
        self.outcome = outcome
        return Answer("Done", ends_run=True)
