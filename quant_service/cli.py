"""The `quant` command. Each command only reads its arguments and prints the answer. The work is done elsewhere."""
import argparse
import logging
import signal
import sys
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from quant_service.calendar import NEW_YORK
from quant_service.config import PORT, PRACTICE_PORT, Config, load_config
from quant_service.db import connect
from quant_service.portfolio import Preference
from quant_service.rules.engine import Side

if TYPE_CHECKING:  # Imported only when a command needs them, so that every command starts fast.
    from quant_service.jobs.worker import Tools
    from quant_service.registry.experiments import Outcome


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="quant", description="Quant trading service")
    parser.add_argument("--practice", action="store_true", help="use the practice copy made by 'quant practice'")
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name: str, run: Callable[[Config, argparse.Namespace], None], help: str) -> argparse.ArgumentParser:
        command = commands.add_parser(name, help=help)
        command.set_defaults(run=run)
        return command

    rule_help = "for example strategies/us-trend-12m.yaml"
    # Every day
    for name, run, text in (("run", _run, "start the daily service: scans, emails, checks and the web pages"),
                            ("serve", _serve, "start only the web pages and the API")):
        add(name, run, text).add_argument("--port", type=int, help=f"{PORT} if you leave this out, or {PRACTICE_PORT} "
                                                                   "with --practice")
    add("keys", _create_keys, "make the keys for the web pages and the AI agents, if there are none yet")
    add("daily", _daily, "download, scan and send now, if that was not done yet")
    add("update", _update, "only download new market data")
    add("status", _status, "show whether everything works")
    seen = add("seen", _seen, "stop the daily reminder about a problem")
    seen.add_argument("alert", type=int, help="the number in the email or on the status page")
    restore = add("restore", _restore, "go back to a nightly copy of the database. Stop the service first")
    restore.add_argument("backup", type=Path, help="for example data/backups/quant-2027-01-15.db.gz")
    add("test-email", _test_email, "send yourself a test email")
    # Signals and portfolio
    add("signals", _signals, "list the open signals")
    skip = add("skip", _skip, "decide not to follow a signal")
    skip.add_argument("signal", type=int)
    skip.add_argument("--reason", required=True)
    for side in Side:
        trade = add(side, _trade, f"record that you {'bought' if side == Side.BUY else 'sold'} a stock. This places "
                                  "no order")
        trade.add_argument("symbol")
        trade.add_argument("shares", type=float)
        trade.add_argument("price", type=float, help="per share, in US dollars")
        trade.add_argument("--date", type=date.fromisoformat, help="YYYY-MM-DD, today if you leave this out")
        trade.add_argument("--fee", type=float, help="the usual broker fee if you leave this out")
        trade.add_argument("--signal", type=int, help="the signal you followed. Its sell rules then cover your holding")
    add("void", _void, "cancel a trade that was recorded by mistake").add_argument("trade", type=int)
    add("trades", _trades, "list your trades")
    add("portfolio", _portfolio, "show what you hold")
    for name, text in ((Preference.WATCH, "also scan this stock if it is not on the allowed list"),
                       (Preference.BLOCK, "never send buy signals for this stock"),
                       ("forget", "undo watch or block")):
        add(name, _preference, text).add_argument("symbol")
    # Research
    for name, run, text in (("backtest", _backtest, "test a rule on past data"),
                            ("train", _strategies, "find good values for a rule, and test them on unseen years"),
                            ("practice", _practice, "play the last weeks day by day on a copy, to see what the daily "
                                                    "service does")):
        command = add(name, run, text)
        command.add_argument("rule", type=Path, help=rule_help)
    command.add_argument("--days", type=int, default=120, help="trading days to play")
    submit = add("submit", _strategies, "final test on the reserved years. This cannot be undone")
    retire = add("retire", _strategies, "stop a strategy that is on trial or live")
    retire.add_argument("--reason", required=True)
    for command in (submit, retire):
        command.add_argument("strategy", help="for example us-trend-12m")
        command.add_argument("--version", type=int, help="the newest one if you leave this out")
    add("strategies", _strategies, "list all strategies")
    return parser


def main() -> None:
    args = _parser().parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # It would print the API key.
    config = load_config()
    if args.practice:
        from quant_service.jobs.practice import practice_config
        if args.command not in PRACTICE_COMMANDS:
            sys.exit(f"Not possible with --practice: {args.command}")
        config = practice_config(config)
        if not config.database.exists():
            sys.exit("There is no practice copy yet. Run: quant practice strategies/us-trend-12m.yaml")
    args.run(config, args)


