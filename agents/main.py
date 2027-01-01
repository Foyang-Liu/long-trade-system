"""The `agents` command."""
import argparse
import logging
import signal
import sys
import threading
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import httpx

from agents import AgentError
from agents.budget import PRICES, price_of
from agents.runner import connect
from agents.settings import Settings, load_settings
from quant_service.config import PORT, PRACTICE_PORT
from quant_service.lock import AlreadyRunning, hold

EVERYTHING = ("ANTHROPIC_API_KEY", "TRADER_KEY", "SEC_CONTACT")
FOR_RESEARCH = ("ANTHROPIC_API_KEY", "RESEARCHER_KEY")
REAL_SERVICE = f"http://localhost:{PORT}"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agents", description="AI agents that advise on signals and look for new rules. They never trade")
    commands = parser.add_subparsers(dest="command", required=True)
    daily = commands.add_parser("run", help="all day: review every new signal before it is emailed to you, and do the "
                                              "monthly research round")
    daily.set_defaults(run=_run)
    review = commands.add_parser("review", help="review one signal now, also if it failed before")
    review.add_argument("signal", type=int)
    review.set_defaults(run=_review)
    commands.add_parser("status", help="whether it runs, what waits, and what was spent").set_defaults(run=_status)
    practice = commands.add_parser(
        "practice", help="review the newest practice signals. First start: quant --practice serve")
    practice.add_argument("--count", type=int, default=3, help="how many signals")
    practice.add_argument("--address", default=f"http://localhost:{PRACTICE_PORT}",
                          help="where the practice copy runs")
    practice.set_defaults(run=_practice)
    research = commands.add_parser(
        "practice-round", help="a whole research round on the practice copy. First start: quant --practice serve")
    research.add_argument("--address", default=f"http://localhost:{PRACTICE_PORT}",
                          help="where the practice copy runs")
    research.set_defaults(run=_practice_round)
    cases = commands.add_parser("cases", help="let the real AI review made-up signals with a known right answer")
    cases.add_argument("--model", choices=list(PRICES), help="the one in config.yaml if you leave this out")
    cases.add_argument("--limit", type=float,
                       help="the most one review may cost, in US dollars. The one in config.yaml if you leave this out")
    cases.add_argument("--only", nargs="+", metavar="NAME", help="only these cases")
    cases.set_defaults(run=_cases)
    return parser


def main() -> None:
    args = _parser().parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    try:
        args.run(args)
    except AgentError as error:
        sys.exit(str(error))
    except KeyboardInterrupt:
        sys.exit("Stopped")


def _clock() -> datetime:
    return datetime.now(UTC)


def _client(address: str, key: str) -> httpx.Client:
    return httpx.Client(base_url=address, trust_env=False, timeout=60, headers={"Authorization": f"Bearer {key}"})


def _service(settings: Settings, address: str):
    from agents.service import Service
    return Service(_client(address, settings.trader_key))


def _research_service(settings: Settings, address: str):
    from agents.researcher.service import ResearchService
    return ResearchService(_client(address, settings.researcher_key))


def _trader(address: str):
    from agents.sources.edgar import Edgar
    from agents.trader.record import Trader
    settings = load_settings(Path.cwd(), EVERYTHING)
    price_of(settings.agents.model)
    return Trader(settings, _service(settings, address), connect(settings.anthropic_key), Edgar(settings.sec_contact),
                  _clock)


def _researcher(settings: Settings, address: str):
    from agents.researcher.record import Researcher
    price_of(settings.agents.model)
    return Researcher(settings, _research_service(settings, address), connect(settings.anthropic_key), _clock)


def _run(args: argparse.Namespace) -> None:
    from agents.program import run_together
    from agents.researcher.daily import Rounds
    from agents.trader.daily import Daily
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # It would write a line for every request.
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    # When the operating system stops the program, leave properly, so that the service knows.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    trader = _trader(REAL_SERVICE)
    settings, programs = trader.settings, []
    if settings.agents.review_signals:
        programs.append(Daily(trader))
    else:
        print("The Trader is switched off: review_signals is false in config.yaml", flush=True)
    if not settings.agents.find_rules:
        print("The Researcher is switched off: find_rules is false in config.yaml", flush=True)
    elif not settings.researcher_key:  # The Trader must not stop because a new key is missing.
        print("The Researcher does not run yet: .env.agents has no RESEARCHER_KEY. Run: uv run quant keys", flush=True)
    else:
        programs.append(Rounds(_researcher(settings, REAL_SERVICE)))
    if not programs:
        return
    try:
        with hold(settings.lock_file, "The agents are already running. See: uv run agents status"):
            print(f"The agents are running, with {settings.agents.model}. Stop them with Ctrl+C.", flush=True)
            run_together(programs, threading.Event())
    except AlreadyRunning as error:
        sys.exit(str(error))


