"""One run: talks to Claude, runs the tools it asks for, and enforces the limits. It knows nothing about trading."""
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

import anthropic
import httpx2
from anthropic.types.beta import BetaMessage

from agents import AgentError
from agents.budget import NextRequest, Spending
from agents.run_log import RunLog
from quant_service.config import AgentSettings

MOST_STEPS = 25          # Requests to Claude.
MOST_OUTPUT = 16_000     # Tokens in one answer, with its thinking.
# Tokens. From here on, only the tools that save or hand in something work: Haiku costs five times as much above 100,000.
ENOUGH_READ = 70_000
LONGEST_REQUEST = 240    # Seconds
SPARE_SECONDS = 60       # A run ends this long before the service would call it lost.
TRIES = 3                # For one request.
SECONDS_BEFORE_RETRY = 2
NEVER_SENT = (httpx2.ConnectError, httpx2.ConnectTimeout, httpx2.PoolTimeout)
PASSING = (408, 409, 429)  # HTTP answers that can be different a moment later, apart from those from 500 on.
STOPPED = {"refusal": "Claude declined to answer", "max_tokens": "One answer was too long",
           "schema_enforcement_failed": "The answer had the wrong shape twice"}
# Lets us take a tool away in the middle of a conversation. The list of tools itself must never change, or Claude's
# earlier thinking becomes invalid.
# See https://platform.claude.com/docs/en/build-with-claude/mid-conversation-system-messages
TAKE_TOOLS_AWAY = "mid-conversation-tool-changes-2026-07-01"


@dataclass(frozen=True)
class Answer:
    """What a tool gives back to Claude."""
    text: str
    is_error: bool = False
    ends_run: bool = False
    failed: str | None = None  # Why the run cannot succeed any more.


class Tools(Protocol):
    definitions: list[dict]  # The tools with `max_uses` are web tools, which run at Anthropic.
    final: tuple[str, ...]  # The names of the tools that hand in a result.
    saving: tuple[str, ...]  # Those with a short answer that prepare the result. They work after enough was read too.

    page_tokens: int  # What is set aside for one web page.

    def use(self, name: str, given: dict) -> Answer: ...

    def page_opened(self, text: str, *addresses: str) -> None:
        """Claude read this web page. Search results that it did not open do not count. `text` is empty if the page is
        a PDF."""


class RunFailed(Exception):
    """This run cannot go on, but the next one may work."""


@dataclass(frozen=True)
class Claude:
    """How to reach Claude, and the limits of one run."""
    client: anthropic.Anthropic
    settings: AgentSettings
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep


@dataclass(frozen=True)
class Assignment:
    """What Claude has to do, and with which tools."""
    instructions: str
    task: str
    tools: Tools


def connect(key: str) -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=key)


def run(claude: Claude, assignment: Assignment, spending: Spending, log: RunLog) -> str | None:
    """Returns why it failed, or None if the result was handed in. Raises AgentError if other runs would fail as well.

    `spending` is filled in while the run goes on, so it is right even if the program is stopped.
    """
    log.write("start", {"model": claude.settings.model, "effort": claude.settings.effort,
                        "instructions": assignment.instructions, "tools": assignment.tools.definitions,
                        "task": assignment.task})
    try:
        _Run(claude, assignment, spending, log).work()
    except (RunFailed, AgentError) as error:
        log.write("end", str(error))
        if isinstance(error, AgentError):
            raise
        return str(error)
    log.write("end", "done")
    return None


