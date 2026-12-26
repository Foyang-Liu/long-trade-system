"""The HTTP API and the status page. Reads only: nothing here can change data.

Callers do not need a token yet, because only you use this version, on your own machine.
Tokens and roles arrive together with the first agent.
"""
import json
import math
import sqlite3
from collections.abc import AsyncIterator
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from quant_service.calendar import NEW_YORK
from quant_service.config import Config
from quant_service.data_view import DataView
from quant_service.db import connect
from quant_service.jobs.queue import get_job
from quant_service.monitor import pages
from quant_service.monitor.alerts import list_alerts
from quant_service.monitor.checks import overall, run_checks
from quant_service.notifier.events import list_events
from quant_service.portfolio import pages as portfolio_pages
from quant_service.portfolio.journal import journal
from quant_service.portfolio.trades import list_trades
from quant_service.portfolio.value import portfolio
from quant_service.registry import pages as strategy_pages
from quant_service.registry import store
from quant_service.registry.checks import CheckResult
from quant_service.registry.lifecycle import live_checks, trial_checks
from quant_service.registry.store import Status
from quant_service.rules.factors import FACTORS, FactorData
from quant_service.scanner.model import Performance, performance
from quant_service.scanner.signals import get_signal, list_signals

PRACTICE_NOTE = '<div class="card" style="margin:0 0 20px"><b>Practice copy.</b> These signals and results are not real.</div>'


