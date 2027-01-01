import json
from datetime import date

import pandas as pd
import pytest
from conftest import TREND_RULE
from market import make_rule
from scanning import evening, put_on, scan_days

from quant_service.portfolio.journal import set_preference, skip_signal
from quant_service.portfolio.trades import record_trade
from quant_service.registry import store
from quant_service.research.backtest import History
from quant_service.rules.engine import evaluate
from quant_service.scanner import scan as scan_module
from quant_service.scanner.model import performance
from quant_service.scanner.scan import DataMissing, missed_days, scan
from quant_service.scanner.signals import list_signals

START, END = "2023-02-01", "2024-01-31"  # Contains the split of S00 and the end of S01.
ALWAYS = make_rule(buy_when={"all": [{"factor": "price_vs_avg_200d", "op": ">", "value": -10}]},
                   sell_when={"any": [{"factor": "price_vs_avg_200d", "op": "<", "value": -10}]},
                   rank_by="price_vs_avg_200d", max_positions=3)


def model_trades(conn, version):
    return sorted((p["instrument_id"], p["opened_on"], p["closed_on"], p["close_reason"], round(p["cost"]),
                   p["proceeds"] and round(p["proceeds"]))
                  for p in performance(conn, version).positions)


def test_day_by_day_gives_the_same_trades_as_the_backtest(conn, market):
    version = put_on(conn, TREND_RULE)
    scan_days(conn, market, START, END)
    history = History.load(conn, market, date.fromisoformat(END))
    result = history.simulate(TREND_RULE, evaluate(TREND_RULE, TREND_RULE.defaults(), history.data),
                              history.row(pd.Timestamp(START)))
    expected = sorted((int(t.instrument_id), str(t.opened_on.date()), None
                       if pd.isna(t.closed_on) else str(t.closed_on.date()),
                       None if t.reason == "still held" else str(t.reason), round(t.cost), None
                       if pd.isna(t.closed_on) else round(t.proceeds))
                      for t in result.trades.itertuples())
    model = performance(conn, version)
    assert model_trades(conn, version) == expected
    assert {reason for *_, reason, _, _ in expected} >= {"rule", None} and "2023-03-01" in model.values.index
    assert model.values["value"].to_numpy() == pytest.approx(result.values.to_numpy(), rel=1e-5)
    assert model.values["index_value"].to_numpy() == pytest.approx(history.index_values(result).to_numpy(), rel=1e-5)


def test_a_scan_does_not_see_the_future(conn, market):
    """Delete everything after the day, and the scan finds the same."""
    put_on(conn, TREND_RULE)
    day = date(2023, 6, 14)
    scan(conn, market, day, evening(day), send=True)
    found = [dict(row) for row in conn.execute("SELECT * FROM signals")]
    assert found
    for table in ("events", "signals", "scans", "model_buys", "model_values"):
        conn.execute(f"DELETE FROM {table}")
    for table, column in (("daily_prices", "date"), ("fundamentals", "known_at"), ("corporate_actions", "ex_date"),
                          ("universe_members", "month")):
        conn.execute(f"DELETE FROM {table} WHERE {column} > ?", (day.isoformat(),))
    conn.commit()
    scan(conn, market, day, evening(day), send=True)
    assert [dict(row) for row in conn.execute("SELECT * FROM signals")] == found


def test_running_a_day_twice_changes_nothing(conn, market):
    put_on(conn, ALWAYS)
    day = date(2023, 6, 14)
    assert scan(conn, market, day, evening(day), send=True) == 3
    before = list(conn.iterdump())
    assert scan(conn, market, day, evening(day), send=True) == 0
    assert list(conn.iterdump()) == before


def test_a_crash_in_the_middle_saves_nothing(conn, market, monkeypatch):
    put_on(conn, ALWAYS)
    before, save, calls = list(conn.iterdump()), scan_module.save_signal, []

    def crash(*args):
        calls.append(args)
        if len(calls) == 2:
            raise OSError("disk full")
        return save(*args)
    monkeypatch.setattr(scan_module, "save_signal", crash)
    with pytest.raises(OSError, match="disk full"):
        scan(conn, market, date(2023, 6, 14), evening("2023-06-14"), send=True)
    assert list(conn.iterdump()) == before


