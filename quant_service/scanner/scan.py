"""The daily scan: model portfolios, buy signals, and sell signals for the stocks you own.

Everything found for one day is saved in one step, or not at all.
"""
import json
import sqlite3
from collections.abc import Iterator
from datetime import date, datetime

import numpy as np
import pandas as pd

from quant_service.config import Config
from quant_service.db.queries import last_good_day
from quant_service.portfolio import Preference
from quant_service.portfolio.journal import preferences
from quant_service.portfolio.trades import OwnedStock, books
from quant_service.registry import store
from quant_service.registry.lifecycle import review
from quant_service.registry.store import Status
from quant_service.research.backtest import History
from quant_service.rules.engine import (
    Holding,
    SellReason,
    Side,
    Signals,
    evaluate,
    reasons_to_sell,
    warnings_only,
)
from quant_service.rules.spec import MIN_HOLDING_MONTHS, Rule
from quant_service.scanner.model import advance
from quant_service.scanner.signals import (
    NewSignal,
    buy_signal_is_open,
    expire_signals,
    last_buy_signal,
    save_signal,
    sell_signal_is_due,
)

MARKET = "US"


class DataMissing(Exception):
    """The day's market data is not there or did not pass its checks."""


def missed_days(conn: sqlite3.Connection, newest: date) -> list[date]:
    """Trading days that still need a scan, up to and including `newest`. The very first scan is only for `newest`."""
    last = conn.execute("SELECT MAX(date) FROM scans WHERE market = ?", (MARKET,)).fetchone()[0]
    if last is None:
        return [newest]
    return [date.fromisoformat(row[0]) for row in conn.execute(
        "SELECT date FROM trading_days WHERE market = ? AND date > ? AND date <= ? ORDER BY date", (MARKET, last, newest.isoformat()))]


def scan(conn: sqlite3.Connection, config: Config, day: date, now: datetime, send: bool) -> int:
    """Scan one day. With `send` false, only the model portfolios move on. Returns the number of signals."""
    if (last_good_day(conn, config.mode) or "") < day.isoformat():
        raise DataMissing(f"There is no checked market data for {day} yet. Run: quant update")
    if conn.execute("SELECT 1 FROM scans WHERE market = ? AND date = ?", (MARKET, day.isoformat())).fetchone():
        return 0
    versions = [store.get_version(conn, v["id"]) for status in (Status.PAPER, Status.LIVE) for v in store.all_versions(conn, status)
                if store.trial_began(conn, v["id"]) <= day]  # A missed day from before the trial does not count for it.
    owned = books(conn, day).owned if send else []
    wishes = preferences(conn)
    watched = {instrument_id for instrument_id, mode in wishes.items() if mode == Preference.WATCH}
    signals_found: list[NewSignal] = []
    if versions or owned:  # Slow with the full history, so before the transaction. Otherwise nothing else could save meanwhile.
        days = _Scan(conn, config, day, {stock.instrument_id for stock in owned} | watched)
        for version in versions:
            days.signals(version)
    with conn:
        expire_signals(conn, day)
        if versions or owned:
            for version in versions:
                rule, signals = days.rule(version), days.signals(version)
                decision = advance(conn, version["id"], rule, days.history, signals)
                if send:
                    signals_found += days.buys(version, decision.buys, watched, wishes)
            for stock in owned:
                signals_found += days.sells(stock)
        for signal in signals_found:
            save_signal(conn, signal, day, now, config.signals)
        if send:
            review(conn, config, day, now)
        conn.execute("INSERT INTO scans VALUES (?, ?, ?, ?, ?)", (MARKET, day.isoformat(), send, len(signals_found), now.isoformat()))
    return len(signals_found)


class _Scan:
    """Market data and rules for one day."""

    def __init__(self, conn: sqlite3.Connection, config: Config, day: date, also: set[int]):
        self.conn, self.config, self.day = conn, config, day
        self.history = History.load(conn, config, day, also)
        self.row = len(self.history.panel.days) - 1
        if self.row < 0 or self.history.panel.days[self.row].date() != day:
            raise DataMissing(f"{day} is not a trading day with prices")
        self._column = {int(instrument_id): column for column, instrument_id in enumerate(self.history.panel.ids)}
        self._signals: dict[int, Signals] = {}

    @staticmethod
    def rule(version: sqlite3.Row) -> Rule:
        return Rule.model_validate_json(version["rule"])

    def signals(self, version: sqlite3.Row) -> Signals:
        if version["id"] not in self._signals:
            rule = self.rule(version)
            params = json.loads(version["chosen_params"]) if version["chosen_params"] else rule.defaults()
            self._signals[version["id"]] = evaluate(rule, params, self.history.data)
        return self._signals[version["id"]]

    def buys(self, version: sqlite3.Row, decided: list[int], watched: set[int], wishes: dict[int, str]) -> Iterator[NewSignal]:
        """What the model portfolio buys, and any watched stock that meets the buy conditions."""
        rule, signals, panel = self.rule(version), self.signals(version), self.history.panel
        extra = [column for column in (self._column[i] for i in sorted(watched)) if column not in decided
                 and signals.qualifies[self.row, column] and self._is_news(version["id"], signals, column)]
        for column in [*decided, *extra]:
            instrument_id = int(panel.ids[column])
            if wishes.get(instrument_id) == Preference.BLOCK or buy_signal_is_open(self.conn, version["id"], instrument_id):
                continue
            facts = self._facts(column, rule)
            if column in extra:
                facts["watched"] = True
            yield NewSignal(version["id"], instrument_id, Side.BUY, SellReason.RULE, version["status"] == Status.PAPER, facts)

    def _is_news(self, version_id: int, signals: Signals, column: int) -> bool:
        """A watched stock is signalled again only if it stopped qualifying since the last signal."""
        last = last_buy_signal(self.conn, version_id, int(self.history.panel.ids[column]))
        return last is None or not signals.qualifies[self.history.row(pd.Timestamp(last)):self.row, column].all()

    def sells(self, stock: OwnedStock) -> Iterator[NewSignal]:
        """The sell rules of the version you followed, with your own purchase date and price."""
        column = self._column[stock.instrument_id]
        version = store.get_version(self.conn, stock.version_id) if stock.version_id else None
        rule = self.rule(version) if version else None
        signals = self.signals(version) if version else warnings_only(self.history.data)
        holding, limit = Holding(column, pd.Timestamp(stock.opened_on), stock.average_price), self.config.backtest.loss_limit
        months = rule.min_holding_months if rule else MIN_HOLDING_MONTHS
        close = float(self.history.panel.close[self.row, column])
        # Every reason counts by itself: you may have skipped the signal about one when the next one comes.
        for reason in reasons_to_sell(signals, self.row, holding, limit, months):
            facts = {**self._facts(column, rule), "bought_on": stock.opened_on.isoformat(), "average_price": stock.average_price,
                     "gain": close / stock.average_price - 1 if np.isfinite(close) else None}
            signal = NewSignal(version["id"] if version else None, stock.instrument_id, Side.SELL, reason,
                               bool(version) and version["status"] == Status.PAPER, facts)
            if sell_signal_is_due(self.conn, signal, stock.opened_on, self.day, self.config.signals):
                yield signal

    def _facts(self, column: int, rule: Rule | None) -> dict:
        names = [c.factor for c in (*rule.buy_when.all, *rule.sell_when.any)] + [rule.rank_by] if rule else []
        values = {"close": self.history.panel.close[self.row, column],
                  **{name: self.history.data.get(name)[self.row, column] for name in dict.fromkeys(names)}}
        return {name: float(value) if np.isfinite(value) else None for name, value in values.items()}
