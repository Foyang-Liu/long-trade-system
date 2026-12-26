"""A pretend Sharadar with made-up companies, so tests need no network and no licensed data."""
import csv
import io
import zipfile
from datetime import UTC, date, datetime

import httpx

from quant_service.calendar import trading_days

NOW = datetime(2024, 7, 2, 12, tzinfo=UTC)  # The newest complete day is Monday 2024-07-01.
SPLIT_DAY = "2024-06-10"


def company(code: str, ticker: str, table: str = "stocks", **changes) -> dict:
    return {"table": table, "permaticker": code, "ticker": ticker, "name": f"{ticker} Inc", "isdelisted": "N",
            "category": "Domestic Common Stock", "sector": "Technology", "currency": "USD",
            "firstpricedate": "1997-12-31", "lastpricedate": "2024-07-01", "lastupdated": "2024-07-01", **changes}


def price(ticker: str, day: str, close: float, as_traded: float | None = None, volume: float = 1e6, **changes) -> dict:
    return {"ticker": ticker, "date": day, "open": close, "high": close * 1.01, "low": close * 0.99, "close": close,
            "volume": volume, "closeadj": close * 0.9, "closeunadj": as_traded or close, "lastupdated": "2024-07-01", **changes}


def report(ticker: str, filed: str, period: str, **changes) -> dict:
    return {"ticker": ticker, "dimension": "ARQ", "date": filed, "reportperiod": period, "lastupdated": filed,
            "revenue": 1000, "gp": 600, "netinc": 100, "eps": 0.6, "ncfo": 150, "capex": -40, "assets": 5000,
            "equity": 2000, "debt": 700, "sharesbas": 24600, "sharefactor": 1, **changes}


class FakeSharadar:
    """Answers like the real API: CSV, one year by default, refuses unknown keys."""

    def __init__(self):
        days = [day for day, _ in trading_days(date(2023, 1, 3), date(2024, 7, 1))]
        self.tables = {
            "tickers": [company("1", "AAA"), company("2", "BBB"),
                        company("3", "OLD", isdelisted="Y", lastpricedate="2024-03-28"),
                        company("4", "ADR", category="ADR Common Stock"),
                        company("9", "SPY", "funds", category="ETF", sector="")],
            # AAA splits 10 for 1, so older prices are shown divided by 10.
            "stocks": [price("AAA", d, 120, 1200 if d < SPLIT_DAY else 120) for d in days]
                      + [price("BBB", d, 3) for d in days]
                      + [price("OLD", d, 50) for d in days if d <= "2024-03-28"]
                      + [price("ADR", d, 80) for d in days],
            "funds": [price("SPY", d, 500) for d in days],
            "actions": [
                {"date": SPLIT_DAY, "action": "split", "ticker": "AAA", "value": "10"},
                {"date": "2024-06-11", "action": "dividend", "ticker": "AAA", "value": "0.01"},
                {"date": "2024-06-11", "action": "dividend", "ticker": "AAA", "value": "0.05"},
                {"date": "2024-03-28", "action": "delisted", "ticker": "OLD", "value": "12"},
                {"date": "2024-03-28", "action": "bankruptcyliquidation", "ticker": "OLD", "value": "12"},
                {"date": "2024-03-28", "action": "listed", "ticker": "BBB", "value": "N/A"}],
            "fundamentals": [report("AAA", "2024-02-21", "2023-12-31"), report("AAA", "2024-05-29", "2024-03-31"),
                             report("AAA", "2024-05-29", "2024-03-31", dimension="ART", revenue=4000),
                             report("AAA", "2024-05-29", "2024-03-31", dimension="MRQ", revenue=9999)],
        }
        self.requests: list[dict] = []
        self.key = "test-api-key"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        query = dict(request.url.params)
        self.requests.append({**query, "endpoint": request.url.path.rsplit("/", 1)[1]})
        if query["api_key"] != self.key:
            return httpx.Response(403)
        table = request.url.path.rsplit("/", 1)[1]
        rows = self.tables[table]
        if "years" in query:
            return httpx.Response(200, content=self._zip(rows))
        if "ticker" in query:
            rows = [r for r in rows if r["ticker"] in query["ticker"].split(",")]
        for name in ("table", "dimension"):
            if name in query:
                rows = [r for r in rows if r[name] == query[name]]
        if "date" in (rows[0] if rows else {}):
            rows = [r for r in rows if r["date"] >= query.get("from", "2023-07-02")]
        if "lastupdated.gte" in query:
            rows = [r for r in rows if r["lastupdated"] >= query["lastupdated.gte"]]
        skip, limit = int(query["skip"]), int(query["limit"])
        return httpx.Response(200, text=self._csv(rows[skip:skip + limit], list(self.tables[table][0])))

    @staticmethod
    def _csv(rows: list[dict], columns: list[str]) -> str:
        out = io.StringIO()
        writer = csv.DictWriter(out, columns)
        writer.writeheader()
        writer.writerows(rows)
        return out.getvalue()

    def _zip(self, rows: list[dict]) -> bytes:
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as archive:
            archive.writestr("data.csv", self._csv(rows, list(rows[0])))
        return out.getvalue()
