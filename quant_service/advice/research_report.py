"""A research round as you see it, in an email and on a page. The figures come from the service, and you see all of
them, also those of final tests."""
import json
import sqlite3
from collections.abc import Sequence
from html import escape

from quant_service.advice.research import NoteKind, notes, round_jobs
from quant_service.advice.runs import round_cost
from quant_service.calendar import utc_minute
from quant_service.config import PORT, PRACTICE_PORT
from quant_service.html import page, table
from quant_service.jobs.queue import BUSY, JobKind
from quant_service.registry import store
from quant_service.registry.pages import check_needed, check_value
from quant_service.registry.store import ExperimentStatus
from quant_service.research.metrics import shown_returns

PRACTICE_NOTE = "This was practice on the free sample. The results prove nothing, and no strategy changed."
WISH_NOTE = "A new factor needs code, so nothing happens with a wish unless you ask for it."
HEADINGS = {NoteKind.IDEA: "Ideas, written down before any result", NoteKind.LESSON: "Lessons",
            NoteKind.FACTOR_WISH: "Wishes for new factors"}
WHAT = {JobKind.TRAIN: "Training", JobKind.FINAL: "Final test"}


def round_summary(conn: sqlite3.Connection, round_id: int) -> dict:
    row = conn.execute("SELECT * FROM research_rounds WHERE id = ?", (round_id,)).fetchone()
    return {**dict(row), "notes": notes(conn, round_id), "cost_usd": round_cost(conn, round_id),
            "tries": [_try(conn, job) for job in round_jobs(conn, round_id)]}


def all_rounds(conn: sqlite3.Connection) -> list[dict]:
    return [round_summary(conn, row["id"]) for row in conn.execute("SELECT id FROM research_rounds ORDER BY id DESC")]


def _try(conn: sqlite3.Connection, job: sqlite3.Row) -> dict:
    version = store.get_version(conn, job["version_id"])
    run = conn.execute("SELECT * FROM experiments WHERE job_id = ? AND status = ?",
                       (job["id"], ExperimentStatus.DONE)).fetchone()
    facts = {"strategy": version["strategy_id"], "version": version["version"], "kind": JobKind(job["kind"]),
             "experiment_id": run and run["id"], "is_practice": bool(run and run["is_practice"]), "checks": []}
    if run is None:
        return {**facts, "passed": None, "result": "Busy" if job["status"] in BUSY else f"Stopped. {job['error']}"}
    checks, summary = store.checks_of(conn, run["id"]), json.loads(run["summary"])
    failed = sum(not check.passed for check in checks)
    rule, index = shown_returns(summary)
    unit = "over the whole period" if summary["is_short"] else "a year"
    return {**facts, "passed": not failed,
            "result": f"Rule {rule:+.1%} {unit}, index fund {index:+.1%}. "
                      + (f"Failed {failed} of" if failed else "Passed all") + f" {len(checks)} checks",
            "checks": [f"{'Pass' if c.passed else 'Fail'}: {c.name}: {check_value(c.name, c.value)}. "
                       f"Needed: {check_needed(c)}" for c in checks]}


def round_email(summary: dict) -> tuple[str, str]:
    parts = [_opening(summary)]
    if summary["report"]:
        parts.append(f"Report by the Researcher\n  {summary['report']}")
    if summary["tries"]:
        lines = ["What it tried, with the service's own figures"]
        for t in summary["tries"]:
            lines += [f"  {WHAT[t['kind']]} of {t['strategy']} version {t['version']}: {t['result']}",
                      *(f"    {check}" for check in t["checks"])]
        parts.append("\n".join(lines))
    for kind, texts in _by_kind(summary["notes"]):
        parts.append("\n".join([HEADINGS[kind], *(f"  {text}" for text in texts)]))
    if any(t["is_practice"] for t in summary["tries"]):
        parts.append(PRACTICE_NOTE)
    port = PRACTICE_PORT if summary["is_practice"] else PORT
    parts.append(f"Cost: {summary['cost_usd']:.2f} USD\nAll rounds: http://localhost:{port}/research")
    return _subject(summary), "\n\n".join(parts) + "\n"


def _subject(summary: dict) -> str:
    finals = [t["passed"] for t in summary["tries"] if t["kind"] == JobKind.FINAL and t["passed"] is not None]
    trained = len({(t["strategy"], t["version"]) for t in summary["tries"] if t["kind"] == JobKind.TRAIN})
    result = f"final test {'passed' if finals[-1] else 'failed'}" if finals else "no final test"
    ending = " (not finished)" if summary["unfinished_because"] else ""
    return f"{_title(summary)}{ending}: {trained} {'rule' if trained == 1 else 'rules'} trained, {result}"


def _opening(summary: dict) -> str:
    if summary["unfinished_because"]:
        return (f"The Researcher did not finish this round. {summary['unfinished_because'].rstrip('.')}. "
                "This is what it did.")
    return "The Researcher finished this round."


def _title(summary: dict) -> str:
    return f"{'Practice' if summary['is_practice'] else 'Research'} round {summary['name']}"


def _by_kind(saved: Sequence[dict]) -> list[tuple[NoteKind, list[str]]]:
    found = []
    for kind in NoteKind:
        texts = [note["text"] + "".join(f" {link}" for link in note["sources"])
                 for note in saved if note["kind"] == kind]
        if texts:
            found.append((kind, [*texts, WISH_NOTE] if kind == NoteKind.FACTOR_WISH else texts))
    return found


def research_page(rounds: Sequence[dict]) -> str:
    body = '<p><a href="/status">Back to status</a></p><h1>Research rounds</h1>'
    if not rounds:
        body += ('<div class="card">No rounds yet. They start on the first weekend of a month, once the full price '
                 "history is there and the AI agents run.</div>")
    return page("Research rounds", body + "".join(_round_card(summary) for summary in rounds))


def _round_card(summary: dict) -> str:
    opening = (_opening(summary) if summary["closed_at"]
               else f"This round is open until {utc_minute(summary['ends_at'])} UTC.")
    tries = [[f'<a href="/strategies/{escape(t["strategy"])}">{escape(t["strategy"])}</a> version {t["version"]}',
              f'<a href="/reports/{t["experiment_id"]}">{WHAT[t["kind"]]}</a>' if t["experiment_id"] else WHAT[t["kind"]],
              f'<span style="white-space:normal">{"<br>".join(map(escape, [t["result"], *t["checks"]]))}</span>'] for t in summary["tries"]]
    return (f'<div class="card"><h2>{escape(_title(summary))}</h2><p>{escape(opening)}</p>'
            + (f"<p>{escape(summary['report'])}</p>" if summary["report"] else "")
            + (table(["Rule", "What", "Result"], tries) if tries else "")
            + "".join(f"<h3>{HEADINGS[kind]}</h3>" + "".join(f"<p>{escape(text)}</p>" for text in texts)
                      for kind, texts in _by_kind(summary["notes"]))
            + (f'<p class="soft">{PRACTICE_NOTE}</p>' if any(t["is_practice"] for t in summary["tries"]) else "")
            + f'<p class="soft">Started {utc_minute(summary["started_at"])} UTC. '
              f'Cost: {summary["cost_usd"]:.2f} USD</p></div>')