def create_app(config: Config) -> FastAPI:
    app = FastAPI(title="Quant trading service")
    # Refuses requests from other websites that try to reach this machine.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    class Page(HTMLResponse):
        def render(self, content: str) -> bytes:
            return super().render(content.replace("<main>", f"<main>{PRACTICE_NOTE}", 1) if config.is_practice else content)

    @app.exception_handler(StarletteHTTPException)
    async def problem(request: Request, error: StarletteHTTPException) -> Response:
        """One shape for all API errors (service design, section 5.4)."""
        if not request.url.path.startswith("/v1"):
            return await http_exception_handler(request, error)
        code = "NOT_FOUND" if error.status_code == 404 else "NOT_ALLOWED"
        return JSONResponse({"error": {"code": code, "message": error.detail, "field": None}}, error.status_code)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, error: RequestValidationError) -> Response:
        first = error.errors()[0]
        return JSONResponse({"error": {"code": "REQUEST_INVALID", "message": first["msg"], "field": str(first["loc"][-1])}}, 422)

    async def database() -> AsyncIterator[sqlite3.Connection]:
        conn = connect(config.database)
        try:
            yield conn
        finally:
            conn.close()

    Conn = Annotated[sqlite3.Connection, Depends(database, scope="function")]

    @app.get("/v1/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/status", response_class=Page)
    async def status(conn: Conn) -> str:
        now = datetime.now(UTC)
        checks = run_checks(conn, config, now)
        return pages.status_page(checks, _facts(conn), _runs(conn), _open_issues(conn), now.strftime("%Y-%m-%d %H:%M"),
                                 list_alerts(conn, only_open=True), _scans(conn))

    @app.get("/stock", response_class=Page)
    async def stock(conn: Conn, symbol: str, as_of: str = "") -> str:
        symbol = symbol.strip().upper()
        try:
            day = date.fromisoformat(as_of) if as_of else datetime.now(NEW_YORK).date()
        except ValueError:
            raise HTTPException(422, "as_of must be a date such as 2024-06-07") from None
        row = conn.execute("SELECT id, name FROM instruments WHERE symbol = ?", (symbol,)).fetchone()
        view, ids = DataView(conn, day), [row["id"]] if row else []
        return pages.stock_page(symbol, row and row["name"], day.isoformat(),
                                view.prices(ids, 30), view.fundamentals(ids).tail(8))

    @app.get("/v1/data/status")
    async def data_status(conn: Conn) -> dict:
        checks = run_checks(conn, config, datetime.now(UTC))
        return {"status": overall(checks), "checks": [vars(check) for check in checks], "stored": _facts(conn),
                "runs": [dict(run) for run in _runs(conn)], "open_issues": [dict(issue) for issue in _open_issues(conn)]}

    @app.get("/v1/instruments")
    async def instruments(conn: Conn, query: str = "") -> list[dict]:
        rows = conn.execute("SELECT * FROM instruments WHERE symbol LIKE ? OR name LIKE ? ORDER BY symbol LIMIT 100",
                            (f"{query}%", f"%{query}%"))
        return [dict(row) for row in rows]

    def existing(conn: sqlite3.Connection, instrument_id: int) -> list[int]:
        if conn.execute("SELECT 1 FROM instruments WHERE id = ?", (instrument_id,)).fetchone() is None:
            raise HTTPException(404, "No such instrument")
        return [instrument_id]

    @app.get("/v1/instruments/{instrument_id}")
    async def instrument(conn: Conn, instrument_id: int, as_of: date | None = None) -> dict:
        """Details and latest factors. Factors that compare stocks (_rank) are left out."""
        ids, view = existing(conn, instrument_id), DataView(conn, as_of or datetime.now(NEW_YORK).date())
        panel = view.panel(ids)
        data = FactorData(panel, view.fundamentals(ids, "last_12m"))
        newest = {name: float(data.get(name)[-1, 0]) for name in FACTORS} if len(panel.days) else {}
        row = conn.execute("SELECT * FROM instruments WHERE id = ?", (instrument_id,)).fetchone()
        return {**dict(row), "factors": {name: value if math.isfinite(value) else None for name, value in newest.items()}}

    @app.get("/v1/instruments/{instrument_id}/prices")
    async def prices(conn: Conn, instrument_id: int, as_of: date | None = None, days: int = 252) -> list[dict]:
        ids = existing(conn, instrument_id)
        return _records(DataView(conn, as_of or datetime.now(NEW_YORK).date()).prices(ids, days))

    @app.get("/v1/instruments/{instrument_id}/fundamentals")
    async def fundamentals(conn: Conn, instrument_id: int, as_of: date | None = None,
                           period_type: str = "quarter") -> list[dict]:
        ids = existing(conn, instrument_id)
        return _records(DataView(conn, as_of or datetime.now(NEW_YORK).date()).fundamentals(ids, period_type))

    @app.get("/strategies", response_class=Page)
    async def strategies_page(conn: Conn) -> str:
        return strategy_pages.strategies_page(store.all_versions(conn))

    @app.get("/strategies/{strategy_id}", response_class=Page)
    async def strategy_page(conn: Conn, strategy_id: str) -> str:
        row, versions = strategy_or_404(conn, strategy_id)
        models = {v["id"]: (model, _model_checks(conn, config, v, model)) for v in versions if (model := performance(conn, v["id"]))}
        return strategy_pages.strategy_page(row, versions, models)

    @app.get("/signals", response_class=Page)
    async def signals_page(conn: Conn) -> str:
        decisions = {row["signal_id"]: row for row in journal(conn) if row["decision"]}
        return portfolio_pages.signals_page(list_signals(conn), decisions)

    @app.get("/portfolio", response_class=Page)
    async def portfolio_page(conn: Conn) -> str:
        return portfolio_pages.portfolio_page(portfolio(conn, datetime.now(NEW_YORK).date()), list_trades(conn))

    @app.get("/reports/{experiment_id}")
    async def report(conn: Conn, experiment_id: int) -> FileResponse:
        row = conn.execute("SELECT report_path FROM experiments WHERE id = ?", (experiment_id,)).fetchone()
        path = config.database.parent / row["report_path"] if row and row["report_path"] else None
        if path is None or not path.exists():
            raise HTTPException(404, "No such report")
        return FileResponse(path, media_type="text/html")

    def strategy_or_404(conn: sqlite3.Connection, strategy_id: str):
        found = store.describe(conn, strategy_id)
        if found is None:
            raise HTTPException(404, "No such strategy")
        return found

    @app.get("/v1/factors")
    async def factors() -> list[str]:
        """Every factor can also be used with _rank at the end."""
        return list(FACTORS)

    @app.get("/v1/strategies")
    async def strategies(conn: Conn, status: str | None = None) -> list[dict]:
        return [_with_json(row) for row in store.all_versions(conn, status)]

    @app.get("/v1/strategies/{strategy_id}")
    async def strategy(conn: Conn, strategy_id: str) -> dict:
        row, versions = strategy_or_404(conn, strategy_id)
        return {**dict(row), "versions": [
            {**_with_json(v), "experiments": [_with_json(e) for e in v["experiments"]],
             "checks": [vars(c) for c in v["checks"]], "history": [dict(h) for h in v["history"]]} for v in versions]}

    @app.get("/v1/versions/{version_id}/experiments")
    async def experiments(conn: Conn, version_id: int) -> list[dict]:
        return [_with_json(row) for row in store.experiments(conn, version_id)]

    @app.get("/v1/versions/{version_id}/checks")
    async def checks_of_version(conn: Conn, version_id: int) -> list[dict]:
        return [vars(check) for check in store.newest_checks(conn, version_id)]

    @app.get("/v1/experiments/{experiment_id}")
    async def experiment(conn: Conn, experiment_id: int) -> dict:
        row = conn.execute("SELECT * FROM experiments WHERE id = ?", (experiment_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "No such experiment")
        trials = conn.execute("SELECT round, trial_no, params, train_result, test_result FROM experiment_trials "
                              "WHERE experiment_id = ? ORDER BY round, trial_no", (experiment_id,))
        return {**_with_json(row), "trials": [_with_json(trial) for trial in trials]}

    @app.get("/v1/versions/{version_id}/performance")
    async def performance_of_version(conn: Conn, version_id: int) -> dict:
        model, version = performance(conn, version_id), store.get_version(conn, version_id)
        if model is None or version is None:
            raise HTTPException(404, "This version has no model portfolio")
        values = [{"date": day.date().isoformat(), **row} for day, row in zip(model.values.index, model.values.to_dict("records"), strict=True)]
        return {"values": values, "positions": model.positions, "checks": [vars(c) for c in _model_checks(conn, config, version, model)]}

    @app.get("/v1/signals")
    async def signals(conn: Conn, status: str | None = None) -> list[dict]:
        return list_signals(conn, status)

    @app.get("/v1/signals/{signal_id}")
    async def signal(conn: Conn, signal_id: int) -> dict:
        return found_or_404(get_signal(conn, signal_id), "signal")

    @app.get("/v1/portfolio")
    async def holdings(conn: Conn) -> dict:
        return asdict(portfolio(conn, datetime.now(NEW_YORK).date()))

    @app.get("/v1/trades")
    async def trades(conn: Conn) -> list[dict]:
        return [dict(row) for row in list_trades(conn)]

    @app.get("/v1/journal")
    async def signals_and_decisions(conn: Conn) -> list[dict]:
        return [dict(row) for row in journal(conn)]

    @app.get("/v1/jobs/{job_id}")
    async def job(conn: Conn, job_id: int) -> dict:
        return dict(found_or_404(get_job(conn, job_id), "job"))

    @app.get("/v1/events")
    async def events(conn: Conn, status: str | None = None) -> list[dict]:
        return [{**dict(row), "payload": json.loads(row["payload"])} for row in list_events(conn, status)]

    @app.get("/v1/monitor/checks")
    async def monitor_checks(conn: Conn) -> list[dict]:
        """As last recorded by the daily service. /v1/data/status runs them now."""
        return [dict(row) for row in conn.execute("SELECT * FROM check_status ORDER BY check_name")]

    @app.get("/v1/monitor/history")
    async def monitor_history(conn: Conn, days: int = 30) -> dict:
        since = (datetime.now(UTC) - timedelta(days=days)).isoformat()
        return {"changes": [dict(row) for row in conn.execute("SELECT * FROM check_history WHERE changed_at >= ? ORDER BY id DESC", (since,))],
                "scans": [dict(row) for row in conn.execute("SELECT * FROM scans WHERE finished_at >= ? ORDER BY date DESC", (since,))]}

    @app.get("/v1/monitor/alerts")
    async def alerts(conn: Conn) -> list[dict]:
        return [dict(row) for row in list_alerts(conn)]

    return app


def found_or_404[T](found: T | None, what: str) -> T:
    if found is None:
        raise HTTPException(404, f"No such {what}")
    return found


def _model_checks(conn: sqlite3.Connection, config: Config, version: sqlite3.Row | dict, model: Performance) -> list[CheckResult]:
    """How a trial is going, or whether a live version still does well enough."""
    if version["status"] == Status.PAPER:
        return trial_checks(conn, config, version["id"], model, model.values.index[-1].date())
    return live_checks(conn, config, version["id"], model) if version["status"] == Status.LIVE else []


def _scans(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM scans ORDER BY date DESC LIMIT 10").fetchall()


def _with_json(row) -> dict:
    """A database row, with its JSON columns opened."""
    columns = {"rule", "chosen_params", "config", "summary", "params", "train_result", "test_result"}
    return {key: json.loads(value) if key in columns and value else value for key, value in dict(row).items()}


def _records(frame) -> list[dict]:
    return json.loads(frame.to_json(orient="records", double_precision=6))  # Turns missing numbers into null.


def _runs(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM data_runs ORDER BY id DESC LIMIT 10").fetchall()


def _open_issues(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT i.symbol, d.date, d.check_name, d.detail FROM data_issues d "
                        "LEFT JOIN instruments i ON i.id = d.instrument_id "
                        "WHERE d.resolved_at IS NULL ORDER BY d.date DESC, d.id LIMIT 50").fetchall()


def _facts(conn: sqlite3.Connection) -> dict[str, str]:
    def one(sql: str):
        return conn.execute(sql).fetchone()
    first, last, count = one("SELECT MIN(date), MAX(date), COUNT(*) FROM daily_prices")
    return {
        "Stocks": f"{one('SELECT COUNT(*) FROM instruments WHERE kind = \'stock\'')[0]:,}",
        "Daily prices": f"{count:,}",
        "Price history": f"{first} to {last}" if first else "None",
        "Strategy versions": f"{one('SELECT COUNT(*) FROM strategy_versions')[0]:,}",
        "Financial reports": f"{one('SELECT COUNT(*) FROM fundamentals')[0]:,}",
        "Splits, dividends and delistings": f"{one('SELECT COUNT(*) FROM corporate_actions')[0]:,}",
    }