class _Run:
    def __init__(self, claude: Claude, assignment: Assignment, spending: Spending, log: RunLog):
        self._claude, self._assignment, self._spending, self._log = claude, assignment, spending, log
        self._client, self._settings, self._tools = claude.client, claude.settings, assignment.tools
        self._deadline = claude.clock() + claude.settings.run_minutes * 60 - SPARE_SECONDS
        self._web = WebLimits(self._tools.definitions, self._tools.page_tokens)
        self._final = " or ".join(self._tools.final)
        self._waiting: dict[str, str] = {}  # Pages that were asked for: number of the request -> address.

    def work(self) -> None:
        messages: list[dict] = [{"role": "user", "content": self._assignment.task}]
        self._spending.add_text(self._assignment.instructions + str(self._tools.definitions) + self._assignment.task)
        reminded = asked_again = False
        for _ in range(MOST_STEPS):
            message = self._ask(messages)
            if message.stop_reason == "schema_enforcement_failed" and not asked_again:
                # Anthropic would not count them, so the next answer could go over the limit.
                if WebLimits.uses(message):
                    raise RunFailed("The answer had the wrong shape")
                asked_again = True  # The answer is thrown away and asked for once more.
                continue
            if message.stop_reason not in ("tool_use", "pause_turn", "end_turn"):
                raise RunFailed(STOPPED.get(message.stop_reason, f"Claude stopped early ({message.stop_reason})"))
            if message.content:
                messages.append({"role": "assistant", "content": message.content})
            if message.stop_reason == "pause_turn":  # A long web search. Sending it back lets Claude go on.
                continue
            if message.stop_reason == "end_turn":
                if reminded:
                    raise RunFailed("It ended without handing in a result")
                reminded = True
                messages.append({"role": "user", "content": "You have not handed in your result yet. "
                                                            f"Do it now with {self._final}."})
                messages += self._web.take_away()  # Anthropic starts to count from 0 again after a message of ours.
                continue
            results = self._use_tools(message)
            if results is None:
                return
            messages.append({"role": "user", "content": results})  # Nothing else, or a page still loading is lost.
            if self._has_read_enough():
                messages += self._web.take_away()
        raise RunFailed(f"It needed more than {MOST_STEPS} steps")

    def _ask(self, messages: list[dict]) -> BetaMessage:
        """One request. It is tried again here and not in the library, so that each lost try is counted."""
        for tries_left in reversed(range(TRIES)):
            seconds = self._deadline - self._claude.clock()
            if seconds <= 0:
                raise RunFailed(f"It took longer than {self._settings.run_minutes} minutes")
            request = NextRequest(MOST_OUTPUT, **self._web.left())
            if not self._spending.allows(request):
                raise RunFailed("The next step could cost more than the limit of "
                                f"{self._spending.limit_usd:.2f} USD")
            try:
                client = self._client.with_options(timeout=min(seconds, LONGEST_REQUEST), max_retries=0)
                message = client.beta.messages.create(
                    model=self._settings.model, max_tokens=MOST_OUTPUT, system=self._assignment.instructions,
                    tools=self._tools.definitions, messages=messages, thinking={"type": "adaptive"},
                    output_config={"effort": self._settings.effort}, cache_control={"type": "ephemeral"},
                    betas=[TAKE_TOOLS_AWAY])
            except anthropic.APIError as error:
                if _may_have_been_paid(error):
                    self._spending.add_lost(request)
                self._log.write("problem", _reason(error, self._client.api_key))
                _stop_if_lasting(error, self._client.api_key)
                if not tries_left:
                    raise RunFailed(_reason(error, self._client.api_key)) from None
                self._claude.sleep(_wait(error, SECONDS_BEFORE_RETRY * 2 ** (TRIES - 1 - tries_left)))
                continue
            self._spending.add(message.usage)
            self._log.write("claude", message)
            self._web.count(message)
            self._note_pages(message)
            return message
        raise AssertionError("The last try returns or raises")

    def _use_tools(self, message: BetaMessage) -> list[dict] | None:
        """The answers for Claude, or None if the result was handed in."""
        results = []
        for block in message.content:
            if block.type != "tool_use":
                continue
            answer = self._use(block.name, block.input)
            self._log.write("tool", {"name": block.name, "answer": answer.text, "is_error": answer.is_error})
            if answer.failed:
                raise RunFailed(answer.failed)
            if answer.ends_run:
                return None
            # Before the next tool, so that five long texts at once do not slip in.
            self._spending.add_text(answer.text)
            results.append({"type": "tool_result", "tool_use_id": block.id, "content": answer.text,
                            "is_error": answer.is_error})
        return results

    def _use(self, name: str, given: dict) -> Answer:
        if self._has_read_enough() and name not in self._tools.final + self._tools.saving:
            also = f" These still work before that: {', '.join(self._tools.saving)}." if self._tools.saving else ""
            return Answer(f"You have read enough for one run. Hand in your result now with {self._final}.{also} "
                          "Say what you could not check.", is_error=True)
        return self._tools.use(name, given)

    def _has_read_enough(self) -> bool:
        return self._spending.context > ENOUGH_READ

    def _note_pages(self, message: BetaMessage) -> None:
        """The page can arrive in a later answer than the request for it."""
        for block in message.content:
            if block.type == "server_tool_use" and block.name == "web_fetch":
                self._waiting[block.id] = str(block.input.get("url", ""))
            elif block.type == "web_fetch_tool_result" and block.content.type == "web_fetch_result":
                source = block.content.content.source
                self._tools.page_opened(source.data if source.type == "text" else "", block.content.url,
                                        self._waiting.get(block.tool_use_id, ""))


