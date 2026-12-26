"""Shared pieces of the web pages."""
from html import escape

STYLE = """
:root{color-scheme:light dark;--bg:light-dark(#eef3f1,#0d1715);--card:light-dark(#fff,#16231f);
--ink:light-dark(#10241f,#e8f0ed);--soft:light-dark(#50635e,#a3b8b1);--line:light-dark(#d5e0dc,#2c423b);
--ok:light-dark(#1f7a4d,#6fd3a0);--warning:light-dark(#a35200,#f0ad5a);--problem:light-dark(#b3261e,#ff8a80)}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 Inter,system-ui,sans-serif}
main{max-width:980px;margin:auto;padding:28px 18px 48px}h1{font-size:28px;margin:0 0 14px}h2{font-size:18px;margin:0 0 10px}
a{color:inherit}.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:18px 20px;margin-top:16px;overflow-x:auto}
.banner{color:#fff;border:0;font-weight:700;font-size:19px}.banner.ok{background:#1f7a4d}.banner.warning{background:#a35200}
.banner.problem{background:#b3261e}.banner p{font-weight:400;font-size:15px;margin:2px 0 0}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}td,th{padding:8px 14px 8px 0;border-top:1px solid var(--line);text-align:left;white-space:nowrap}
th{font-size:14px;color:var(--soft);border:0;font-weight:600}td.wide{white-space:normal}.n{text-align:right}
b.ok{color:var(--ok)}b.warning{color:var(--warning)}b.problem{color:var(--problem)}td b::before{content:"\\25CF";margin-right:7px}
.soft{color:var(--soft)}form{display:flex;gap:10px;flex-wrap:wrap;align-items:end}label{font-size:14px;color:var(--soft)}
input,button{display:block;font:inherit;padding:8px 10px;min-height:44px;border:1px solid var(--line);border-radius:6px;background:var(--bg);color:var(--ink)}
button{background:#00463c;color:#fff;border:0;font-weight:700;padding-inline:18px;cursor:pointer}
button.quiet{background:none;color:var(--ink);border:1px solid var(--line)}
summary{cursor:pointer;font-weight:600;min-height:44px;display:list-item;align-content:center}details form{margin:8px 0 16px}
"""


def page(title: str, body: str, refresh: bool = False) -> str:
    reload = '<meta http-equiv="refresh" content="60">' if refresh else ""
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">{reload}'
            f'<meta name="viewport" content="width=device-width"><title>{escape(title)}</title>'
            f"<style>{STYLE}</style></head><body><main>{body}</main></body></html>")


def table(headers: list[str], rows: list[list[str]], numbers_from: int = 99) -> str:
    """Cells must already be safe HTML."""
    def css(index: int) -> str:
        return ' class="n"' if index >= numbers_from else ""
    head = "".join(f"<th{css(i)}>{h}</th>" for i, h in enumerate(headers))
    body = "".join("<tr>" + "".join(f"<td{css(i)}>{c}</td>" for i, c in enumerate(row)) + "</tr>" for row in rows)
    return f"<table>{f'<tr>{head}</tr>' if headers else ''}{body}</table>"
