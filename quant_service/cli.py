"""Command line: quant update, status, serve, backtest, train, submit, strategies and retire."""
import argparse
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path

from quant_service.config import load_config
from quant_service.db import connect


def main() -> None:
    parser = argparse.ArgumentParser(prog="quant", description="Quant trading service")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("update", help="download new market data")
    commands.add_parser("status", help="show whether everything works")
    serve = commands.add_parser("serve", help="start the status page and API")
    serve.add_argument("--port", type=int, default=8321)
    backtest = commands.add_parser("backtest", help="test a rule on past data")
    backtest.add_argument("rule", type=Path, help="for example strategies/us-trend-12m.yaml")
    training = commands.add_parser("train", help="find good values for a rule, and test them on unseen years")
    training.add_argument("rule", type=Path, help="for example strategies/us-trend-12m.yaml")
    submit = commands.add_parser("submit", help="final test on the reserved years. This cannot be undone")
    retire = commands.add_parser("retire", help="stop a strategy that is on trial or live")
    retire.add_argument("--reason", required=True)
    for command in (submit, retire):
        command.add_argument("strategy", help="for example us-trend-12m")
        command.add_argument("--version", type=int, help="the newest one if you leave this out")
    commands.add_parser("strategies", help="list all strategies")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # It would print the API key.
    config = load_config()

    if args.command == "update":
        from quant_service.ingestion.load import update
        from quant_service.ingestion.quality import LowCoverage
        from quant_service.ingestion.sharadar import ProviderError, Sharadar
        try:
            update(connect(config.database), config, Sharadar(config.api_key))
        except (ProviderError, LowCoverage) as error:
            sys.exit(f"Update failed: {error}")
    elif args.command == "backtest":
        _backtest(config, args.rule)
        return
    elif args.command in ("train", "submit", "strategies", "retire"):
        _strategies(config, args)
        return
    elif args.command == "serve":
        import uvicorn

        from quant_service.api.app import create_app
        print(f"Status page: http://localhost:{args.port}/status")
        uvicorn.run(create_app(config), host="127.0.0.1", port=args.port, log_level="warning")
        return

    from quant_service.monitor.checks import overall, run_checks
    checks = run_checks(connect(config.database), config.database, datetime.now(UTC))
    for check in checks:
        print(f"{check.status.upper():8} {check.name}: {check.detail}")
    if overall(checks) == "problem":
        sys.exit(1)


def _backtest(config, rule_path: Path) -> None:
    from quant_service.research.backtest import run_backtest
    from quant_service.research.periods import NotEnoughData
    from quant_service.research.report import save_report
    from quant_service.rules.spec import RuleInvalid, load_rule
    try:
        result = run_backtest(connect(config.database), config, load_rule(rule_path))
    except FileNotFoundError:
        sys.exit(f"No such file: {rule_path}")
    except (RuleInvalid, NotEnoughData) as error:
        sys.exit(f"Backtest failed: {error}")
    summary = result.summary
    print(f"{result.rule.strategy}, {summary['start']} to {summary['end']}")
    print(f"  Rule:       {summary['yearly_return']:+.1%} a year, worst fall {summary['worst_fall']:.1%}")
    print(f"  Index fund: {summary['index_yearly_return']:+.1%} a year, worst fall {summary['index_worst_fall']:.1%}")
    for warning in result.warnings:
        print(f"  Note: {warning}")
    print(f"Report: {save_report(result, config.database.parent / 'reports', datetime.now().astimezone())}")
    if config.mode == "full":
        print("  The reserved years after this are left out. Only the final test may use them.")


def _strategies(config, args) -> None:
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


def _print_outcome(outcome) -> None:
    version, summary = outcome.version, outcome.backtest.summary
    print(f"{version['strategy_id']} version {version['version']}, tested from {summary['start']} to {summary['end']}")
    print(f"  Values chosen: {', '.join(f'{k} = {v:g}' for k, v in outcome.backtest.params.items()) or 'none'}")
    print(f"  Rule: {summary['yearly_return']:+.1%} a year. Index fund: {summary['index_yearly_return']:+.1%} a year")
    for check in outcome.checks:
        print(f"  {'Pass' if check.passed else 'FAIL'}  {check.name}")
    if outcome.is_practice:
        print("  This was practice on the free sample. It does not count, and the status stays the same.")
    else:
        print(f"  Status: {version['status']}")
    print(f"Report: {outcome.report}")
