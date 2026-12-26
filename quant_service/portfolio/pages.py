"""HTML for the pages with signals and with your portfolio."""
import sqlite3
from collections.abc import Sequence
from html import escape

from quant_service.html import page, table
from quant_service.notifier.texts import FACTORS, fact
from quant_service.portfolio.value import Portfolio

REASONS = {"rule": "Rule", "loss_limit": "Loss limit", "financial_collapse": "Financial collapse"}
STATUS = {"new": "Open", "decided": "Decided", "expired": "Expired"}


def _dollars(value: float | None, sign: bool = False) -> str:
    return "Not known" if value is None else f"{value:{'+' if sign else ''},.2f}"


def signals_page(signals: Sequence[dict], decisions: dict[int, sqlite3.Row]) -> str:
    body = '<p><a href="/status">Back to status</a></p><h1>Signals</h1>'
    if not signals:
        body += '<div class="card">No signals yet. They come from strategies on their paper trial or live, and from early warnings about stocks you own.</div>'
    for signal in signals:
        decision = decisions.get(signal["id"])
        facts = "".join(f"<li>{escape(fact(name, value))}</li>" for name, value in signal["facts"].items()
                        if name.removesuffix("_rank") in FACTORS)
        close = signal["facts"].get("close")
        body += (f'<div class="card"><h2>{signal["action"].capitalize()} {escape(signal["symbol"])}, {escape(signal["name"])}'
                 f'{" (trial)" if signal["is_trial"] else ""}</h2>'
                 f'<p class="soft">Signal {signal["id"]}, {escape(signal["date"])}. {REASONS[signal["reason"]]}'
                 + (f' of {escape(signal["strategy_id"])} version {signal["version"]}' if signal["strategy_id"] else "")
                 + f'. {STATUS[signal["status"]]}' + (f', until {escape(signal["expires_on"])}' if signal["status"] == "new" else "") + ".</p>"
                 + (f"<p>Closing price {_dollars(close)} USD.</p>" if close is not None else "") + f"<ul>{facts}</ul>"
                 + (f'<p>Your decision: {escape(decision["decision"])}. {escape(decision["reasons"])}</p>' if decision else "") + "</div>")
    return page("Signals", body)


def portfolio_page(portfolio: Portfolio, trades: Sequence[sqlite3.Row]) -> str:
    body = '<p><a href="/status">Back to status</a></p><h1>Your portfolio</h1>'
    if not trades:
        return page("Your portfolio", body + '<div class="card">No trades yet. Record one with: uv run quant buy AAPL 10 187.50</div>')
    totals = table([], [["Value now", _dollars(portfolio.value)], ["Paid, with fees", _dollars(portfolio.cost)],
                        ["Gain on what you hold", _dollars(portfolio.gain, True)],
                        ["Gain on what you sold", _dollars(portfolio.realized_gain, True)]], 1)
    rows = [[escape(s.symbol), escape(s.strategy or "Your own idea"), escape(s.opened_on), escape(s.earliest_normal_sell), f"{s.shares:,.6g}",
             _dollars(s.average_price), _dollars(s.price), _dollars(s.value), _dollars(s.gain, True)] for s in portfolio.stocks]
    history = [[str(t["id"]), escape(t["traded_on"]), t["side"].capitalize(), escape(t["symbol"]), f"{t['shares']:,.6g}", _dollars(t["price"]),
                _dollars(t["fees"]), "Voided" if t["voided_at"] else ""] for t in trades]
    body += (f'<div class="card"><h2>In US dollars, without dividends</h2>{totals}</div><div class="card"><h2>What you hold</h2>'
             + (table(["Stock", "From", "Since", "Normal sale from", "Shares", "Average paid", "Price", "Value", "Gain"], rows, 4) if rows
                else "Nothing at the moment.")
             + '</div><div class="card"><h2>Trades</h2>' + table(["No.", "Date", "", "Stock", "Shares", "Price", "Fees", ""], history, 4) + "</div>")
    return page("Your portfolio", body)
