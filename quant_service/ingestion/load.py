"""Downloads market data and saves it. A download is saved completely or not at all."""
import logging
import sqlite3
from collections.abc import Iterable, Iterator
from datetime import UTC, date, datetime, timedelta
from itertools import batched, chain

from quant_service.calendar import FIRST_DAY, latest_complete_day, trading_days
from quant_service.config import Config
from quant_service.errors import describe
from quant_service.ingestion.quality import check_quality
from quant_service.ingestion.sharadar import ProviderError, Row, Sharadar
from quant_service.ingestion.source import PERIODS, FullSource, SampleSource, Source, by_ticker, reports_by_ticker
from quant_service.ingestion.universe import rebuild_universe

log = logging.getLogger(__name__)
MARKET = "US"

ACTIONS = {"split": "split", "dividend": "dividend", "spinoffdividend": "spinoff", "delisted": "delisting"}
DELIST_REASONS = {"bankruptcyliquidation": "failed", "acquisitionby": "acquired"}


def update(conn: sqlite3.Connection, config: Config, provider: Sharadar, now: datetime | None = None) -> int:
    """Bring the database up to date. Returns the run id. Raises if the run failed."""
    now = now or datetime.now(UTC)
    day = latest_complete_day(now)
    with conn:
        conn.execute("UPDATE data_runs SET status = 'failed', error = 'Interrupted', finished_at = ? "
                     "WHERE status = 'running'", (now.isoformat(),))
        run_id = conn.execute(
            "INSERT INTO data_runs (market, mode, date, status, started_at) VALUES (?, ?, ?, 'running', ?)",
            (MARKET, config.mode, day.isoformat(), now.isoformat())).lastrowid
    try:
        with conn:
            saved = _Loader(conn, config, provider).run()
            _save_calendar(conn, day)
            conn.execute("UPDATE data_runs SET rows_saved = ? WHERE id = ?", (saved, run_id))
        # Separate step: if a check fails, the download is kept and the next run only fetches changes.
        with conn:
            coverage = check_quality(conn, config, run_id, day)
            rebuild_universe(conn, config, MARKET, day)
            conn.execute("UPDATE data_runs SET status = 'ok', coverage = ?, finished_at = ? "
                         "WHERE id = ?", (coverage, datetime.now(UTC).isoformat(), run_id))
    except Exception as error:
        with conn:
            conn.execute("UPDATE data_runs SET status = 'failed', error = ?, error_type = ?, finished_at = ? WHERE id = ?",
                         (describe(error), type(error).__name__, datetime.now(UTC).isoformat(), run_id))
        raise
    return run_id


