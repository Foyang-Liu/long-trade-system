"""HTML for the strategies pages, and the parts of a report that explain training and checks."""
import json
import sqlite3
from collections.abc import Mapping
from html import escape
from types import MappingProxyType

from quant_service.calendar import utc_minute
from quant_service.html import page, table
from quant_service.registry.checks import FALL, RESERVED, TRADES, CheckResult
from quant_service.registry.lifecycle import BEHIND, DATA, IN_RANGE, MONTHS, POSITIONS
from quant_service.registry.lifecycle import FALL as LIVE_FALL
from quant_service.registry.store import ExperimentStatus, Status
from quant_service.research.metrics import shown_returns
from quant_service.research.report import params, percent, points
from quant_service.research.trainer import Training
from quant_service.scanner.model import Performance

STATUS = {Status.DRAFT: "Draft", Status.TESTING: "Final test", Status.FAILED: "Failed", Status.PAPER: "Paper trial",
          Status.LIVE: "Live", Status.RETIRED: "Retired"}
EXPERIMENT = {ExperimentStatus.DONE: "Done", ExperimentStatus.RUNNING: "Running", ExperimentStatus.FAILED: "Stopped"}


def check_value(name: str, value: float | None) -> str:
    if value is None:
        return "-"
    return f"{value:.0f}" if name == TRADES else f"{value:.2f} times" if name == FALL else f"{value:.1%}"


def check_needed(check: CheckResult) -> str:
    words = "At most" if check.name == FALL else "Above" if check.pass_mark == 0 else "At least"
    return f"{words} {check_value(check.name, check.pass_mark)}"


def checks_card(checks: list[CheckResult], unseen: str, reserved: str = "") -> str:
    """`unseen` and `reserved` are the periods that the checks looked at."""
    def rows(group: list[CheckResult]) -> str:
        return table(["Check", "Result", "Needed", ""], [
            [escape(c.name), check_value(c.name, c.value), check_needed(c),
             f'<b class="{"ok" if c.passed else "problem"}">{"Pass" if c.passed else "Fail"}</b>']
            for c in group])

    final = [c for c in checks if c.name == RESERVED]
    passed = sum(c.passed for c in checks)
    return (f'<div class="card"><h2>Pass checks: {passed} of {len(checks)} passed</h2>'
            f'<p class="soft">From training, on the unseen years {escape(unseen)}:</p>'
            + rows([c for c in checks if c.name != RESERVED])
            + (f'<p class="soft">From the final test, on the reserved years {escape(reserved)}:</p>' + rows(final) if final else "")
            + "</div>")


def training_cards(training: Training, checks: list[CheckResult], tried: int) -> str:
    """The checks, what each round chose, and how the nearby variations did."""
    rounds = [[f"{r.train_from} to {r.train_to}", params(training.variations[r.best]),
               "Final choice" if r.test_result is None else f"{r.test_from} to {r.test_to}",
               *(["", ""] if r.test_result is None else
                 [percent(value) for value in shown_returns(r.test_result)])]
              for r in training.rounds]
    nearby = set(training.nearby())
    variations = [[params(values) + (" (chosen)" if values == training.chosen else " (nearby)" if n in nearby else ""),
                   percent(result["yearly_return"]), points(result["above_index"])]
                  for n, (values, result) in enumerate(zip(training.variations, training.unseen_results, strict=True))]
    return (checks_card(checks, period(training.unseen.summary)) + '<div class="card"><h2>Training rounds</h2><p class="soft">Each round chooses values on older years, '
            "then uses them on years it has not seen. The account below plays the unseen periods one after the other. "
            f"The results are {'for each whole test period' if training.rounds[0].test_result['is_short'] else 'per year'}. "
            f"The reserved period, from {training.plan.reserved_start:%Y-%m-%d}, was not used.</p>"
            + table(["Trained on", "Values chosen", "Tested on", "Rule", "Index fund"], rounds, 3)
            + '</div><div class="card"><h2>Every variation on all unseen years</h2><p class="soft">'
            f"{tried} variations have been tried so far, in all strategies. The more are tried, the harder the luck check gets.</p>"
            + table(["Values", "Per year", "Difference from index"], variations, 1) + "</div>")


def period(summary: dict) -> str:
    return f"{summary['start']} to {summary['end']}"


def _periods(experiments: list[sqlite3.Row]) -> tuple[str, str]:
    """What the newest training and the newest final test looked at. Runs are listed from new to old."""
    newest = {kind: next((period(json.loads(e["summary"])) for e in experiments if e["kind"] == kind and e["status"] == ExperimentStatus.DONE), "")
              for kind in ("train", "final")}
    return newest["train"], newest["final"]