def test_trial_and_live_signals_are_marked(conn, market):
    put_on(conn, ALWAYS)
    put_on(conn, make_rule(**{**ALWAYS.model_dump(), "strategy": "live-rule", "max_positions": 2}), "live")
    scan(conn, market, date(2023, 6, 14), evening("2023-06-14"), send=True)
    assert sorted((s["strategy_id"], s["is_trial"])
                  for s in list_signals(conn)) == [("live-rule", False)] * 2 + [("test-rule", True)] * 3
    signal = list_signals(conn)[0]
    # 19 June is a holiday.
    assert signal["expires_on"] == "2023-06-29" and signal["earliest_normal_sell"] == "2023-09-15"
    assert [tuple(row) for row in conn.execute("SELECT recipient, COUNT(*) FROM events WHERE type = 'signal.created' "
                                               "GROUP BY recipient")] == [
        ("owner", 5), ("trader", 5)]


def test_a_missed_day_moves_the_model_but_sends_nothing(conn, market):
    version = put_on(conn, ALWAYS)
    assert missed_days(conn, date(2023, 6, 14)) == [date(2023, 6, 14)]
    scan(conn, market, date(2023, 6, 14), evening("2023-06-16"), send=False)
    assert missed_days(conn, date(2023, 6, 16)) == [date(2023, 6, 15), date(2023, 6, 16)]
    scan_days(conn, market, "2023-06-15", "2023-06-16")
    assert list_signals(conn) == [] and len(performance(conn, version).held) == 3


def test_blocked_stocks_give_no_buy_signal(conn, market):
    put_on(conn, ALWAYS)
    set_preference(conn, "s00", "block")
    for n in range(1, 12):
        set_preference(conn, f"S{n:02}", "block" if n > 2 else None)
    scan(conn, market, date(2023, 6, 14), evening("2023-06-14"), send=True)
    assert {s["symbol"] for s in list_signals(conn)} <= {"S01", "S02"}


def test_a_watched_stock_outside_the_list_is_signalled_once(conn, market):
    version = put_on(conn, make_rule(**{**ALWAYS.model_dump(), "max_positions": 1}))
    watched = conn.execute("SELECT id FROM instruments WHERE symbol = 'S05'").fetchone()[0]
    conn.execute("DELETE FROM universe_members WHERE instrument_id = ?", (watched,))
    conn.commit()
    scan(conn, market, date(2023, 6, 13), evening("2023-06-13"), send=True)
    set_preference(conn, "S05", "watch")
    scan_days(conn, market, "2023-06-14", "2023-07-06")  # Past the expiry of the first signal.
    found = [s for s in list_signals(conn) if s["symbol"] == "S05"]
    assert [s["date"] for s in found] == ["2023-06-14"] and found[0]["facts"]["watched"] is True
    assert watched not in performance(conn, version).held  # The model follows the rule, which may not buy it.


def test_a_missing_download_stops_the_scan(conn, market):
    with pytest.raises(DataMissing, match="no checked market data for 2024-07-02"):
        scan(conn, market, date(2024, 7, 2), evening("2024-07-02"), send=True)


# Stocks that you own

def own(conn, symbol="S02", day="2023-06-15", signal=None, price=None):
    close = conn.execute("SELECT close_as_traded FROM daily_prices p JOIN instruments i ON i.id = p.instrument_id "
                         "WHERE symbol = ? AND date = ?", (symbol, day)).fetchone()[0]
    return record_trade(conn, symbol, "buy", 10, price or close, 1, evening(day), date.fromisoformat(day), signal)


