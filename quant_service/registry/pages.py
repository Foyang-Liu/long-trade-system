"""HTML for the strategies pages, and the parts of a report that explain training and checks."""
import json
import sqlite3
from html import escape

from quant_service.html import page, table
from quant_service.registry.checks import FALL, TRADES, CheckResult
from quant_service.registry.store import Status
from quant_service.research.report import params, percent, points
from quant_service.research.trainer import Training

STATUS = {Status.DRAFT: "Draft", Status.TESTING: "Final test", Status.FAILED: "Failed", Status.PAPER: "Paper trial",
          Status.LIVE: "Live", Status.RETIRED: "Retired"}


def checks_card(checks: list[CheckResult]) -> str:
    def show(name: str, value: float | None) -> str:
        if value is None:
            return "-"
        return f"{value:.0f}" if name == TRADES else f"{value:.2f} times" if name == FALL else f"{value:.1%}"
    rows = [[escape(c.name), show(c.name, c.value), ("At most " if c.name == FALL else "Above " if c.pass_mark == 0 else "At least ")
             + show(c.name, c.pass_mark), f'<b class="{"ok" if c.passed else "problem"}">{"Pass" if c.passed else "Fail"}</b>']
            for c in checks]
    passed = sum(c.passed for c in checks)
    return (f'<div class="card"><h2>Pass checks: {passed} of {len(checks)} passed</h2>'
            + table(["Check", "Result", "Needed", ""], rows) + "</div>")


def training_cards(training: Training, checks: list[CheckResult], tried: int) -> str:
    """The checks, what each round chose, and how the nearby variations did."""
    rounds = [[f"{r.train_from} to {r.train_to}", params(training.variations[r.best]),
               "Final choice" if r.test_result is None else f"{r.test_from} to {r.test_to}",
               *(["", ""] if r.test_result is None else
                 [percent(r.test_result["yearly_return"]), percent(r.test_result["index_yearly_return"])])]
              for r in training.rounds]
    nearby = set(training.nearby())
    variations = [[params(values) + (" (chosen)" if values == training.chosen else " (nearby)" if n in nearby else ""),
                   percent(result["yearly_return"]), points(result["above_index"])]
                  for n, (values, result) in enumerate(zip(training.variations, training.unseen_results, strict=True))]
    return (checks_card(checks) + '<div class="card"><h2>Training rounds</h2><p class="soft">Each round chooses values on older years, '
            "then uses them on years it has not seen. The account below plays the unseen periods one after the other. "
            "The results are per year. "
            f"The reserved period, from {training.plan.reserved_start:%Y-%m-%d}, was not used.</p>"
            + table(["Trained on", "Values chosen", "Tested on", "Rule", "Index fund"], rounds, 3)
            + '</div><div class="card"><h2>Every variation on all unseen years</h2><p class="soft">'
            f"{tried} variations have been tried so far, in all strategies. The more are tried, the harder the luck check gets.</p>"
            + table(["Values", "Per year", "Difference from index"], variations, 1) + "</div>")


def strategies_page(versions: list[sqlite3.Row]) -> str:
    rows = [[f'<a href="/strategies/{escape(v["strategy_id"])}">{escape(v["strategy_id"])}</a>', str(v["version"]),
             STATUS[v["status"]], escape(v["idea"])] for v in versions]
    content = (table(["Strategy", "Version", "Status", "Idea"], rows) if rows else
               "No strategies yet. Train a rule with: quant train strategies/us-trend-12m.yaml")
    return page("Strategies", f'<p><a href="/status">Back to status</a></p><h1>Strategies</h1><div class="card">{content}</div>')


def strategy_page(strategy: sqlite3.Row, versions: list[dict]) -> str:
    body = (f'<p><a href="/strategies">All strategies</a></p><h1>{escape(strategy["id"])}</h1><p>{escape(strategy["idea"])}.</p>')
    for version in versions:
        chosen = params(json.loads(version["chosen_params"])) if version["chosen_params"] else "not trained yet"
        runs = [[escape(e["started_at"][:16].replace("T", " ")), "Training" if e["kind"] == "train" else "Final test",
                 {"done": "Done", "running": "Running", "failed": "Stopped"}[e["status"]] + (", practice" if e["is_practice"] else ""),
                 f'<a href="/reports/{e["id"]}">Open report</a>' if e["status"] == "done" else escape(e["error"] or "")]
                for e in version["experiments"]]
        history = [[escape(h["changed_at"][:16].replace("T", " ")), STATUS[h["to_status"]], escape(h["reason"])]
                   for h in version["history"]]
        body += (f'<h2 style="margin-top:28px">Version {version["version"]}: {STATUS[version["status"]]}</h2>'
                 f'<p class="soft">Values chosen by training: {chosen}</p>'
                 + (checks_card(version["checks"]) if version["checks"] else "")
                 + (f'<div class="card"><h2>Runs</h2>{table(["Started (UTC)", "Kind", "Result", ""], runs)}</div>' if runs else "")
                 + f'<div class="card"><h2>Status history</h2>{table(["When (UTC)", "Status", "Reason"], history)}</div>')
    return page(strategy["id"], body)
