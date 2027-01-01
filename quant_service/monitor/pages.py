"""HTML for the status page and the stock page."""
from collections.abc import Sequence
from html import escape

import pandas as pd

from quant_service.calendar import utc_minute
from quant_service.html import page, table
from quant_service.monitor.checks import Check, Level, overall

LABELS = {Level.OK: "OK", Level.WARNING: "Warning", Level.PROBLEM: "Problem"}
HEADLINES = {Level.OK: "Everything is working", Level.WARNING: "Working, with warnings", Level.PROBLEM: "Something needs attention"}

def _search(symbol: str = "", as_of: str = "") -> str:
    return (f'<form action="/stock"><label for="symbol">Symbol<input id="symbol" name="symbol" required value="{escape(symbol)}"></label>'
            f'<label for="as_of">As known on<input id="as_of" name="as_of" type="date" value="{escape(as_of)}"></label>'
            "<button>Show</button></form>")


def status_page(checks: list[Check], facts: dict, runs: list, issues: list, now: str, alerts: Sequence = (), scans: Sequence = ()) -> str:
    state = overall(checks)
    check_rows = "".join(f'<tr><td>{escape(c.name)}</td><td><b class="{c.status}">{LABELS[c.status]}</b></td>'
                         f'<td class="wide">{escape(c.detail)}</td></tr>' for c in checks)
    run_rows = [[escape(utc_minute(r["started_at"])), escape(r["date"]), escape(r["status"]),
                 f"{r['rows_saved']:,}"] for r in runs]
    issue_rows = [[escape(i["symbol"] or ""), escape(i["detail"])] for i in issues]
    body = (f'<h1>Trading service status</h1><div class="card banner {state}">{HEADLINES[state]}'
            f"<p>Checked at {escape(now)} UTC. This page refreshes every minute.</p></div>"
            f'<div class="card"><h2>Checks</h2><table>{check_rows}</table></div>'
            + _alerts(alerts)
            + '<p><a href="/signals">Signals</a> &nbsp; <a href="/portfolio">Your portfolio</a> &nbsp; <a href="/strategies">Strategies</a> &nbsp; <a href="/research">Research rounds</a></p>'
            f'<div class="card"><h2>Look up a stock</h2>{_search()}</div>'
            f'<div class="card"><h2>What is stored</h2>{table([], [[k, v] for k, v in facts.items()], 1)}</div>')
    if issue_rows:
        body += f'<div class="card"><h2>Open data issues</h2>{table(["Stock", "Issue"], issue_rows)}</div>'
    if scans:
        body += ('<div class="card"><h2>Latest daily scans</h2>'
                 + table(["Day", "Signals"], [[escape(s["date"]), str(s["signals"]) if s["sent"] else "Caught up later, no signals"] for s in scans]) + "</div>")
    if run_rows:
        body += ('<div class="card"><h2>Latest downloads</h2>'
                 f'{table(["Started (UTC)", "Data for", "Result", "Rows saved"], run_rows, 3)}</div>')
    return page("Trading service status", body, refresh=True)


def _alerts(alerts: Sequence) -> str:
    """Open problems, and how to stop their reminders."""
    rows = [[str(a["id"]), escape(a["check_name"]), escape(utc_minute(a["opened_at"])), "Yes" if a["seen_at"] else "No"]
            for a in alerts if a["level"] == Level.PROBLEM]
    return (f'<div class="card"><h2>Open problems</h2>{table(["No.", "Check", "Since (UTC)", "Seen"], rows)}'
            '<p class="soft">You get a reminder every day. To stop it: uv run quant seen NUMBER</p></div>' if rows else "")


def _money(value: float) -> str:
    if pd.isna(value):
        return "-"
    for size, unit in ((1e9, "bn"), (1e6, "m")):
        if abs(value) >= size:
            return f"{value / size:,.1f} {unit}"
    return f"{value:,.0f}"


def stock_page(symbol: str, name: str | None, as_of: str, prices: pd.DataFrame, reports: pd.DataFrame) -> str:
    body = f'<p><a href="/status">Back to status</a></p><h1>{escape(name or "Stock not found")}</h1>{_search(symbol, as_of)}'
    if name is None:
        return page("Stock not found", body + f'<div class="card">No stock with symbol {escape(symbol)} is stored.</div>')
    price_rows = [[r.date, f"{r.open:,.2f}", f"{r.high:,.2f}", f"{r.low:,.2f}", f"{r.close:,.2f}", f"{r.volume:,.0f}"]
                  for r in prices.iloc[::-1].itertuples()]
    report_rows = [[r.period_end, r.known_at, _money(r.revenue), _money(r.net_income),
                    "-" if pd.isna(r.eps) else f"{r.eps:,.2f}", _money(r.shares_outstanding), _money(r.total_debt)]
                   for r in reports.iloc[::-1].itertuples()]
    body += (f'<p class="soft">Everything below is shown as it was known on {escape(as_of)}, in US dollars.</p>'
             '<div class="card"><h2>Quarterly reports</h2>'
             + table(["Quarter ended", "Public since", "Revenue", "Net income", "Per share", "Shares", "Debt"], report_rows, 2)
             + '</div><div class="card"><h2>Daily prices</h2>'
             + table(["Date", "Open", "High", "Low", "Close", "Volume"], price_rows, 1) + "</div>")
    return page(f"{symbol} as known on {as_of}", body)
