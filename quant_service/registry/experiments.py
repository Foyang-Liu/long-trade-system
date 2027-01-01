"""Trains and submits versions, and keeps a record of everything that was tried."""
import hashlib
import json
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path

import pandas as pd

import quant_service
from quant_service.config import Config
from quant_service.errors import describe
from quant_service.registry import checks, store
from quant_service.registry.checks import CheckResult
from quant_service.registry.pages import checks_card, period, training_cards
from quant_service.registry.store import NotAllowed, Status
from quant_service.research import metrics
from quant_service.research.backtest import Backtest, last_day
from quant_service.research.report import save_report
from quant_service.research.trainer import Training, final_test, train
from quant_service.roles import Role
from quant_service.rules.spec import Rule

DECIDES_RESULTS = ("config.py", "db/*.py", "data_view/*.py", "rules/*.py", "research/*.py", "registry/*.py")


@dataclass
class Outcome:
    version: sqlite3.Row
    backtest: Backtest
    checks: list[CheckResult]
    report: Path
    is_practice: bool
    unseen_period: str  # What every check except the one on the reserved years looked at.

    @property
    def passed(self) -> bool:
        return all(check.passed for check in self.checks)


def code_version() -> str:
    """Changes whenever the code that decides results changes."""
    root, digest = Path(quant_service.__file__).parent, hashlib.sha256()
    for pattern in DECIDES_RESULTS:
        for path in sorted(root.glob(pattern)):
            digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


def train_version(conn: sqlite3.Connection, config: Config, rule: Rule, now: datetime,
                  job_id: int | None = None) -> Outcome:
    """`job_id`: the background job that does this. None from the command line."""
    version = store.register(conn, rule, now)
    check_can_train(version)

    def run(experiment_id: int) -> tuple[Backtest, list[CheckResult], str, dict]:
        training = train(conn, config, rule)
        _save_trials(conn, experiment_id, training)
        excess = metrics.monthly_excess(training.unseen.values["rule"], training.unseen.values["index"])
        nearby = [training.unseen_results[n]["above_index"] for n in training.nearby()]
        tried = _tried(conn, config, experiment_id)
        results = checks.training_checks(training.unseen.summary, nearby, checks.confidence_not_luck(excess, tried),
                                         config.pass_marks)
        conn.execute("UPDATE experiments SET data_cutoff = ? WHERE id = ?", (training.data_cutoff.isoformat(), experiment_id))
        conn.execute("UPDATE strategy_versions SET chosen_params = ? WHERE id = ?", (json.dumps(training.chosen), version["id"]))
        extra = {"chosen_params": training.chosen, "nearby": nearby, "monthly_excess": excess.tolist(),
                 "reserved_start": training.plan.reserved_start.date().isoformat(), "variations_tried": len(tried), "unseen_period": period(training.unseen.summary)}
        return training.unseen, results, training_cards(training, results, len(tried)), extra

    return _experiment(conn, config, version, "train", now, run, job_id)


def check_can_train(version: sqlite3.Row) -> None:
    if version["status"] != Status.DRAFT:
        raise NotAllowed(f"{_name(version)} is '{version['status']}'. Only a draft can be trained. Change the rule to make a new version")


def check_can_submit(conn: sqlite3.Connection, config: Config, version: sqlite3.Row) -> tuple[dict, list[CheckResult]]:
    """Raises unless the final test may start. Returns the training's summary and its checks, which are calculated
    again, because rules that were tried since then make the check on luck stricter."""
    practice = config.mode == "sample"
    # 'testing' is allowed because an earlier final test may have been interrupted before it finished.
    if version["status"] not in (Status.DRAFT, Status.TESTING):
        raise NotAllowed(f"{_name(version)} is '{version['status']}'. Only a draft can be submitted")
    trained = conn.execute("SELECT * FROM experiments WHERE version_id = ? AND kind = 'train' AND status = 'done' "
                           "AND is_practice = ? ORDER BY id DESC LIMIT 1", (version["id"], practice)).fetchone()
    if trained is None:
        raise NotAllowed(f"{_name(version)} must be trained first")
    if trained["code_version"] != code_version() or trained["config"] != _settings(config):
        raise NotAllowed(f"The code or the settings changed since {_name(version)} was trained. Train it again")
    before = json.loads(trained["summary"])
    luck = checks.confidence_not_luck(pd.Series(before["monthly_excess"]), _tried(conn, config, trained["id"]))
    results = checks.training_checks(before, before["nearby"], luck, config.pass_marks)
    if not practice:
        failed = [check.name for check in results if not check.passed]
        if failed:
            raise NotAllowed(f"{_name(version)} would fail, so the reserved years stay unused. Failed: {'; '.join(failed)}")
        if (version["status"] == Status.DRAFT
                and store.submissions(conn, version["strategy_id"]) >= config.pass_marks.max_submissions):
            raise NotAllowed(f"{version['strategy_id']} was already submitted {config.pass_marks.max_submissions} times")
    return before, results