# Commands that only look at, or change, the practice copy. The others download, send or train.
PRACTICE_COMMANDS = {"serve", "signals", "skip", "void", "trades", "portfolio", "strategies", "forget", *Side,
                     *Preference}


# Every day

def _run(config: Config, args: argparse.Namespace) -> None:
    from quant_service.jobs.service import Service, only_one
    from quant_service.lock import AlreadyRunning
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", force=True)
    # When the operating system stops the service, end normally, so that it does not count as a crash.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        with only_one(config.database), Service(config, _tools(config)):
            print("The daily service is running. Stop it with Ctrl+C.")
            if config.email is None:
                print("Emails are not set up yet, see .env.example. Signals are on the signals page.")
            _serve(config, args)
    except AlreadyRunning as error:
        sys.exit(str(error))


def _serve(config: Config, args: argparse.Namespace) -> None:
    import uvicorn

    from quant_service.api.app import create_app
    port = args.port or (PRACTICE_PORT if config.is_practice else PORT)
    print(f"Status page: http://localhost:{port}/status", flush=True)
    if config.keys.owner is None:
        print("You cannot log in to the web pages yet. Stop this, run 'quant keys', and start again.", flush=True)
    if not config.is_practice:
        uvicorn.run(create_app(config), host="127.0.0.1", port=port, log_level="warning")
        return
    from quant_service.jobs.practice import ResearchWorker
    with ResearchWorker(config, _tools(config), lambda: datetime.now(UTC)):
        uvicorn.run(create_app(config), host="127.0.0.1", port=port, log_level="warning")


def _create_keys(config: Config, args: argparse.Namespace) -> None:
    from quant_service.config import AGENTS_ENV, create_keys, share_agent_keys
    created = create_keys(Path.cwd())
    if share_agent_keys(Path.cwd()):
        print(f"The agents' keys are now also in {AGENTS_ENV}, the only file with secrets that the AI agents read")
    print(f"New in the file .env: {', '.join(created)}. If the service is running, start it again" if created
          else "Your keys are already in the file .env. For new ones, empty them there first")
    print(f"To log in, open http://localhost:{PORT}/login and paste the value of OWNER_KEY")


def _tools(config: Config) -> "Tools":
    from quant_service.ingestion.sharadar import Sharadar
    from quant_service.jobs.worker import Tools
    from quant_service.notifier.mailer import SmtpMailer
    return Tools(Sharadar(config.api_key), SmtpMailer(config.email) if config.email else None)


def _update(config: Config, args: argparse.Namespace) -> None:
    from quant_service.ingestion.load import update
    from quant_service.ingestion.quality import LowCoverage
    from quant_service.ingestion.sharadar import ProviderError
    from quant_service.jobs.service import only_one
    from quant_service.lock import AlreadyRunning
    try:
        with only_one(config.database):
            update(connect(config.database), config, _tools(config).provider)
    except (ProviderError, LowCoverage, AlreadyRunning) as error:
        sys.exit(f"Update failed: {error}")
    _status(config, args)


def _daily(config: Config, args: argparse.Namespace) -> None:
    from quant_service.jobs import queue, worker
    from quant_service.jobs.service import only_one, work
    from quant_service.lock import AlreadyRunning
    conn, now = connect(config.database), datetime.now(UTC)
    key = worker.daily_key(worker.due_day(now))
    try:
        with only_one(config.database):
            queue.try_again(conn, key, now)
            work(conn, config, _tools(config), lambda: datetime.now(UTC))
    except AlreadyRunning as error:
        sys.exit(str(error))
    job = conn.execute("SELECT * FROM jobs WHERE key = ?", (key,)).fetchone()
    if job["status"] != queue.JobStatus.DONE:
        sys.exit(f"The daily scan failed: {job['error']}")
    _status(config, args)
    print()
    _signals(config, args)


def _status(config: Config, args: argparse.Namespace) -> None:
    from quant_service.monitor.checks import Level, overall, run_checks
    checks = run_checks(connect(config.database), config, datetime.now(UTC))
    for check in checks:
        print(f"{check.status.upper():8} {check.name}: {check.detail}")
    if overall(checks) == Level.PROBLEM:
        sys.exit(1)


def _seen(config: Config, args: argparse.Namespace) -> None:
    from quant_service.monitor.alerts import mark_seen
    if not mark_seen(connect(config.database), args.alert, datetime.now(UTC)):
        sys.exit(f"There is no open problem {args.alert}. See the status page")
    print("You get no more reminders about it. You still hear when it is fixed.")


