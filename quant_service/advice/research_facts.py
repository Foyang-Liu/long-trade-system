"""What the Researcher gets to see. Nothing about your holdings, trades or signals.

Of a final test it learns only whether the rule passed. With the figures it would slowly learn what worked in the
reserved years, and they would no longer be a fair test.
"""
import json
import sqlite3
from datetime import datetime

from quant_service.advice.briefing import BACKTEST, model_facts
from quant_service.advice.research import is_busy, notes, open_round, round_jobs, what_is_left
from quant_service.config import Config
from quant_service.notifier.texts import FACTORS
from quant_service.registry import store
from quant_service.registry.checks import FALL
from quant_service.registry.store import ExperimentStatus
from quant_service.roles import Role
from quant_service.rules.spec import MAX_COMBINATIONS, MAX_CONDITIONS, MAX_PARAMS, MIN_HOLDING_MONTHS

MOST_VERSIONS, MOST_ROUNDS = 30, 12  # The newest ones, so that the briefing stays short.
EXAMPLE = """strategy: us-example            # small letters, digits and -. The same name again makes the next version
market: US
idea: One sentence on why this should work
min_holding_months: 3
max_positions: 20              # equal weight
confirm_days: 5                # conditions must hold for this many trading days in a row
rank_by: return_12m_rank       # which to pick when more stocks qualify than there is room for. Highest first
buy_when:
  all:
    - { factor: return_12m_rank, op: ">=", value: { param: buy_rank } }
    - { factor: price_vs_avg_200d, op: ">", value: 0 }
sell_when:
  any:
    - { factor: return_12m_rank, op: "<", value: 0.5 }
params:                        # training tries every combination and chooses one. Leave this out if no value is open
  buy_rank: { choices: [0.80, 0.85, 0.90], default: 0.90 }
"""


def research_briefing(conn: sqlite3.Connection, config: Config, now: datetime) -> dict:
    """`round` is None if no round is open."""
    marks = config.pass_marks
    return {
        "round": _round(conn, now),
        "rule_format": {
            "example": EXAMPLE, "factors": FACTORS,
            "ranks": "Every factor also exists with _rank at the end: 0 is the lowest of all allowed stocks, 1 the "
                     "highest. Changes and ratios are fractions: 0.10 is 10%.",
            "limits": {"min_holding_months": MIN_HOLDING_MONTHS, "conditions": MAX_CONDITIONS, "params": MAX_PARAMS,
                       "combinations_of_params": MAX_COMBINATIONS},
            "allowed_stocks": {"min_price_usd": config.min_price_usd, "min_turnover_usd_a_day": config.min_turnover_usd,
                               "min_listed_months": config.min_listed_months}},
        "pass_marks_on_unseen_years": {
            "yearly_return_above_index_at_least": marks.yearly_return_above_index,
            "share_of_12_month_periods_ahead_at_least": marks.share_of_12_month_periods_ahead,
            "worst_fall_compared_with_index_at_most": marks.worst_fall_compared_with_index,
            "closed_trades_at_least": marks.closed_trades,
            "every_neighbour_of_the_chosen_params_above_index": True,
            "confidence_that_it_is_not_luck_at_least": marks.confidence_not_luck},
        "strategies": [_version_facts(conn, row["id"]) for row in conn.execute(
            "SELECT id FROM strategy_versions ORDER BY id DESC LIMIT ?", (MOST_VERSIONS,))],
        "earlier_rounds": [_earlier(conn, row) for row in conn.execute(
            "SELECT * FROM research_rounds WHERE status = 'closed' ORDER BY id DESC LIMIT ?", (MOST_ROUNDS,))],
    }


