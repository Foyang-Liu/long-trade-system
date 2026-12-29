"""HTML for the pages with signals and with your portfolio."""
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from html import escape

from pydantic import ValidationError

from quant_service.html import page, table
from quant_service.notifier.texts import FACTORS, fact
from quant_service.portfolio import PortfolioError
from quant_service.portfolio.value import Portfolio
from quant_service.rules.engine import Side

REASONS = {"rule": "Rule", "loss_limit": "Loss limit", "financial_collapse": "Financial collapse"}
STATUS = {"new": "Open", "decided": "Decided", "expired": "Expired"}


def _dollars(value: float | None, sign: bool = False) -> str:
    return "Not known" if value is None else f"{value:{'+' if sign else ''},.2f}"


@dataclass(frozen=True)
class Rejected:
    """A form that could not be saved, so that you can correct it instead of typing it again."""
    signal_id: int
    problem: str
    values: Mapping[str, str]


def explain(error: ValidationError | PortfolioError) -> str:
    if isinstance(error, ValidationError):
        first = error.errors()[0]
        return f"{str(first['loc'][-1]).capitalize().replace('_', ' ')}: {first['msg']}"
    return str(error)


def signals_page(signals: Sequence[dict], decisions: Mapping[int, sqlite3.Row], reviews: Mapping[int, dict],
                 usual: Mapping[str, str],
                 note: str = "", rejected: Rejected | None = None) -> str:
    """`usual` holds the date and fee that the form starts with."""
    body = '<p><a href="/status">Back to status</a></p><h1>Signals</h1>'
    if note:
        body += f'<div class="card"><b class="ok">{escape(note)}</b></div>'
    if not signals:
        body += ('<div class="card">No signals yet. They come from strategies on their paper trial or live, and from '
                 'early warnings about stocks you own.</div>')
    for signal in signals:
        decision, review = decisions.get(signal["id"]), reviews.get(signal["id"])
        facts = "".join(f"<li>{escape(fact(name, value))}</li>" for name, value in signal["facts"].items()
                        if name.removesuffix("_rank") in FACTORS)
        close = signal["facts"].get("close")
        problem = rejected if rejected and rejected.signal_id == signal["id"] else None
        body += (f'<div class="card" id="signal-{signal["id"]}"><h2>{signal["action"].capitalize()} '
                 f'{escape(signal["symbol"])}, {escape(signal["name"])}'
                 f'{" (trial)" if signal["is_trial"] else ""}</h2>'
                 f'<p class="soft">Signal {signal["id"]}, {escape(signal["date"])}. {REASONS[signal["reason"]]}'
                 + (f' of {escape(signal["strategy_id"])} version {signal["version"]}' if signal["strategy_id"] else "")
                 + f'. {STATUS[signal["status"]]}' + (f', until {escape(signal["expires_on"])}'
                                                      if signal["status"] == "new" else "") + ".</p>"
                 + (f"<p>Closing price {_dollars(close)} USD.</p>" if close is not None else "") + f"<ul>{facts}</ul>"
                 + (_review(review) if review else "")
                 + (f'<p>Your decision: {escape(decision["decision"])}. {escape(decision["reasons"])}</p>'
                    if decision else "")
                 + (f'<p><b class="problem">Not saved. {escape(problem.problem)}</b></p>' if problem else "")
                 + (_record_forms(signal, problem.values if problem else {}, usual, bool(problem))
                    if signal["status"] != "decided" else "")
                 + "</div>")
    return page("Signals", body)