def _review(args: argparse.Namespace) -> None:
    from agents.run_log import new_folder
    from agents.trader.record import review_run
    trader = _trader(REAL_SERVICE)
    print(f"Reviewing signal {args.signal} with {trader.settings.agents.model}. This takes a few minutes.", flush=True)
    path, _ = review_run(trader, args.signal, f"review:{args.signal}",
                         new_folder(trader.settings.logs, "review", _clock()),
                         save=True, by_hand=True)
    print(f"\n{path.read_text()}  Saved in {path.parent}, and shown at {REAL_SERVICE}/signals")


def _status(args: argparse.Namespace) -> None:
    from agents.budget import Month
    settings = load_settings(Path.cwd(), ("TRADER_KEY",))
    limits = settings.agents
    try:
        with hold(settings.lock_file, ""):
            state = "not running. Start it with: deploy/mac.sh start"
    except AlreadyRunning:
        state = "running"
    is_used = limits.review_signals or (limits.find_rules and settings.researcher_key)
    print(f"Agent program: {state if is_used else 'switched off in config.yaml'}\nModel: {limits.model}")
    print(f"Spent this month: {Month(settings.spending_file, limits).spent(_clock()):.2f} of "
          f"{limits.monthly_budget_usd:.2f} USD")
    if limits.review_signals:
        waiting = [str(signal.signal_id) for signal in _service(settings, REAL_SERVICE).waiting()]
        print(f"Signals waiting for a review: {', '.join(waiting) or 'none'}")
    else:
        print("The Trader is switched off in config.yaml")
    if limits.find_rules and settings.researcher_key:
        current = _research_service(settings, REAL_SERVICE).research_briefing()["round"]
        print(f"Research round: {current['name'] if current else 'none is open'}")
    else:
        print("The Researcher is switched off, or has no key yet")


def _practice(args: argparse.Namespace) -> None:
    from agents.trader.practice import practise
    if args.count < 1:
        raise AgentError("--count must be 1 or more")
    trader = _trader(args.address)
    print(f"Reviewing with {trader.settings.agents.model}. One review takes a few minutes and costs at most "
          f"{trader.settings.agents.review_budget_usd:.2f} USD.", flush=True)
    for path in practise(trader, args.count):
        print(f"\n{path.read_text()}  Saved in {path.parent}", flush=True)
    print("\nThe texts that begin with 'Subject' are the emails that you would get, one for each day with signals.")


def _practice_round(args: argparse.Namespace) -> None:
    from agents.researcher.practice import practise_round
    settings = load_settings(Path.cwd(), FOR_RESEARCH)
    print(f"A practice research round with {settings.agents.model}. It takes 1 to 20 minutes and costs at most "
          f"{settings.agents.round_budget_usd:.2f} USD.", flush=True)
    for line in practise_round(_researcher(settings, args.address)):
        print(f"  {line}", flush=True)
    print(f"The round has ended. See {args.address}/research. The email about it is in data/practice/emails.")


def _cases(args: argparse.Namespace) -> None:
    from agents.trader.cases import load_cases, run_cases
    settings = load_settings(Path.cwd(), ("ANTHROPIC_API_KEY",))
    agents = replace(settings.agents, model=args.model or settings.agents.model,
                     review_budget_usd=args.limit or settings.agents.review_budget_usd)
    settings = replace(settings, agents=agents)
    price_of(agents.model)
    cases = load_cases(_clock().date(), args.only)
    print(f"{len(cases)} made-up signals for {agents.model}. Each costs at most "
          f"{agents.review_budget_usd:.2f} USD.", flush=True)
    right, cost = 0, 0.0
    for case, outcome in run_cases(settings, connect(settings.anthropic_key), cases, _clock):
        right, cost = right + outcome.is_right, cost + outcome.cost_usd
        expected = "" if outcome.is_right else f". Expected {case.wanted}"
        print(f"{'right' if outcome.is_right else 'WRONG':6} {case.name}: {outcome.said}{expected}", flush=True)
    print(f"{right} of {len(cases)} right. Cost: {cost:.2f} USD")
