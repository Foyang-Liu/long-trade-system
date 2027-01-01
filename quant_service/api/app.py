"""The HTTP API and the web pages. Who may use which address is in access.py."""
import json
import math
import sqlite3
from collections.abc import AsyncIterator
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from typing import Annotated
from urllib.parse import parse_qsl, urlencode

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from quant_service.advice import Refused, ReviewInvalid
from quant_service.advice.briefing import concentration, signal_briefing, stock_summary
from quant_service.advice.programs import SignOfLife, save_sign_of_life
from quant_service.advice.research import (
    NewNote,
    RoundEnd,
    close_round,
    open_practice_round,
    save_draft,
    save_note,
    start_final_test,
    start_training,
)
from quant_service.advice.research_facts import experiment_facts, research_briefing
from quant_service.advice.research_report import all_rounds, research_page
from quant_service.advice.reviews import Review, all_reviews, save_review
from quant_service.advice.runs import NewRun, RunResult, finish_run, list_runs, start_run
from quant_service.api.access import COOKIE, COOKIE_SECONDS, LoginNeeded, check_access, login_cookie, own_page, same
from quant_service.api.login import login_page
from quant_service.calendar import NEW_YORK, latest_trading_day
from quant_service.config import PRACTICE_PORT, Config
from quant_service.data_view import DataView
from quant_service.db import connect
from quant_service.jobs.queue import get_job
from quant_service.monitor import pages
from quant_service.monitor.alerts import list_alerts
from quant_service.monitor.checks import overall, run_checks
from quant_service.notifier.events import confirm_event, list_events
from quant_service.notifier.mailer import FolderMailer
from quant_service.notifier.texts import signals_email
from quant_service.portfolio import PortfolioError
from quant_service.portfolio import pages as portfolio_pages
from quant_service.portfolio.journal import NewDecision, journal, skip_signal
from quant_service.portfolio.trades import NewTrade, list_trades, save_trade, void_trade
from quant_service.portfolio.value import portfolio
from quant_service.registry import pages as strategy_pages
from quant_service.registry import store
from quant_service.registry.checks import CheckResult
from quant_service.registry.lifecycle import live_checks, trial_checks
from quant_service.registry.store import NotAllowed, Status
from quant_service.roles import Role
from quant_service.rules.factors import FACTORS, FactorData
from quant_service.rules.spec import RuleInvalid, parse_rule
from quant_service.scanner.model import Performance, performance
from quant_service.scanner.signals import get_signal, list_signals

PRACTICE_NOTE = ('<div class="card" style="margin:0 0 20px"><b>Practice copy.</b> '
                 'These signals and results are not real.</div>')