def _review(review: dict) -> str:
    def link(source: str | None) -> str:
        return f' <a href="{escape(source)}" rel="noreferrer">Source</a>' if source else ""

    def lines(title: str, reasons: Sequence[dict]) -> str:
        items = "".join(f"<li>{escape(r['text'])}{link(r['source'])}</li>" for r in reasons)
        return f"<p>{title}</p><ul>{items}</ul>" if reasons else ""
    proof = review["proof"]
    reason = f" ({review['skip_reason'].replace('_', ' ')})" if review["skip_reason"] else ""
    return (f"<p><b>The Trader's advice: {review['verdict']}{reason}.</b> {escape(review['summary'])}</p>"
            + (f"<p>Proof: {escape(proof['text'])} The page says: "
               f"\"{escape(proof['quote'])}\"{link(proof['source'])}</p>"
               if proof else "")
            + lines("For:", review["reasons_for"]) + lines("Against:", review["reasons_against"])
            + f"<p>Wrong if: {escape(review['would_prove_it_wrong'])}</p>")


def _record_forms(signal: dict, values: Mapping[str, str], usual: Mapping[str, str], is_open: bool) -> str:
    def field(name: str, label: str, kind: str, start: str = "", extra: str = "") -> str:
        name_id = f"{name}-{signal['id']}"
        return (f'<label for="{name_id}">{label}<input id="{name_id}" name="{name}" type="{kind}" required '
                f'value="{escape(values.get(name, start))}"{extra}></label>')
    number = ' step="any" min="0"'
    done = "bought" if signal["action"] == Side.BUY else "sold"
    return (f'<details{" open" if is_open else ""}><summary>Record what you did</summary>'
            f'<form method="post" '
            f'action="/signals/{signal["id"]}/trade">{field("shares", "Shares", "number", extra=number)}'
            f'{field("price", "Price per share, USD", "number", extra=number)}'
            f'{field("fee", "Fee, USD", "number", usual["fee"], number)}'
            f'{field("traded_on", "Date", "date", usual["traded_on"])}<button>I {done} it</button></form>'
            f'<form method="post" '
            f'action="/signals/{signal["id"]}/skip">{field("reasons", "Why not", "text", extra=" maxlength=500")}'
            '<button class="quiet">I skip it</button></form>'
            '<p class="soft">This only records it. No order is placed.</p></details>')


def portfolio_page(portfolio: Portfolio, trades: Sequence[sqlite3.Row]) -> str:
    body = '<p><a href="/status">Back to status</a></p><h1>Your portfolio</h1>'
    if not trades:
        return page("Your portfolio", body + '<div class="card">No trades yet. Record one on the <a '
                                             'href="/signals">signals page</a>, or with: uv run quant buy AAPL 10 '
                                             '187.50</div>')
    totals = table([], [["Value now", _dollars(portfolio.value)], ["Paid, with fees", _dollars(portfolio.cost)],
                        ["Gain on what you hold", _dollars(portfolio.gain, True)],
                        ["Gain on what you sold", _dollars(portfolio.realized_gain, True)]], 1)
    rows = [[escape(s.symbol), escape(s.strategy or "Your own idea"), escape(s.opened_on),
             escape(s.earliest_normal_sell), f"{s.shares:,.6g}",
             _dollars(s.average_price), _dollars(s.price), _dollars(s.value), _dollars(s.gain, True)]
            for s in portfolio.stocks]
    history = [[str(t["id"]), escape(t["traded_on"]), t["side"].capitalize(), escape(t["symbol"]),
                f"{t['shares']:,.6g}", _dollars(t["price"]),
                _dollars(t["fees"]), "Voided" if t["voided_at"] else ""] for t in trades]
    body += (f'<div class="card"><h2>In US dollars, without dividends</h2>{totals}</div><div class="card"><h2>What '
             f'you hold</h2>'
             + (table(["Stock", "From", "Since", "Normal sale from", "Shares", "Average paid", "Price", "Value",
                       "Gain"], rows, 4) if rows
                else "Nothing at the moment.")
             + '</div><div class="card"><h2>Trades</h2>' + table(["No.", "Date", "", "Stock", "Shares", "Price", "Fees",
                                                                  ""], history, 4) + "</div>")
    return page("Your portfolio", body)