def experiment_facts(conn: sqlite3.Connection, experiment_id: int) -> dict | None:
    """A training run in short, or whether a final test was passed. None if there is no such experiment."""
    row = conn.execute("SELECT e.*, v.strategy_id, v.version FROM experiments e JOIN strategy_versions v "
                       "ON v.id = e.version_id WHERE e.id = ?", (experiment_id,)).fetchone()
    if row is None:
        return None
    facts = {name: row[name] for name in ("id", "version_id", "kind", "status")}
    facts |= {"strategy": row["strategy_id"], "version": row["version"], "is_practice": bool(row["is_practice"])}
    if row["status"] != ExperimentStatus.DONE:
        return facts if row["kind"] == "final" else {**facts, "error": row["error"]}
    checks = store.checks_of(conn, experiment_id)
    if row["kind"] == "final":
        return {**facts, "result": "passed" if all(check.passed for check in checks) else "failed"}
    summary = json.loads(row["summary"])
    trials = [{"round": t["round"], "params": json.loads(t["params"]), "result": json.loads(t["test_result"])}
              for t in conn.execute("SELECT round, params, test_result FROM experiment_trials WHERE experiment_id = ? "
                                    "AND test_result IS NOT NULL ORDER BY round, trial_no", (experiment_id,))]

    def shown(trial: dict) -> dict:
        names = ("yearly_return", "index_yearly_return", "above_index")
        return {"params": trial["params"], **{name: _short(trial["result"].get(name)) for name in names}}
    return {
        **facts, "chosen_params": summary["chosen_params"],
        "on_unseen_years": {name: _short(summary.get(name)) for name in BACKTEST},
        "checks": [{"name": c.name, "value": _short(c.value), "at_most" if c.name == FALL else "at_least": c.pass_mark,
                    "passed": c.passed} for c in checks],
        "variations_tried_in_all_strategies": summary["variations_tried"],
        "each_variation_on_all_unseen_years": [shown(trial) for trial in trials if trial["round"] == 0],
        "chosen_values_in_each_test_period": [shown(trial) for trial in trials if trial["round"] > 0],
    }


def _round(conn: sqlite3.Connection, now: datetime) -> dict | None:
    current = open_round(conn)
    if current is None:
        return None
    done = [{**dict(job), "experiment_id": _experiment_of(conn, job["id"])} for job in round_jobs(conn, current["id"])]
    newest = next((e["experiment_id"] for e in reversed(done) if e["experiment_id"]), None)
    return {"id": current["id"], "name": current["name"], "is_practice": bool(current["is_practice"]), "started_at": current["started_at"],
            "ends_at": current["ends_at"], "is_busy": is_busy(conn, current["id"]),
            "left": what_is_left(conn, current, now), "notes": notes(conn, current["id"]),
            "training_runs_and_final_tests": done, "newest_result": newest and experiment_facts(conn, newest)}


def _experiment_of(conn: sqlite3.Connection, job_id: int) -> int | None:
    """The last one, because a job that was cut off starts a new one."""
    return conn.execute("SELECT MAX(id) FROM experiments WHERE job_id = ?", (job_id,)).fetchone()[0]


def _version_facts(conn: sqlite3.Connection, version_id: int) -> dict:
    version = store.get_version(conn, version_id)
    rule = {name: value for name, value in json.loads(version["rule"]).items() if name not in ("strategy", "market")}
    newest = {run["kind"]: experiment_facts(conn, run["id"]) for run in reversed(store.experiments(conn, version_id))
              if run["status"] == ExperimentStatus.DONE}
    training, final = newest.get("train"), newest.get("final")
    change = conn.execute("SELECT * FROM strategy_status_history WHERE version_id = ? ORDER BY id DESC LIMIT 1",
                          (version_id,)).fetchone()
    return {
        "version_id": version_id, "strategy": version["strategy_id"], "version": version["version"],
        "status": version["status"],
        # Your own words may say something about what you hold.
        "last_change": None if change["changed_by"] == Role.OWNER else change["reason"],
        "made_by": store.created_by(conn, version_id), "rule": rule,
        "training": training and {
            "experiment_id": training["id"], "is_practice": training["is_practice"], "chosen_params": training["chosen_params"],
            **training["on_unseen_years"],
            "failed_checks": [check["name"] for check in training["checks"] if not check["passed"]]},
        "final_test": final and {name: final[name] for name in ("result", "is_practice")}, "model_portfolio": model_facts(conn, version_id)}


def _earlier(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    return {"is_practice": bool(row["is_practice"]),
            **{name: row[name] for name in ("name", "report", "unfinished_because")},
            "notes": [{name: note[name] for name in ("kind", "version_id", "text")} for note in notes(conn, row["id"])]}


def _short(value: object) -> object:
    return round(value, 4) if isinstance(value, float) else value