def _restore(config: Config, args: argparse.Namespace) -> None:
    from quant_service.jobs.service import only_one
    from quant_service.lock import AlreadyRunning
    from quant_service.monitor.backup import BackupUnusable, restore
    try:
        with only_one(config.database):
            kept = restore(config.database, args.backup, datetime.now(UTC))
    except AlreadyRunning:
        sys.exit("Stop the daily service first")
    except BackupUnusable as error:
        sys.exit(f"Not restored: {error}")
    print(f"Restored {args.backup.name}." + (f" The database it replaced is kept as {kept}" if kept else ""))


def _test_email(config: Config, args: argparse.Namespace) -> None:
    from quant_service.notifier.mailer import SmtpMailer, failing_since, send_email
    if config.email is None:
        sys.exit("Emails are not set up yet. Copy .env.example to .env and fill in the SMTP lines")
    conn = connect(config.database)
    if not send_email(conn, SmtpMailer(config.email), "Test from your trading service",
                      "Emails work. Signals and alerts will arrive like this one.\n", datetime.now(UTC)):
        sys.exit(f"Not sent: {failing_since(conn)[1]}")
    print("Sent. Look in your inbox, and in the spam folder.")


# Signals and portfolio

def _signals(config: Config, args: argparse.Namespace) -> None:
    from quant_service.scanner.signals import list_signals
    signals = list_signals(connect(config.database), "new")
    for s in signals:
        close = f"{s['facts']['close']:,.2f} USD" if s["facts"].get("close") is not None else "no price"
        print(f"{s['id']:5} {s['date']} {s['action']:4} {s['symbol']:6} {close:>14}  "
              f"{s['strategy_id'] or 'early warning'}{' (trial)' if s['is_trial'] else ''}, until {s['expires_on']}")
    if not signals:
        print("No open signals")


def _portfolio_errors[T](work: Callable[[], T]) -> T:
    from quant_service.portfolio import PortfolioError
    try:
        return work()
    except PortfolioError as error:
        sys.exit(f"Not saved: {error}")


def _skip(config: Config, args: argparse.Namespace) -> None:
    from quant_service.portfolio.journal import skip_signal
    _portfolio_errors(lambda: skip_signal(connect(config.database), args.signal, args.reason, datetime.now(UTC)))
    print(f"Signal {args.signal} is skipped")


def _trade(config: Config, args: argparse.Namespace) -> None:
    from quant_service.portfolio.trades import record_trade
    from quant_service.scanner.signals import list_signals
    conn, now = connect(config.database), datetime.now(UTC)
    fee = config.backtest.broker_fee_usd if args.fee is None else args.fee
    number = _portfolio_errors(lambda: record_trade(conn, args.symbol, Side(args.command), args.shares, args.price, fee,
                                                    now, args.date, args.signal))
    print(f"Trade {number} is saved: {args.command} {args.shares:g} {args.symbol.upper()} at {args.price:,.2f} USD, "
          f"fee {fee:g} USD")
    matching = [s["id"] for s in list_signals(conn, "new") if s["symbol"] == args.symbol.upper()
                and s["action"] == args.command]
    if args.signal is None and matching:
        print(f"There is an open signal for this: {matching[0]}. If you followed it, run 'quant void {number}' and "
              f"record the trade again with --signal {matching[0]}")


def _void(config: Config, args: argparse.Namespace) -> None:
    from quant_service.portfolio.trades import void_trade
    _portfolio_errors(lambda: void_trade(connect(config.database), args.trade, datetime.now(UTC)))
    print(f"Trade {args.trade} no longer counts")


def _trades(config: Config, args: argparse.Namespace) -> None:
    from quant_service.portfolio.trades import list_trades
    for t in list_trades(connect(config.database)):
        print(f"{t['id']:5} {t['traded_on']} {t['side']:4} {t['shares']:g} {t['symbol']} at {t['price']:,.2f} USD, "
              f"fee {t['fees']:g} USD{', voided' if t['voided_at'] else ''}")


def _portfolio(config: Config, args: argparse.Namespace) -> None:
    from quant_service.portfolio.value import portfolio
    result = portfolio(connect(config.database), datetime.now(NEW_YORK).date())

    def dollars(value: float | None) -> str:
        return "not known" if value is None else f"{value:,.2f} USD"
    for s in result.stocks:
        print(f"{s.symbol:6} {s.shares:g} shares since {s.opened_on}, value {dollars(s.value)}, gain "
              f"{dollars(s.gain)}. Normal sale from {s.earliest_normal_sell}. {s.strategy or 'Your own idea'}")
    print(f"Total value {dollars(result.value)}, gain {dollars(result.gain)}. Gain on what you sold: "
          f"{dollars(result.realized_gain)}")