def strategies_page(versions: list[sqlite3.Row]) -> str:
    rows = [[f'<a href="/strategies/{escape(v["strategy_id"])}">{escape(v["strategy_id"])}</a>', str(v["version"]),
             STATUS[v["status"]], escape(v["idea"])] for v in versions]
    content = (table(["Strategy", "Version", "Status", "Idea"], rows) if rows else
               "No strategies yet. Train a rule with: quant train strategies/us-trend-12m.yaml")
    return page("Strategies", f'<p><a href="/status">Back to status</a></p><h1>Strategies</h1><div class="card">{content}</div>')


def model_card(model: Performance, checks: list[CheckResult]) -> str:
    """The simulated account of a version that is, or was, on trial or live."""
    first, last = model.values.iloc[0], model.values.iloc[-1]
    def change(column: str) -> str:
        return f"{last[column] / first[column] - 1:+.1%}"
    totals = [["Since", f"{model.values.index[0]:%Y-%m-%d}"], ["Newest day", f"{model.values.index[-1]:%Y-%m-%d}"],
              ["Model portfolio", change("value")], ["Index fund", change("index_value")], ["Cash", f"{last['cash'] / last['value']:.0%}"]]
    positions = [[escape(p["symbol"]), escape(p["opened_on"]), escape(p["closed_on"] or "Still held"),
                  "-" if p["closed_on"] is None else percent(p["proceeds"] / p["cost"] - 1), escape((p["close_reason"] or "").replace("_", " "))]
                 for p in model.positions[:100]]
    def show(name: str, value: float) -> str:
        return percent(value) if name in (IN_RANGE, LIVE_FALL, BEHIND) else f"{value:.1f}" if name == MONTHS else f"{value:.0f}"
    def needed(check: CheckResult) -> str:
        return f"{'At most' if check.name in (DATA, LIVE_FALL) else 'At least'} {show(check.name, check.pass_mark)}"
    progress = [[escape(c.name), show(c.name, c.value), needed(c), f'<b class="{"ok" if c.passed else "warning"}">{"Yes" if c.passed else "Not yet"}</b>'
                 if c.name in (MONTHS, POSITIONS, DATA, IN_RANGE) else f'<b class="{"ok" if c.passed else "problem"}">{"Pass" if c.passed else "Fail"}</b>']
                for c in checks]
    return (f'<div class="card"><h2>Model portfolio</h2><p class="soft">A pretend account that follows the rule exactly.</p>{table([], totals, 1)}'
            + (table(["Stock", "Bought", "Sold", "Result", "Why sold"], positions) if positions else "<p>Nothing bought yet.</p>") + "</div>"
            + (f'<div class="card"><h2>Is it good enough?</h2>{table(["Check", "Now", "Needed", ""], progress)}</div>' if checks else ""))


def strategy_page(strategy: sqlite3.Row, versions: list[dict], models: Mapping[int, tuple[Performance, list[CheckResult]]] = MappingProxyType({})) -> str:
    body = (f'<p><a href="/strategies">All strategies</a></p><h1>{escape(strategy["id"])}</h1><p>{escape(strategy["idea"])}.</p>')
    for version in versions:
        chosen = params(json.loads(version["chosen_params"])) if version["chosen_params"] else "not trained yet"
        runs = [[escape(utc_minute(e["started_at"])), "Training" if e["kind"] == "train" else "Final test",
                 EXPERIMENT[e["status"]] + (", practice" if e["is_practice"] else ""),
                 f'<a href="/reports/{e["id"]}">Open report</a>' if e["status"] == ExperimentStatus.DONE else escape(e["error"] or "")]
                for e in version["experiments"]]
        history = [[escape(utc_minute(h["changed_at"])), STATUS[h["to_status"]], escape(h["reason"])]
                   for h in version["history"]]
        body += (f'<h2 style="margin-top:28px">Version {version["version"]}: {STATUS[version["status"]]}</h2>'
                 f'<p class="soft">Values chosen by training: {chosen}</p>'
                 + (model_card(*models[version["id"]]) if version["id"] in models else "")
                 + (checks_card(version["checks"], *_periods(version["experiments"])) if version["checks"] else "")
                 + (f'<div class="card"><h2>Runs</h2>{table(["Started (UTC)", "Kind", "Result", ""], runs)}</div>' if runs else "")
                 + f'<div class="card"><h2>Status history</h2>{table(["When (UTC)", "Status", "Reason"], history)}</div>')
    return page(strategy["id"], body)