class RuleText(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rule: Annotated[str, Field(max_length=5_000)]  # YAML, as in strategies/.


def create_app(config: Config) -> FastAPI:
    def access(request: Request) -> None:
        check_access(config.keys, request)

    # The schema would need no key.
    app = FastAPI(title="Quant trading service", dependencies=[Depends(access)], openapi_url=None)
    # Refuses requests from other websites that try to reach this machine.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    class Page(HTMLResponse):
        def render(self, content: str) -> bytes:
            return super().render(content.replace("<main>", f"<main>{PRACTICE_NOTE}", 1)
                                  if config.is_practice else content)

    @app.exception_handler(StarletteHTTPException)
    async def problem(request: Request, error: StarletteHTTPException) -> Response:
        if not request.url.path.startswith("/v1"):
            return await http_exception_handler(request, error)
        code = {401: "KEY_NEEDED", 404: "NOT_FOUND"}.get(error.status_code, "NOT_ALLOWED")
        return api_error(error.status_code, code, error.detail)

    @app.exception_handler(Refused)
    async def refused(request: Request, error: Refused) -> Response:
        return api_error(409, error.code, str(error))

    @app.exception_handler(NotAllowed)
    async def does_not_fit_the_status(request: Request, error: NotAllowed) -> Response:
        return api_error(409, "NOT_ALLOWED", str(error))

    @app.exception_handler(RuleInvalid)
    @app.exception_handler(ReviewInvalid)
    @app.exception_handler(PortfolioError)
    async def does_not_fit(request: Request, error: Exception) -> Response:
        return api_error(422, "REQUEST_INVALID", str(error))

    @app.exception_handler(LoginNeeded)
    async def login_needed(request: Request, error: LoginNeeded) -> Response:
        wanted = f"{request.url.path}?{request.url.query}" if request.url.query else request.url.path
        return RedirectResponse(f"/login?{urlencode({'next': wanted if request.method == 'GET' else '/signals'})}", 303)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, error: RequestValidationError) -> Response:
        first = error.errors()[0]
        return api_error(422, "REQUEST_INVALID", first["msg"], str(first["loc"][-1]))

    async def database() -> AsyncIterator[sqlite3.Connection]:
        conn = connect(config.database)
        try:
            yield conn
        finally:
            conn.close()

    Conn = Annotated[sqlite3.Connection, Depends(database, scope="function")]

    @app.get("/v1/health")
    def health() -> dict:
        return {"status": "ok", "is_practice": config.is_practice}

    @app.get("/login", response_class=Page)
    async def login(next: str = "/status") -> str:
        return login_page(own_page(next), has_keys=config.keys.owner is not None)

    @app.post("/login", response_class=Page)
    async def log_in(request: Request) -> Response:
        sent = await form(request)
        target = own_page(sent.get("next", "/status"))
        if config.keys.owner is None or not same(sent.get("key", ""), config.keys.owner):
            return Page(login_page(target, has_keys=config.keys.owner is not None, wrong=True), 403)
        answer = RedirectResponse(target, 303)
        answer.set_cookie(COOKIE, login_cookie(config.keys.owner), COOKIE_SECONDS, httponly=True, samesite="lax")
        return answer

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
                "runs": [dict(run) for run in _runs(conn)],
                "open_issues": [dict(issue) for issue in _open_issues(conn)]}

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
        return {**dict(row), "factors": {name: value if math.isfinite(value) else None
                                         for name, value in newest.items()}}

    @app.get("/v1/instruments/{instrument_id}/summary")
    async def summary(conn: Conn, instrument_id: int, as_of: date | None = None) -> dict:
        existing(conn, instrument_id)
        return stock_summary(conn, instrument_id, as_of or datetime.now(NEW_YORK).date())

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
        models = {v["id"]: (model, _model_checks(conn, config, v, model)) for v in versions
                  if (model := performance(conn, v["id"]))}
        return strategy_pages.strategy_page(row, versions, models)

    @app.get("/signals", response_class=Page)
    async def signals_page(conn: Conn, saved: int | None = None, skipped: int | None = None) -> str:
        note = f"Signal {skipped} is skipped." if skipped else ""
        if saved:
            note = f"Trade {saved} is saved. If it is wrong, run: uv run quant void {saved}"
        return show_signals(conn, note)

    def show_signals(conn: sqlite3.Connection, note: str = "", rejected: portfolio_pages.Rejected | None = None) -> str:
        decisions = {row["signal_id"]: row for row in journal(conn) if row["decision"]}
        usual = {"traded_on": latest_trading_day(datetime.now(NEW_YORK).date()).isoformat(),
                 "fee": f"{config.backtest.broker_fee_usd:g}"}
        return portfolio_pages.signals_page(list_signals(conn), decisions, all_reviews(conn), usual, note, rejected)

    @app.post("/signals/{signal_id}/trade", response_class=Page)
    async def trade_from_page(conn: Conn, request: Request, signal_id: int) -> Response:
        signal, sent = found_or_404(get_signal(conn, signal_id), "signal"), await form(request)
        try:
            undecided(signal)
            trade = NewTrade.model_validate({**{k: v for k, v in sent.items() if v.strip()}, "symbol": signal["symbol"],
                                             "side": signal["action"], "signal_id": signal_id})
            number = save_trade(conn, trade, config.backtest.broker_fee_usd, datetime.now(UTC))
        except (ValidationError, PortfolioError) as error:
            return Page(show_signals(conn, rejected=portfolio_pages.Rejected(signal_id, portfolio_pages.explain(error),
                                                                             sent)), 422)
        return RedirectResponse(f"/signals?saved={number}", 303)

    @app.post("/signals/{signal_id}/skip", response_class=Page)
    async def skip_from_page(conn: Conn, request: Request, signal_id: int) -> Response:
        signal, sent = found_or_404(get_signal(conn, signal_id), "signal"), await form(request)
        try:
            undecided(signal)
            skip_signal(conn, signal_id, NewDecision.model_validate({**sent, "decision": "skip"}).reasons,
                        datetime.now(UTC))
        except (ValidationError, PortfolioError) as error:
            return Page(show_signals(conn, rejected=portfolio_pages.Rejected(signal_id, portfolio_pages.explain(error),
                                                                             sent)), 422)
        return RedirectResponse(f"/signals?skipped={signal_id}", 303)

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

    @app.post("/v1/strategies/validate")
    async def validate(sent: RuleText) -> dict:
        """Checks a rule without saving it."""
        return parse_rule(sent.rule).model_dump(mode="json")

    @app.post("/v1/strategies", status_code=201)
    async def new_draft(conn: Conn, request: Request, sent: RuleText) -> dict:
        """A new strategy, or the next version of the one with this name."""
        return _with_json(save_draft(conn, request.state.role, sent.rule, datetime.now(UTC)))

    @app.get("/v1/strategies/{strategy_id}")
    async def strategy(conn: Conn, strategy_id: str) -> dict:
        row, versions = strategy_or_404(conn, strategy_id)
        return {**dict(row), "versions": [
            {**_with_json(v), "experiments": [_with_json(e) for e in v["experiments"]],
             "checks": [vars(c) for c in v["checks"]], "history": [dict(h) for h in v["history"]]} for v in versions]}

    @app.get("/v1/versions/{version_id}/experiments")
    async def experiments(conn: Conn, version_id: int) -> list[dict]:
        return [_with_json(row) for row in store.experiments(conn, version_id)]

    @app.post("/v1/versions/{version_id}/experiments", status_code=202)
    async def train(conn: Conn, request: Request, version_id: int) -> dict:
        """The answer is the job. The training itself runs in the background."""
        return dict(start_training(conn, request.state.role, version_id, datetime.now(UTC)))

    @app.post("/v1/versions/{version_id}/submit", status_code=202)
    async def submit(conn: Conn, request: Request, version_id: int) -> dict:
        """The final test, also in the background. It cannot be undone."""
        return dict(start_final_test(conn, config, request.state.role, version_id, datetime.now(UTC)))

    @app.get("/v1/versions/{version_id}/checks")
    async def checks_of_version(conn: Conn, version_id: int) -> list[dict]:
        return [vars(check) for check in store.newest_checks(conn, version_id)]

    @app.get("/v1/experiments/{experiment_id}")
    async def experiment(conn: Conn, request: Request, experiment_id: int) -> dict:
        """The Researcher gets it in short, and of a final test only whether it was passed."""
        if request.state.role == Role.RESEARCHER:
            return found_or_404(experiment_facts(conn, experiment_id), "experiment")
        row = conn.execute("SELECT * FROM experiments WHERE id = ?", (experiment_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "No such experiment")
        trials = conn.execute("SELECT round, trial_no, params, train_result, test_result FROM experiment_trials "
                              "WHERE experiment_id = ? ORDER BY round, trial_no", (experiment_id,))
        return {**_with_json(row), "trials": [_with_json(trial) for trial in trials]}

    @app.get("/research", response_class=Page)
    async def rounds_page(conn: Conn) -> str:
        return research_page(all_rounds(conn))

    @app.get("/v1/research/briefing")
    async def briefing_for_research(conn: Conn) -> dict:
        return research_briefing(conn, config, datetime.now(UTC))

    @app.post("/v1/research/notes", status_code=201)
    async def note(conn: Conn, note: NewNote) -> dict:
        return save_note(conn, note, datetime.now(UTC))

    @app.post("/v1/research/rounds/{round_id}/finish")
    async def finish_round(conn: Conn, round_id: int, end: RoundEnd) -> dict:
        close_round(conn, round_id, end, datetime.now(UTC))
        return {"id": round_id}

    @app.get("/v1/versions/{version_id}/performance")
    async def performance_of_version(conn: Conn, version_id: int) -> dict:
        model, version = performance(conn, version_id), store.get_version(conn, version_id)
        if model is None or version is None:
            raise HTTPException(404, "This version has no model portfolio")
        values = [{"date": day.date().isoformat(), **row}
                  for day, row in zip(model.values.index, model.values.to_dict("records"), strict=True)]
        return {"values": values, "positions": model.positions,
                "checks": [vars(c) for c in _model_checks(conn, config, version, model)]}

    @app.get("/v1/signals")
    async def signals(conn: Conn, status: str | None = None) -> list[dict]:
        return list_signals(conn, status)

    @app.get("/v1/signals/{signal_id}")
    async def signal(conn: Conn, signal_id: int) -> dict:
        return found_or_404(get_signal(conn, signal_id), "signal")

    @app.get("/v1/signals/{signal_id}/briefing")
    async def briefing(conn: Conn, signal_id: int) -> dict:
        return signal_briefing(conn, found_or_404(get_signal(conn, signal_id), "signal"), datetime.now(UTC))

    @app.post("/v1/signals/{signal_id}/review", status_code=201)
    async def review_signal(conn: Conn, signal_id: int, review: Review) -> dict:
        signal, now = found_or_404(get_signal(conn, signal_id), "signal"), datetime.now(UTC)
        too_much = concentration(conn, signal["instrument_id"], now.astimezone(NEW_YORK).date())["too_concentrated"]
        return save_review(conn, signal, review, too_much, now)

    @app.post("/v1/signals/{signal_id}/decision", status_code=201)
    async def decide(conn: Conn, signal_id: int, decision: NewDecision) -> dict:
        """Only to skip. Buying or selling is decided by recording the trade."""
        found_or_404(get_signal(conn, signal_id), "signal")
        skip_signal(conn, signal_id, decision.reasons, datetime.now(UTC))
        return get_signal(conn, signal_id)

    @app.post("/v1/agent-runs", status_code=201)
    async def new_run(conn: Conn, request: Request, run: NewRun) -> dict:
        return start_run(conn, request.state.role, run, datetime.now(UTC), config.agents)

    @app.post("/v1/agent-runs/{run_id}/finish")
    async def end_run(conn: Conn, request: Request, run_id: int, result: RunResult) -> dict:
        return finish_run(conn, request.state.role, run_id, result, datetime.now(UTC))

    @app.post("/v1/agent-program")
    async def agent_is_alive(conn: Conn, request: Request, sign: SignOfLife) -> dict:
        """The program of an agent sends this every minute."""
        save_sign_of_life(conn, request.state.role, sign, datetime.now(UTC))
        return {"status": "ok"}

    if config.is_practice:
        @app.post("/v1/practice/round", status_code=201)
        async def practice_round(conn: Conn) -> dict:
            return {"id": open_practice_round(conn, datetime.now(UTC))["id"]}

        @app.post("/v1/practice/email")
        async def practice_email(conn: Conn, reviews: dict[int, Review | None]) -> dict:
            """Writes the emails that you would get about these signals to files, one for each day. Nothing is saved
            or sent."""
            by_day: dict[str, list[dict]] = {}
            for signal in (found_or_404(get_signal(conn, number), "signal") for number in reviews):
                by_day.setdefault(signal["date"], []).append(signal)
            known = {number: review.model_dump() for number, review in reviews.items() if review}
            mailer, page = FolderMailer(config.database.parent / "emails"), f"http://localhost:{PRACTICE_PORT}/signals"
            return {"paths": [str(mailer.send(*signals_email(by_day[day], known, page))) for day in sorted(by_day)]}

    @app.get("/v1/agent-runs")
    async def runs(conn: Conn) -> list[dict]:
        return list_runs(conn)

    @app.get("/v1/portfolio")
    async def holdings(conn: Conn) -> dict:
        return asdict(portfolio(conn, datetime.now(NEW_YORK).date()))

    @app.get("/v1/trades")
    async def trades(conn: Conn) -> list[dict]:
        return [dict(row) for row in list_trades(conn)]

    @app.post("/v1/trades", status_code=201)
    async def record(conn: Conn, trade: NewTrade) -> dict:
        return {"id": save_trade(conn, trade, config.backtest.broker_fee_usd, datetime.now(UTC))}

    @app.post("/v1/trades/{trade_id}/void")
    async def void(conn: Conn, trade_id: int) -> dict:
        void_trade(conn, trade_id, datetime.now(UTC))
        return {"id": trade_id}

    @app.get("/v1/journal")
    async def signals_and_decisions(conn: Conn) -> list[dict]:
        return [dict(row) for row in journal(conn)]

    @app.get("/v1/jobs/{job_id}")
    async def job(conn: Conn, job_id: int) -> dict:
        return dict(found_or_404(get_job(conn, job_id), "job"))

    @app.get("/v1/events")
    async def events(conn: Conn, request: Request, status: str | None = None) -> list[dict]:
        """Only your own."""
        return list_events(conn, request.state.role, status)

    @app.post("/v1/events/{event_id}/confirm")
    async def confirm(conn: Conn, request: Request, event_id: int) -> dict:
        return found_or_404(confirm_event(conn, request.state.role, event_id), "event")

    @app.get("/v1/monitor/checks")
    async def monitor_checks(conn: Conn) -> list[dict]:
        """As last recorded by the daily service. /v1/data/status runs them now."""
        return [dict(row) for row in conn.execute("SELECT * FROM check_status ORDER BY check_name")]

    @app.get("/v1/monitor/history")
    async def monitor_history(conn: Conn, days: int = 30) -> dict:
        since = (datetime.now(UTC) - timedelta(days=days)).isoformat()
        return {"changes": [dict(row) for row in conn.execute("SELECT * FROM check_history WHERE changed_at >= ? "
                                                              "ORDER BY id DESC", (since,))],
                "scans": [dict(row) for row in conn.execute("SELECT * FROM scans WHERE finished_at >= ? ORDER BY date "
                                                            "DESC", (since,))]}

    @app.get("/v1/monitor/alerts")
    async def alerts(conn: Conn) -> list[dict]:
        return [dict(row) for row in list_alerts(conn)]

    return app


def api_error(status: int, code: str, message: str, field: str | None = None) -> JSONResponse:
    """One shape for all API errors (service design, section 5.4)."""
    return JSONResponse({"error": {"code": code, "message": message, "field": field}}, status)


async def form(request: Request) -> dict[str, str]:
    """The fields of a form on one of our own pages."""
    return dict(parse_qsl((await request.body()).decode(errors="replace"), keep_blank_values=True))


def undecided(signal: dict) -> None:
    """Stops a double click from saving a trade twice."""
    if signal["status"] == "decided":
        raise PortfolioError(f"You already decided on signal {signal['id']}. To add another trade, run: "
                             f"uv run quant {signal['action']} {signal['symbol']} SHARES PRICE --signal {signal['id']}")


def found_or_404[T](found: T | None, what: str) -> T:
    if found is None:
        raise HTTPException(404, f"No such {what}")
    return found


def _model_checks(conn: sqlite3.Connection, config: Config, version: sqlite3.Row | dict,
                  model: Performance) -> list[CheckResult]:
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
