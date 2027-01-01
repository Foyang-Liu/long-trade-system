"""Plays the last weeks day by day on a copy of the database, as if a rule were on its paper trial.

It shows what the daily service will do. Your own database, trades and strategies stay as they are, and emails are
written to files instead of being sent.
"""
import json
import shutil
import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

from quant_service.config import Config
from quant_service.db import connect
from quant_service.db.queries import last_good_day
from quant_service.notifier.deliver import deliver
from quant_service.notifier.mailer import FolderMailer
from quant_service.registry import store
from quant_service.registry.store import Status
from quant_service.research.periods import NotEnoughData
from quant_service.rules.spec import Rule
from quant_service.scanner.scan import scan

# Everything that belongs to you or to the real service, children first.
EMPTIED = ("trader_reviews", "agent_runs", "agent_programs", "decisions", "trades", "signals", "instrument_preferences",
           "scans", "model_positions", "model_buys", "model_values",
           "jobs", "events", "emails", "service_runs", "check_status", "check_history", "alerts",
           "check_results", "experiment_trials", "experiments", "strategy_status_history", "strategy_versions",
           "strategies")


@dataclass(frozen=True)
class Practice:
    days: list[date]
    signals: int
    emails: list[Path]


def practice_config(config: Config) -> Config:
    """The same settings with the practice database, and no way to reach the outside."""
    return replace(config, database=config.database.parent / "practice" / "quant.db", email=None, watcher=None,
                   is_practice=True)


def practise(config: Config, rule: Rule, days: int) -> Practice:
    """Start again with a fresh copy, and scan the last `days` trading days."""
    pretend = practice_config(config)
    folder = pretend.database.parent
    with closing(connect(config.database)) as source:
        last = last_good_day(source, config.mode)
        if last is None:
            raise NotEnoughData("No market data yet. Run: quant update")
        known = source.execute("SELECT chosen_params FROM strategy_versions WHERE rule_hash = ?",
                               (store.rule_hash(rule),)).fetchone()
        if folder.exists():
            shutil.rmtree(folder)
        folder.mkdir(parents=True)
        with closing(sqlite3.connect(pretend.database)) as copy:
            source.backup(copy)
    mailer, signals = FolderMailer(folder / "emails"), 0
    with closing(connect(pretend.database)) as conn:
        params = json.loads(known["chosen_params"]) if known and known["chosen_params"] else rule.defaults()
        played = [date.fromisoformat(row[0]) for row in conn.execute(
            "SELECT date FROM trading_days WHERE date <= ? ORDER BY date DESC LIMIT ?", (last, days))][::-1]
        _start_trial(conn, rule, params, datetime.combine(played[0], time(12), UTC))
        for day in played:
            evening = datetime.combine(day + timedelta(days=1), time(5), UTC)
            signals += scan(conn, pretend, day, evening, send=True)
            deliver(conn, mailer, evening)
    return Practice(played, signals, sorted(mailer.folder.glob("*.txt")))


# This module writes to tables that belong to others. That is safe only because it is a copy that nothing else uses.
def _start_trial(conn: sqlite3.Connection, rule: Rule, params: dict[str, float], now: datetime) -> None:
    with conn:
        for table in EMPTIED:
            conn.execute(f"DELETE FROM {table}")
    version = store.register(conn, rule, now)
    with conn:
        conn.execute("UPDATE strategy_versions SET chosen_params = ? WHERE id = ?", (json.dumps(params), version["id"]))
        for status in (Status.TESTING, Status.PAPER):
            store.change_status(conn, version["id"], status, "Practice only", "owner", now)
        conn.execute("DELETE FROM events")