class WebLimits:
    """Knows how often Claude may still use the web tools. Anthropic enforces `max_uses`, but only within one turn.

    A turn goes on while we send only results of tools. So before anything else is sent, the web tools are taken away.
    See https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-search-tool#max-uses
    """

    def __init__(self, definitions: list[dict], page_tokens: int):
        self._most = {tool["name"]: tool["max_uses"] for tool in definitions if "max_uses" in tool}
        self._used = dict.fromkeys(self._most, 0)
        self._page_tokens = page_tokens
        self._loading: set[str] = set()  # Searches and pages that were asked for and have not arrived.
        self._is_gone = False

    @staticmethod
    def uses(message: BetaMessage) -> list[str]:
        """The web tools in this answer, one name for each time."""
        return [block.name for block in message.content if block.type == "server_tool_use"]

    def count(self, message: BetaMessage) -> None:
        for block in message.content:
            if block.type == "server_tool_use" and block.name in self._used:
                self._used[block.name] += 1
                self._loading.add(block.id)
            elif block.type in ("web_search_tool_result", "web_fetch_tool_result"):
                self._loading.discard(block.tool_use_id)

    def take_away(self) -> list[dict]:
        """The message that does it, for the end of the conversation. Empty if they are gone already, or while a page is
        still loading: then its tool must stay for one more answer."""
        if self._is_gone or self._loading or not self._most:
            return []
        self._is_gone = True
        return [{"role": "system", "content": [
            {"type": "tool_removal", "tool": {"type": "tool_reference", "name": name}} for name in self._most]}]

    def left(self) -> dict[str, int]:
        left = {name: 0 if self._is_gone else max(most - self._used[name], 0) for name, most in self._most.items()}
        return {"searches": left.get("web_search", 0), "pages": left.get("web_fetch", 0),
                "page_tokens": self._page_tokens}


def _may_have_been_paid(error: anthropic.APIError) -> bool:
    """A lost connection or a timeout after the request was sent. An HTTP error is an answer, and costs nothing."""
    if isinstance(error, anthropic.APIStatusError):
        return False
    return not isinstance(error.__cause__, NEVER_SENT)


def _stop_if_lasting(error: anthropic.APIError, key: str | None) -> None:
    """Raises AgentError if every other run would fail for the same reason, such as no credit left."""
    if not isinstance(error, anthropic.APIStatusError) or error.status_code >= 500 or error.status_code in PASSING:
        return
    if error.status_code == 401:
        raise AgentError("Anthropic does not accept the ANTHROPIC_API_KEY in .env.agents")
    raise AgentError(f"Anthropic refused the request: {_without_key(error, key)}")


def _reason(error: anthropic.APIError, key: str | None) -> str:
    if isinstance(error, anthropic.APITimeoutError):
        return "Claude took too long to answer"
    if isinstance(error, anthropic.APIConnectionError):
        return "The connection to Claude failed. Is the internet working?"
    if isinstance(error, anthropic.APIStatusError):
        return f"Claude did not accept the request (HTTP {error.status_code})"
    return f"Claude's answer could not be used: {_without_key(error, key)}"


def _without_key(error: anthropic.APIError, key: str | None) -> str:
    return error.message.replace(key, "(key)") if key else error.message


def _wait(error: anthropic.APIError, seconds: float) -> float:
    """As long as Anthropic asks for, within reason."""
    asked = error.response.headers.get("retry-after", "") if isinstance(error, anthropic.APIStatusError) else ""
    return min(float(asked), 60) if asked.isdigit() else seconds