def fall_to(conn, symbol, factor, since):
    conn.execute("UPDATE daily_prices SET open = open * ?, high = high * ?, low = low * ?, close = close * ?, "
                 "close_with_dividends = close_with_dividends * ?, close_as_traded = close_as_traded * ? WHERE date "
                 ">= ? AND instrument_id = "
                 "(SELECT id FROM instruments WHERE symbol = ?)", (*[factor] * 6, since, symbol))
    conn.commit()


def sells(conn):
    return [(s["symbol"], s["date"], s["reason"], s["strategy_id"]) for s in reversed(list_signals(conn))
            if s["action"] == "sell"]


def test_your_own_date_and_price_decide_when_to_sell(conn, market):
    """The rule wants to sell every day, but may only after your 3 months."""
    rule = make_rule(**{**ALWAYS.model_dump(), "sell_when": {"any": [{"factor": "price_vs_avg_200d", "op": ">",
                                                                      "value": -10}]}})
    version = put_on(conn, rule)
    scan(conn, market, date(2023, 6, 14), evening("2023-06-14"), send=True)
    signal = list_signals(conn)[0]
    own(conn, signal["symbol"], "2023-06-20", signal["id"])
    assert list_signals(conn, "decided")[0]["id"] == signal["id"]
    with conn:
        store.change_status(conn, version, "retired", "Trial failed", "checks", evening("2023-06-20"))
    scan_days(conn, market, "2023-06-15", "2023-09-22")
    assert sells(conn) == [(signal["symbol"], "2023-09-20", "rule", "test-rule")]


def test_the_loss_limit_covers_every_stock_you_own(conn, market):
    own(conn, "S02")
    fall_to(conn, "S02", 0.3, "2023-07-03")
    scan_days(conn, market, "2023-06-30", "2023-07-07")
    assert sells(conn) == [("S02", "2023-07-03", "loss_limit", None)]
    facts = list_signals(conn)[0]["facts"]
    assert facts["bought_on"] == "2023-06-15" and facts["gain"] < -0.5


def test_a_split_is_not_a_loss(conn, market):
    own(conn, "S00", "2023-02-15")  # 4 for 1 on 1 March.
    scan_days(conn, market, "2023-02-27", "2023-03-03")
    assert sells(conn) == []


def test_a_reminder_comes_once_a_month_while_you_hold(conn, market):
    own(conn, "S02")
    fall_to(conn, "S02", 0.3, "2023-07-03")
    scan(conn, market, date(2023, 7, 3), evening("2023-07-03"), send=True)
    skip_signal(conn, list_signals(conn)[0]["id"], "I believe in it", evening("2023-07-04"))
    scan_days(conn, market, "2023-07-05", "2023-08-10")
    assert [day for _, day, _, _ in sells(conn)] == ["2023-07-03", "2023-08-03"]


def test_a_collapse_reported_on_a_missed_day_is_not_lost(conn, market):
    own(conn, "S02")
    stock = conn.execute("SELECT id FROM instruments WHERE symbol = 'S02'").fetchone()[0]
    scan(conn, market, date(2023, 8, 8), evening("2023-08-08"), send=True)
    conn.execute("UPDATE fundamentals SET total_equity = -5 WHERE instrument_id = ? AND known_at = '2023-08-10'",
                 (stock,))
    conn.commit()
    scan_days(conn, market, "2023-08-09", "2023-08-10", send=False)
    scan(conn, market, date(2023, 8, 11), evening("2023-08-11"), send=True)
    assert sells(conn) == [("S02", "2023-08-11", "financial_collapse", None)]


def test_signals_expire_after_ten_trading_days(conn, market):
    put_on(conn, ALWAYS)
    scan(conn, market, date(2023, 6, 14), evening("2023-06-14"), send=True)
    for day, status in (("2023-06-29", "new"), ("2023-06-30", "expired")):
        scan(conn, market, date.fromisoformat(day), evening(day),
             send=False) if day == "2023-06-30" else scan_days(conn, market, "2023-06-15", day)
        first_day = [s for s in list_signals(conn) if s["date"] == "2023-06-14"]
        assert {s["status"] for s in first_day} == {status}
    assert json.loads(conn.execute("SELECT payload FROM events LIMIT 1").fetchone()[0]) == {"signal_id": 1,
                                                                                            "action": "buy"}


