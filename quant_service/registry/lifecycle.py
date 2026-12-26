"""Decides when a paper trial has passed or failed, and when a live version has stopped working."""
import json
import math
import sqlite3
from datetime import date, datetime
from statistics import NormalDist, mean, stdev

import pandas as pd

from quant_service.config import Config
from quant_service.registry import store
from quant_service.registry.checks import CheckResult
from quant_service.registry.store import Status
from quant_service.rules.spec import MIN_HOLDING_MONTHS
from quant_service.scanner.model import Performance, performance

MONTHS, POSITIONS, DATA, IN_RANGE = ("Months on paper", "Positions held for 3 months", "Open data problems in its stocks",
                                     "Return above the index fund, compared with the backtest")
FALL, BEHIND = "Fall from its peak, compared with the backtest's worst", "Return above the index fund, lately"
MONTHS_NEEDED = 12  # Of backtest results, to know what is normal.


def review(conn: sqlite3.Connection, config: Config, day: date, now: datetime) -> None:
    """Judge every paper and live version after a scan. Runs inside the caller's transaction."""
    already_live = {version["id"] for version in store.all_versions(conn, Status.LIVE)}
    for version in store.all_versions(conn, Status.PAPER):  # Newest version first, so that it is the one that goes live.
        if model := performance(conn, version["id"]):
            _judge_trial(conn, config, version, model, day, now)
    # Read again: a new live version may just have replaced one of them.
    for version in store.all_versions(conn, Status.LIVE):
        if version["id"] in already_live and (model := performance(conn, version["id"])):
            _judge_live(conn, config, version, model, now)


def _judge_trial(conn: sqlite3.Connection, config: Config, version: sqlite3.Row, model: Performance, day: date, now: datetime) -> None:
    results = trial_checks(conn, config, version["id"], model, day)
    waiting = [c for c in results if c.name != IN_RANGE and not c.passed]
    if waiting or all(c.name != IN_RANGE for c in results):
        return  # Too early to say. The trial goes on.
    _save(conn, version["id"], "go_live", results, now)
    if not all(c.passed for c in results):
        store.change_status(conn, version["id"], Status.RETIRED, "The trial did worse than the backtest predicted", "checks", now)
        return
    others = [v for v in store.all_versions(conn, Status.LIVE) if v["strategy_id"] == version["strategy_id"]]
    newer = [v["version"] for v in others if v["version"] > version["version"]]
    if newer:
        store.change_status(conn, version["id"], Status.RETIRED, f"The newer version {newer[0]} is already live", "checks", now)
        return
    for old in others:
        store.change_status(conn, old["id"], Status.RETIRED, f"Replaced by version {version['version']}", "checks", now)
    store.change_status(conn, version["id"], Status.LIVE, "Passed its paper trial", "checks", now)


def _judge_live(conn: sqlite3.Connection, config: Config, version: sqlite3.Row, model: Performance, now: datetime) -> None:
    results = live_checks(conn, config, version["id"], model)
    failed = [c.name for c in results if not c.passed]
    if failed:
        _save(conn, version["id"], "stay_live", results, now)
        store.change_status(conn, version["id"], Status.RETIRED, f"Failed: {'; '.join(failed)}", "checks", now)


def trial_checks(conn: sqlite3.Connection, config: Config, version_id: int, model: Performance, day: date) -> list[CheckResult]:
    """Without a backtest to compare with, the last check is left out, and then the trial cannot end."""
    marks, start = config.trial, model.values.index[0]
    months = (pd.Timestamp(day) - start).days / 30.44
    held = sum(pd.Timestamp(p["closed_on"] or day) >= pd.Timestamp(p["opened_on"]) + pd.DateOffset(months=MIN_HOLDING_MONTHS) for p in model.positions)
    problems = _data_problems(conn, model, day)
    lead = _total(model.values["value"]) - _total(model.values["index_value"])
    lowest = lowest_expected(_backtest(conn, version_id).get("monthly_excess", []), months, marks.range_confidence)
    results = [
        CheckResult(MONTHS, months, marks.months_on_paper, pd.Timestamp(day) >= start + pd.DateOffset(months=marks.months_on_paper)),
        CheckResult(POSITIONS, held, marks.positions_held_3_months, held >= marks.positions_held_3_months),
        CheckResult(DATA, problems, 0, problems == 0),
    ]
    return results if lowest is None else [*results, CheckResult(IN_RANGE, lead, lowest, lead >= lowest)]


def live_checks(conn: sqlite3.Connection, config: Config, version_id: int, model: Performance) -> list[CheckResult]:
    marks, values = config.trial, model.values
    fall = 1 - float(values["value"].iloc[-1] / values["value"].max())
    limit = -marks.worst_fall_compared_with_backtest * _backtest(conn, version_id)["worst_fall"]
    results = [CheckResult(FALL, fall, limit, fall <= limit)]
    since = values.index[-1] - pd.DateOffset(months=marks.months_behind_index)
    if values.index[0] <= since:
        lately = values.loc[since:]
        lead = _total(lately["value"]) - _total(lately["index_value"])
        results.append(CheckResult(BEHIND, lead, 0, lead >= 0))
    return results


def lowest_expected(monthly_lead: list[float], months: float, confidence: float) -> float | None:
    """The lowest lead over the index fund that is still normal after `months`, going by the backtest's months."""
    if len(monthly_lead) < MONTHS_NEEDED:
        return None
    return mean(monthly_lead) * months - NormalDist().inv_cdf(confidence) * stdev(monthly_lead) * math.sqrt(months)


def _backtest(conn: sqlite3.Connection, version_id: int) -> dict:
    """What training found on the unseen years."""
    row = conn.execute("SELECT summary FROM experiments WHERE version_id = ? AND kind = 'train' AND status = 'done' "
                       "ORDER BY is_practice, id DESC LIMIT 1", (version_id,)).fetchone()
    return json.loads(row["summary"]) if row else {}


def _data_problems(conn: sqlite3.Connection, model: Performance, day: date) -> int:
    held = set(model.held)
    return sum(row["instrument_id"] in held for row in conn.execute(
        "SELECT instrument_id FROM data_issues WHERE resolved_at IS NULL AND date = ?", (day.isoformat(),)))


def _total(values: pd.Series) -> float:
    return float(values.iloc[-1] / values.iloc[0] - 1)


def _save(conn: sqlite3.Connection, version_id: int, stage: str, results: list[CheckResult], now: datetime) -> None:
    conn.executemany(
        "INSERT INTO check_results (version_id, stage, check_name, value, pass_mark, passed, checked_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [(version_id, stage, c.name, c.value, c.pass_mark, bool(c.passed), now.isoformat()) for c in results])
