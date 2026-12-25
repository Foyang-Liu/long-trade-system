"""The HTTP API and the status page. Reads only: nothing here can change data.

Callers do not need a token yet, because only you use this version, on your own machine.
Tokens and roles arrive together with the first agent.
"""
import json
import math
import sqlite3
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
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
from quant_service.monitor import pages
from quant_service.monitor.checks import overall, run_checks
from quant_service.registry import pages as strategy_pages
from quant_service.registry import store
from quant_service.rules.factors import FACTORS, FactorData


def create_app(config: Config) -> FastAPI:
    app = FastAPI(title="Quant trading service")
    # Refuses requests from other websites that try to reach this machine.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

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

    @app.get("/status", response_class=HTMLResponse)
    async def status(conn: Conn) -> str:
        now = datetime.now(UTC)
        checks = run_checks(conn, config.database, now)
        return pages.status_page(checks, _facts(conn), _runs(conn), _open_issues(conn), now.strftime("%Y-%m-%d %H:%M"))

    @app.get("/stock", response_class=HTMLResponse)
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
        checks = run_checks(conn, config.database, datetime.now(UTC))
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

    @app.get("/strategies", response_class=HTMLResponse)
    async def strategies_page(conn: Conn) -> str:
        return strategy_pages.strategies_page(store.all_versions(conn))

    @app.get("/strategies/{strategy_id}", response_class=HTMLResponse)
    async def strategy_page(conn: Conn, strategy_id: str) -> str:
        return strategy_pages.strategy_page(*strategy_or_404(conn, strategy_id))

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

    return app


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