def test_a_report_delivered_a_day_late_still_warns_and_reminds(conn, market):
    own(conn, "S02")
    scan_days(conn, market, "2023-08-09", "2023-08-10")  # The report of 10 August is not there yet.
    conn.execute("UPDATE fundamentals SET total_equity = -5 WHERE known_at = '2023-08-10' AND instrument_id = "
                 "(SELECT id FROM instruments WHERE symbol = 'S02')")
    conn.commit()
    scan_days(conn, market, "2023-08-11", "2023-09-20")
    assert [(day, reason) for _, day, reason, _ in sells(conn)] == [
        ("2023-08-11", "financial_collapse"), ("2023-09-11", "financial_collapse")]


def test_a_collapse_from_before_you_bought_gives_no_warning(conn, market):
    conn.execute("UPDATE fundamentals SET total_equity = -5 WHERE known_at = '2023-08-10'")
    conn.commit()
    own(conn, "S02", "2023-08-14")
    scan_days(conn, market, "2023-08-14", "2023-08-18")
    assert sells(conn) == []


def test_the_loss_limit_is_sent_after_an_earlier_collapse(conn, market):
    own(conn, "S02")
    conn.execute("UPDATE fundamentals SET total_equity = -5 WHERE known_at = '2023-08-10'")
    fall_to(conn, "S02", 0.3, "2023-08-16")
    scan_days(conn, market, "2023-08-10", "2023-08-18")
    assert [(day, reason) for _, day, reason, _ in sells(conn)] == [("2023-08-10", "financial_collapse"),
                                                                    ("2023-08-16", "loss_limit")]


def test_a_trial_never_starts_before_its_own_date(conn, market):
    scan(conn, market, date(2023, 6, 13), evening("2023-06-13"), send=True)
    version = put_on(conn, ALWAYS, now=evening("2023-06-16"))
    scan_days(conn, market, "2023-06-14", "2023-06-16", send=False)
    assert performance(conn, version) is None
    scan_days(conn, market, "2023-06-20", "2023-06-20")
    assert performance(conn, version).values.index[0] == pd.Timestamp("2023-06-20")


def test_a_watched_stock_on_the_list_is_signalled_even_if_the_model_has_no_room(conn, market):
    version = put_on(conn, make_rule(**{**ALWAYS.model_dump(), "max_positions": 1}))
    scan_days(conn, market, "2023-06-13", "2023-06-14")
    held = performance(conn, version).positions[0]["symbol"]
    other = next(s for s in ("S05", "S06") if s != held)
    set_preference(conn, other, "watch")
    scan_days(conn, market, "2023-06-15", "2023-07-07")
    assert [s["date"] for s in list_signals(conn) if s["symbol"] == other] == ["2023-06-15"]


def test_a_skipped_warning_does_not_hide_the_rules_own_sell_signal(conn, market):
    rule = make_rule(**{**ALWAYS.model_dump(), "sell_when": {"any": [{"factor": "price_vs_avg_200d", "op": ">",
                                                                      "value": -10}]}})
    put_on(conn, rule)
    scan(conn, market, date(2023, 6, 14), evening("2023-06-14"), send=True)
    signal = list_signals(conn)[0]
    own(conn, signal["symbol"], "2023-06-15", signal["id"])
    conn.execute("UPDATE fundamentals SET total_equity = -5 WHERE known_at = '2023-08-10'")
    conn.commit()
    scan_days(conn, market, "2023-06-15", "2023-08-10")
    warning = next(s for s in list_signals(conn) if s["action"] == "sell")
    skip_signal(conn, warning["id"], "I believe in it", evening("2023-08-11"))
    scan_days(conn, market, "2023-08-11", "2023-09-18")
    assert [(day, reason) for _, day, reason, _ in sells(conn)] == [
        ("2023-08-10", "financial_collapse"), ("2023-09-11", "financial_collapse"), ("2023-09-15", "rule")]
