"""A pretend SEC with one made-up company."""
import httpx

FOLDER = "https://www.sec.gov/Archives/edgar/data/77"
ROWS = [  # number, form, filed, period, items, document
    ("0000000077-24-000001", "10-Q", "2024-05-10", "2024-03-31", "", "q1.htm"),
    ("0000000077-24-000003", "4", "2024-06-01", "", "", "sale.xml"),
    ("0000000077-24-000002", "8-K", "2024-06-20", "2024-06-19", "1.01,9.01", "event.htm"),
    ("0000000077-22-000009", "10-K", "2022-02-10", "2021-12-31", "", "old.htm"),
    ("0000000077-24-000004", "10-K/A", "2024-02-20", "2023-12-31", "", "year.htm"),
]
QUARTER = """<html><head><title>x</title><style>p {}</style></head><body><ix:header>HIDDEN 123</ix:header>
<p>Item 1. Financial Statements</p><p>Item 2. Management&#8217;s Discussion</p>
<p>Item 1. Financial
Statements</p><table><tr><td>Revenue</td><td>1,500</td></tr><tr><td>Profit</td><td>150</td></tr></table>
<div>Item 2. Management&#8217;s Discussion</div><p>Revenue rose because of <b>two</b> orders.</p></body></html>"""
EVENT = """<SEC-DOCUMENT>x
<DOCUMENT>
<TYPE>8-K
<SEQUENCE>1
<TEXT>
<html><body><p>Item 1.01 A contract</p></body></html>
</TEXT>
</DOCUMENT>
<DOCUMENT>
<TYPE>EX-99.1
<TEXT>
<html><body><p>We signed a merger.</p></body></html>
</TEXT>
</DOCUMENT>
<DOCUMENT>
<TYPE>GRAPHIC
<TEXT>
begin 644 logo
</TEXT>
</DOCUMENT>"""


class FakeSec:
    def __init__(self, symbol="S02"):
        self.requests: list[httpx.Request] = []
        names = ("accessionNumber", "form", "filingDate", "reportDate", "items", "primaryDocument")
        self.pages = {
            "https://www.sec.gov/files/company_tickers.json": {"0": {"cik_str": 77, "ticker": symbol,
                                                                     "title": "Made Up"},
                                                               "1": {"cik_str": 78, "ticker": "BRK-B", "title": "B"}},
            "https://data.sec.gov/submissions/CIK0000000077.json": {
                "name": "MADE UP INC", "filings": {"recent": dict(zip(names, map(list, zip(*ROWS, strict=True)),
                                                                      strict=True))}},
            f"{FOLDER}/000000007724000001/q1.htm": QUARTER,
            f"{FOLDER}/000000007724000002/0000000077-24-000002.txt": EVENT,
        }
        self.transport = httpx.MockTransport(self._answer)

    def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        page = self.pages.get(str(request.url))
        if page is None:
            return httpx.Response(404)
        return httpx.Response(200, json=page) if isinstance(page, dict) else httpx.Response(200, text=page)
