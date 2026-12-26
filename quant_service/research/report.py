"""Saves a backtest as a web page, two CSV files and a JSON summary."""
import json
from datetime import datetime
from html import escape
from pathlib import Path

import pandas as pd

from quant_service.html import page, table
from quant_service.research.backtest import Backtest
from quant_service.research.metrics import shown_returns, yearly_table
from quant_service.rules.engine import SellReason

STYLE = """<style>:root{--rule:light-dark(#257de0,#338ced);--index:light-dark(#f47230,#e76624)}
.figures{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:18px}.figures b{display:block;font-size:26px}
.key{display:flex;gap:18px;font-size:14px}.key i{display:inline-block;width:18px;height:3px;margin-right:6px;vertical-align:middle}
#chart{width:100%;height:320px;display:block;touch-action:pan-y}#tip{font-size:14px;min-height:22px;color:var(--soft)}
li{margin:6px 0}details{margin-top:16px}</style>"""

SCRIPT = """<script>{
const data=JSON.parse(document.getElementById('data').textContent),svg=document.getElementById('chart'),tip=document.getElementById('tip');
const css=n=>`var(--${n})`,money=v=>'$'+Math.round(v).toLocaleString('en-US'),n=data.days.length;let x,W;
const el=(t,a,s)=>{const e=document.createElementNS('http://www.w3.org/2000/svg',t);for(const k in a)e.setAttribute(k,a[k]);if(s)e.textContent=s;svg.append(e);return e};
function draw(){W=svg.clientWidth;const H=320,L=66,R=14,T=12,B=28,all=[...data.rule,...data.index],lo=Math.min(...all),hi=Math.max(...all);
svg.replaceChildren();x=i=>L+i/(n-1)*(W-L-R);const y=v=>T+(hi-v)/(hi-lo||1)*(H-T-B);
const raw=(hi-lo)/4||1,p=10**Math.floor(Math.log10(raw)),step=[1,2,5,10].map(k=>k*p).find(k=>k>=raw);
for(let v=Math.ceil(lo/step)*step;v<=hi;v+=step){el('path',{d:`M${L} ${y(v)}H${W-R}`,stroke:css('line')});el('text',{x:L-8,y:y(v)+4,'text-anchor':'end','font-size':13,fill:css('soft')},money(v))}
let last=-99;data.days.forEach((d,i)=>{if(i&&d.slice(0,4)!==data.days[i-1].slice(0,4)&&x(i)-last>56&&x(i)<W-40){last=x(i);el('text',{x:last,y:H-8,'font-size':13,fill:css('soft')},d.slice(0,4))}});
for(const s of ['index','rule'])el('path',{d:'M'+data[s].map((v,i)=>x(i).toFixed(1)+' '+y(v).toFixed(1)).join('L'),fill:'none',stroke:css(s),'stroke-width':2,'stroke-linejoin':'round'});
hair=el('path',{stroke:css('soft'),visibility:'hidden'});}
let hair;const show=i=>{hair.setAttribute('d',`M${x(i)} 12V292`);hair.setAttribute('visibility','visible');tip.textContent=`${data.days[i]}: rule ${money(data.rule[i])}, index fund ${money(data.index[i])}`};
let at=n-1;svg.addEventListener('pointermove',e=>{at=Math.max(0,Math.min(n-1,Math.round((e.offsetX-66)/(W-80)*(n-1))));show(at)});
svg.addEventListener('keydown',e=>{const d={ArrowLeft:-1,ArrowRight:1}[e.key];if(d){e.preventDefault();at=Math.max(0,Math.min(n-1,at+d));show(at)}});
const watch=new ResizeObserver(draw);watch.observe(svg);}</script>"""


REASONS = {SellReason.RULE: "Sell rule", SellReason.LOSS_LIMIT: "Loss limit",
           SellReason.FINANCIAL_COLLAPSE: "Financial collapse", SellReason.DELISTED: "Delisted",
           SellReason.STILL_HELD: "Still held"}


def save_report(backtest: Backtest, folder: Path, now: datetime, title: str | None = None, cards: str = "",
                name: str | None = None, parameters: str | None = None) -> Path:
    """Returns the path of the web page. `cards` is extra HTML that goes near the top."""
    target = folder / f"{name or backtest.rule.strategy}-{now:%Y%m%d-%H%M%S}"
    target.mkdir(parents=True)
    backtest.trades.to_csv(target / "trades.csv", index=False)
    backtest.values.round(4).to_csv(target / "daily_values.csv", index_label="date")
    (target / "summary.json").write_text(json.dumps(
        {"strategy": backtest.rule.strategy, "params": backtest.params, "rule": backtest.rule.model_dump(mode="json"),
         "warnings": backtest.warnings, **backtest.summary}, indent=2))
    path = target / "report.html"
    path.write_text(render(backtest, title or f"Backtest: {backtest.rule.strategy}", cards, parameters), encoding="utf-8")
    return path