def _preference(config: Config, args: argparse.Namespace) -> None:
    from quant_service.portfolio.journal import set_preference
    mode = None if args.command == "forget" else Preference(args.command)
    symbol = _portfolio_errors(lambda: set_preference(connect(config.database), args.symbol, mode))
    state = {Preference.WATCH: "watched", Preference.BLOCK: "blocked"}[mode] if mode else "no preference"
    print(f"{symbol}: {state}")


# Research

def _practice(config: Config, args: argparse.Namespace) -> None:
    from quant_service.jobs.practice import practise
    from quant_service.research.periods import NotEnoughData
    from quant_service.rules.spec import RuleInvalid, load_rule
    if args.days < 1:
        sys.exit("--days must be 1 or more")
    try:
        result = practise(config, load_rule(args.rule), args.days)
    except FileNotFoundError:
        sys.exit(f"No such file: {args.rule}")
    except (RuleInvalid, NotEnoughData) as error:
        sys.exit(f"Not done: {error}")
    print(f"Played {len(result.days)} trading days, {result.days[0]} to {result.days[-1]}: {result.signals} signals")
    if result.emails:
        print(f"The {len(result.emails)} emails it would have sent are in {result.emails[0].parent}")
    print("This was practice on a copy. Nothing was sent, and your own data did not change.")
    print("Look around with: quant --practice serve")


def _backtest(config: Config, args: argparse.Namespace) -> None:
    from quant_service.research.backtest import run_backtest
    from quant_service.research.periods import NotEnoughData
    from quant_service.research.report import save_report
    from quant_service.rules.spec import RuleInvalid, load_rule
    try:
        result = run_backtest(connect(config.database), config, load_rule(args.rule))
    except FileNotFoundError:
        sys.exit(f"No such file: {args.rule}")
    except (RuleInvalid, NotEnoughData) as error:
        sys.exit(f"Backtest failed: {error}")
    summary = result.summary
    print(f"{result.rule.strategy}, {summary['start']} to {summary['end']}")
    print(f"  {_returns(summary)}")
    print(f"  Worst fall: {summary['worst_fall']:.1%}. Index fund: {summary['index_worst_fall']:.1%}")
    for warning in result.warnings:
        print(f"  Note: {warning}")
    print(f"Report: {save_report(result, config.database.parent / 'reports', datetime.now().astimezone())}")
    if config.mode == "full":
        print("  The reserved years after this are left out. Only the final test may use them.")


def _strategies(config: Config, args: argparse.Namespace) -> None:
    from quant_service.registry import store
    from quant_service.registry.experiments import submit_version, train_version
    from quant_service.registry.store import NotAllowed
    from quant_service.research.periods import NotEnoughData
    from quant_service.rules.spec import RuleInvalid, load_rule
    conn, now = connect(config.database), datetime.now(UTC)
    try:
        if args.command == "strategies":
            for v in store.all_versions(conn):
                print(f"{v['strategy_id']} version {v['version']}: {v['status']}")
        elif args.command == "retire":
            version = store.retire(conn, args.strategy, args.reason, now, args.version)
            print(f"{version['strategy_id']} version {version['version']} is retired")
        elif args.command == "train":
            _print_outcome(train_version(conn, config, load_rule(args.rule), now))
        else:
            _print_outcome(submit_version(conn, config, args.strategy, now, args.version))
    except FileNotFoundError:
        sys.exit(f"No such file: {args.rule}")
    except (NotAllowed, NotEnoughData, RuleInvalid) as error:
        sys.exit(f"Not done: {error}")


def _returns(summary: dict) -> str:
    from quant_service.research.metrics import shown_returns
    rule, index = shown_returns(summary)
    unit = "over the whole period" if summary["is_short"] else "a year"
    return f"Rule: {rule:+.1%} {unit}. Index fund: {index:+.1%} {unit}"


def _print_outcome(outcome: "Outcome") -> None:
    from quant_service.registry.checks import RESERVED
    version, summary = outcome.version, outcome.backtest.summary
    print(f"{version['strategy_id']} version {version['version']}")
    print(f"  Values chosen: {', '.join(f'{k} = {v:g}' for k, v in outcome.backtest.params.items()) or 'none'}")
    print(f"  Tested from {summary['start']} to {summary['end']}. {_returns(summary)}")
    print(f"Checks from training, on the unseen years {outcome.unseen_period}:")
    for check in outcome.checks:
        if check.name == RESERVED:
            print(f"Check from the final test, on the reserved years {summary['start']} to {summary['end']}:")
        print(f"  {'Pass' if check.passed else 'FAIL'}  {check.name}")
    if outcome.is_practice:
        print("  This was practice on the free sample. It does not count, and the status stays the same.")
    else:
        print(f"  Status: {version['status']}")
    print(f"Report: {outcome.report}")