class _Loader:
    def __init__(self, conn: sqlite3.Connection, config: Config, provider: Sharadar):
        self.conn, self.config, self.provider = conn, config, provider
        # Sample and full data never mix: a change of mode starts again from the full history.
        last = conn.execute("SELECT MAX(started_at) FROM data_runs WHERE rows_saved > 0 AND mode = ?",
                            (config.mode,)).fetchone()[0]
        # Go back two extra days so that nothing is missed around midnight.
        self.since = (date.fromisoformat(last[:10]) - timedelta(days=2)).isoformat() if last else None
        self.wanted = set(config.sample_tickers) if config.mode == "sample" else set()  # Empty: every stock.
        self.source: Source = (SampleSource(provider, self.since, self.wanted) if self.wanted
                               else FullSource(provider, self.since))

    def run(self) -> int:
        self._save_instruments()
        self.stocks = self._ids("stock")
        self.funds = self._ids("index_fund")
        if not self.stocks:
            raise ProviderError("Sharadar returned no stocks")
        # Stocks that joined since the last run need their whole history, not only changes.
        with_prices = {row[0] for row in self.conn.execute("SELECT id FROM instruments WHERE EXISTS "
                                                           "(SELECT 1 FROM daily_prices WHERE instrument_id = id)")}
        self.new = [ticker for ticker, i in self.stocks.items() if i not in with_prices] if self.since else []
        saved = self._save_prices(self.source.prices(self.stocks), self.stocks)
        saved += self._save_prices(by_ticker(self.provider, "stocks", self.new), self.stocks)
        saved += self._save_prices(by_ticker(self.provider, "funds", self.funds, self.since), self.funds)
        saved += self._save_actions()
        saved += self._save_fundamentals()
        return saved

    def _ids(self, kind: str) -> dict[str, int]:
        rows = self.conn.execute("SELECT symbol, id FROM instruments WHERE kind = ?", (kind,))
        return {row["symbol"]: row["id"] for row in rows}

    # Saving

    def _save_instruments(self) -> None:
        rows = [(row, "stock") for row in self.source.companies() if row["category"].startswith("Domestic Common Stock")]
        funds = self.provider.rows("tickers", table="funds", ticker=self.config.benchmark)
        rows += [(row, "index_fund") for row in funds]
        self.conn.executemany(
            """INSERT INTO instruments (market, provider_code, symbol, name, sector, kind, currency, listed_on, delisted_on)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (market, provider_code) DO UPDATE SET
                   symbol = excluded.symbol, name = excluded.name, sector = excluded.sector,
                   currency = excluded.currency, listed_on = excluded.listed_on, delisted_on = excluded.delisted_on""",
            [(MARKET, row["permaticker"], row["ticker"], row["name"], row["sector"] or None, kind, row["currency"],
              row["firstpricedate"] or None, row["lastpricedate"] if row["isdelisted"] == "Y" else None)
             for row, kind in rows])
        missing = self.wanted - {row["ticker"] for row, _ in rows}
        if missing:
            log.warning("Not found at Sharadar: %s", ", ".join(sorted(missing)))

    def _save_prices(self, rows: Iterable[Row], ids: dict[str, int]) -> int:
        return self._upsert("daily_prices", (
            (ids[row["ticker"]], row["date"], _number(row["open"]), _number(row["high"]), _number(row["low"]),
             _number(row["close"]), _number(row["volume"]), _number(row["closeadj"]), _number(row["closeunadj"]),
             row["lastupdated"])
            for row in rows if row["ticker"] in ids))

    def _save_actions(self) -> int:
        """Replaced completely each time: Sharadar has no 'changed since' filter for this table,
        and a new split changes the size of older dividends."""
        totals: dict[tuple, float | None] = {}
        reasons: dict[int, str] = {}
        for row in self.source.actions(self.stocks):
            instrument_id = self.stocks.get(row["ticker"])
            if instrument_id is None:
                continue
            if row["action"] in DELIST_REASONS:
                reasons[instrument_id] = DELIST_REASONS[row["action"]]
            if row["action"] in ACTIONS:
                key = (instrument_id, row["date"], ACTIONS[row["action"]])
                value = _number(row["value"])
                # A normal and a special dividend can fall on the same day.
                totals[key] = value + totals[key] if key in totals and key[2] == "dividend" else value
        self.conn.execute("DELETE FROM corporate_actions")
        self.conn.execute("UPDATE instruments SET delist_reason = 'other' WHERE delisted_on IS NOT NULL")
        self.conn.executemany("UPDATE instruments SET delist_reason = ? WHERE id = ? AND delisted_on IS NOT NULL",
                              [(reason, instrument_id) for instrument_id, reason in reasons.items()])
        return self._upsert("corporate_actions", ((*key, value) for key, value in totals.items()))

    def _save_fundamentals(self) -> int:
        def values() -> Iterator[tuple]:
            for row in chain(self.source.reports(self.stocks), reports_by_ticker(self.provider, self.new)):
                if row["ticker"] not in self.stocks or row["dimension"] not in PERIODS:
                    continue
                spending = _number(row["capex"])  # Sharadar reports money spent as a negative number.
                yield (self.stocks[row["ticker"]], row["reportperiod"], PERIODS[row["dimension"]], row["date"],
                       _number(row["revenue"]), _number(row["gp"]), _number(row["netinc"]), _number(row["eps"]),
                       _number(row["ncfo"]), None if spending is None else -spending, _number(row["assets"]),
                       _number(row["equity"]), _number(row["debt"]), _shares(row))
        return self._upsert("fundamentals", values())

    def _upsert(self, table: str, rows: Iterable[tuple]) -> int:
        saved = 0
        for batch in batched(rows, 10_000):
            marks = ", ".join("?" * len(batch[0]))
            self.conn.executemany(f"INSERT OR REPLACE INTO {table} VALUES ({marks})", batch)
            saved += len(batch)
        log.info("%s: %d rows saved", table, saved)
        return saved


def _shares(row: Row) -> float | None:
    """All share classes together, counted in units of this one."""
    shares, factor = _number(row["sharesbas"]), _number(row["sharefactor"])
    return None if shares is None else shares * (factor or 1)


def _number(text: str) -> float | None:
    return None if text in ("", "N/A") else float(text)


def _save_calendar(conn: sqlite3.Connection, day: date) -> None:
    conn.executemany("INSERT OR REPLACE INTO trading_days VALUES (?, ?, ?)",
                     [(MARKET, *item) for item in trading_days(date.fromisoformat(FIRST_DAY), day)])