def render(backtest: Backtest, title: str, cards: str = "", parameters: str | None = None) -> str:
    s, rule = backtest.summary, backtest.rule
    costs, (rule_return, index_return) = s["settings"], shown_returns(s)
    period = "whole period" if s["is_short"] else "per year"
    figures = [
        (f"Rule, {period}", percent(rule_return)), (f"Index fund, {period}", percent(index_return)),
        ("Rule, worst fall", percent(s["worst_fall"])), ("Index fund, worst fall", percent(s["index_worst_fall"])),
        ("12-month periods ahead of the index", percent(s["share_of_12_month_periods_ahead"])),
        ("Money invested on average", percent(s["average_invested"])),
        ("Trades, closed and still held", f"{s['closed_trades']} and {s['trades'] - s['closed_trades']}"),
        ("Average time held", "-" if s["average_days_held"] is None else f"{s['average_days_held'] / 30.44:.1f} months"),
    ]
    warnings = "".join(f"<li>{escape(w)}</li>" for w in backtest.warnings)
    years = yearly_table(backtest.values["rule"], backtest.values["index"])
    year_rows = [[str(year), percent(r["rule"]), percent(r["index"]), points(r["rule"] - r["index"])] for year, r in years.iterrows()]
    after_rows = [[name, str(a["trades"]), percent(a["stock"]), percent(a["index"])] for name, a in s["after_buying"].items()]
    trade_rows = [[escape(t.symbol), f"{t.opened_on:%Y-%m-%d}", "" if pd.isna(t.closed_on) else f"{t.closed_on:%Y-%m-%d}",
                   REASONS[t.reason], percent(t.profit)] for t in backtest.trades.itertuples()]
    chart = backtest.values.iloc[_thin(len(backtest.values))]
    data = json.dumps({"days": [f"{d:%Y-%m-%d}" for d in chart.index], "rule": chart["rule"].round(2).tolist(),
                       "index": chart["index"].round(2).tolist()})
    used = parameters or params(backtest.params)
    body = (
        STYLE + f"<h1>{escape(title)}</h1><p>{escape(rule.idea)}.</p>"
        f'<p class="soft">{s["start"]} to {s["end"]}. Parameters: {used}. All results are after trading costs, with dividends reinvested. '
        f'Loss limit: {costs["loss_limit"]:.0%}. Costs: ${costs["broker_fee_usd"]:g} per trade, {costs["slippage"]:.3%} worse than the '
        f'opening price, and {costs["regulatory_fee_on_sales"]:.3%} of each sale. Starting money: ${costs["starting_cash_usd"]:,.0f}.</p>'
        + (f'<div class="card"><h2 class="warning">Read this first</h2><ul>{warnings}</ul></div>' if warnings else "")
        + cards + '<div class="card figures">' + "".join(f'<div><span class="soft">{k}</span><b>{v}</b></div>' for k, v in figures) + "</div>"
        '<div class="card"><h2>Value of the pretend account</h2><div class="key"><span><i style="background:var(--rule)"></i>Rule</span>'
        '<span><i style="background:var(--index)"></i>Index fund</span></div>'
        '<svg id="chart" tabindex="0" role="img" aria-label="Account value over time, compared with the index fund. The yearly table below has the same comparison."></svg>'
        '<div id="tip">Move over the chart to see values.</div></div>'
        '<div class="card"><h2>Year by year</h2>' + table(["Year", "Rule", "Index fund", "Difference"], year_rows, 1)
        + '</div><div class="card"><h2>Average gain after buying</h2>'
        + table(["Time after buying", "Trades", "Stock", "Index fund"], after_rows, 1)
        + '</div><div class="card"><h2>All trades</h2>' + table(["Stock", "Bought", "Sold", "Why sold", "Gain"], trade_rows, 4)
        + f'</div><script type="application/json" id="data">{data}</script>' + SCRIPT)
    return page(title, body)


def params(values: dict[str, float]) -> str:
    return ", ".join(f"{escape(name)} = {value:g}" for name, value in values.items()) or "none"


def _thin(count: int, limit: int = 1500) -> list[int]:
    """Positions of at most about `limit` points, always with the last one."""
    step = max(1, count // limit)
    return sorted({*range(0, count, step), count - 1})


def percent(value: float | None) -> str:
    return "-" if value is None or pd.isna(value) else f"{value:.1%}"


def points(value: float) -> str:
    return f"{value * 100:+.1f} points"