def submit_version(conn: sqlite3.Connection, config: Config, strategy: str, now: datetime, number: int | None = None,
                   by: Role = Role.OWNER, job_id: int | None = None) -> Outcome:
    """The final test. On the free sample this is only practice: nothing is used up and no status changes."""
    version, practice = store.find_version(conn, strategy, number), config.mode == "sample"
    before, results = check_can_submit(conn, config, version)
    if not practice and version["status"] == Status.DRAFT:
        with conn:
            store.change_status(conn, version["id"], Status.TESTING, "Submitted", by, now)

    def run(experiment_id: int) -> tuple[Backtest, list[CheckResult], str, dict]:
        until = last_day(conn, config.mode)
        rule, params = Rule.model_validate_json(version["rule"]), before["chosen_params"]
        result = final_test(conn, config, rule, params, date.fromisoformat(before["reserved_start"]), until)
        results.append(checks.reserved_check(result.summary))
        conn.execute("UPDATE experiments SET data_cutoff = ? WHERE id = ?", (until.isoformat(), experiment_id))
        if not practice:
            passed = results[-1].passed
            store.change_status(conn, version["id"], Status.PAPER if passed else Status.FAILED,
                                "Passed every check" if passed else f"Failed: {results[-1].name}", "checks", now)
        return result, results, checks_card(results, period(before), period(result.summary)), {"unseen_period": period(before)}

    return _experiment(conn, config, version, "final", now, run, job_id)


Run = Callable[[int], tuple[Backtest, list[CheckResult], str, dict]]


def _experiment(conn: sqlite3.Connection, config: Config, version: sqlite3.Row, kind: str, now: datetime, run: Run,
                job_id: int | None) -> Outcome:
    """Everything `run` saves appears together at the end, or not at all."""
    practice = config.mode == "sample"
    with conn:
        conn.execute("UPDATE experiments SET status = 'failed', error = 'Interrupted' WHERE version_id = ? AND status = 'running'",
                     (version["id"],))
        experiment_id = conn.execute(
            "INSERT INTO experiments (version_id, kind, is_practice, status, code_version, config, started_at, job_id) "
            "VALUES (?, ?, ?, 'running', ?, ?, ?, ?)",
            (version["id"], kind, practice, code_version(), _settings(config), now.isoformat(), job_id)).lastrowid
    title = f"{'Training' if kind == 'train' else 'Final test'}: {_name(version)}"
    try:
        with conn:
            backtest, results, cards, extra = run(experiment_id)
            report = save_report(backtest, config.database.parent / "reports", now, title, cards,
                                 f"{version['strategy_id']}-v{version['version']}-{kind}",
                                 "chosen by each training round, see below" if kind == "train" else None)
            conn.executemany(
                "INSERT INTO check_results (version_id, experiment_id, stage, check_name, value, pass_mark, passed, checked_at) "
                "VALUES (?, ?, 'enter_paper', ?, ?, ?, ?, ?)",
                [(version["id"], experiment_id, c.name, c.value, c.pass_mark, bool(c.passed), now.isoformat()) for c in results])
            conn.execute("UPDATE experiments SET status = 'done', summary = ?, report_path = ?, finished_at = ? WHERE id = ?",
                         (json.dumps({**backtest.summary, **extra}), str(report.relative_to(config.database.parent)),
                          datetime.now(now.tzinfo).isoformat(), experiment_id))  # The clock again: training takes minutes.
    except BaseException as error:
        with conn:
            conn.execute("UPDATE experiments SET status = 'failed', error = ? WHERE id = ?",
                         (describe(error), experiment_id))
        raise
    return Outcome(store.get_version(conn, version["id"]), backtest, results, report, practice,
                   extra["unseen_period"])


def _save_trials(conn: sqlite3.Connection, experiment_id: int, training: Training) -> None:
    rows = [(experiment_id, 0, n, json.dumps(params), None, json.dumps(training.unseen_results[n]))
            for n, params in enumerate(training.variations)]
    for number, item in enumerate(training.rounds, start=1):
        rows += [(experiment_id, number, n, json.dumps(params), json.dumps(item.train_results[n]),
                  json.dumps(item.test_result) if n == item.best and item.test_result else None)
                 for n, params in enumerate(training.variations)]
    conn.executemany("INSERT INTO experiment_trials VALUES (?, ?, ?, ?, ?, ?)", rows)


def _tried(conn: sqlite3.Connection, config: Config, experiment_id: int) -> list[float]:
    """The latest result of every variation tried so far, in any strategy, including the experiment that is running."""
    rows = conn.execute(
        """SELECT e.version_id, t.params, json_extract(t.test_result, '$.steadiness') AS steadiness
           FROM experiment_trials t JOIN experiments e ON e.id = t.experiment_id
           WHERE t.round = 0 AND e.is_practice = ? AND (e.status = 'done' OR e.id = ?) ORDER BY e.id""",
        (config.mode == "sample", experiment_id))
    latest = {(row["version_id"], row["params"]): row["steadiness"] for row in rows}
    return [value for value in latest.values() if value is not None]


def _settings(config: Config) -> str:
    return json.dumps({"backtest": asdict(config.backtest), "training": asdict(config.training[config.mode]),
                       "benchmark": config.benchmark, "min_turnover_usd": config.min_turnover_usd,
                       "min_price_usd": config.min_price_usd, "min_listed_months": config.min_listed_months}, sort_keys=True)


def _name(version: sqlite3.Row) -> str:
    return f"{version['strategy_id']} version {version['version']}"
