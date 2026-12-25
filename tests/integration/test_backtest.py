"""From download to report, with a made-up market of 12 companies."""
import json
from dataclasses import replace
from datetime import date

import numpy as np
import pytest
from conftest import TREND_RULE as RULE
from fake_sharadar import NOW

from quant_service.data_view import DataView
from quant_service.ingestion.load import update
from quant_service.research.backtest import NotEnoughData, run_backtest
from quant_service.research.report import save_report
from quant_service.rules.engine import evaluate
from quant_service.rules.factors import FACTORS, FactorData


def test_backtest_runs_and_trades(conn, market):
    result = run_backtest(conn, market, RULE)
    assert result.summary["closed_trades"] > 5
    assert result.values.index[0].year == 2021  # The first year is needed to calculate the factors.
    assert result.values.notna().all().all() and (result.values["invested"] <= 1.000001).all()


def test_the_reserved_years_stay_out_of_a_backtest(conn, market):
    """With the paid data, looking at them early would make the final test worthless."""
    for as_of in (None, date(2024, 7, 1)):
        assert run_backtest(conn, market, RULE, as_of=as_of).summary["end"] == "2023-12-29"
    assert run_backtest(conn, replace(market, mode="sample"), RULE).summary["end"] == "2024-07-01"


def test_full_mode_does_not_accept_the_sample(conn, config, full_config, provider):
    update(conn, config, provider, NOW)
    with pytest.raises(NotEnoughData, match="quant update"):
        run_backtest(conn, full_config, RULE)


def test_wrong_prices_are_mentioned_in_the_report(conn, market, provider, fake):
    next(r for r in fake.tables["stocks"] if r["ticker"] == "S05" and r["date"] == "2023-05-02").update(open=0)
    update(conn, market, provider, NOW)
    assert any(w.startswith("1 daily prices looked wrong") for w in run_backtest(conn, market, RULE).warnings)


def test_later_data_does_not_change_earlier_trades(conn, market):
    """The most important test for a backtest: it may not use the future."""
    whole = run_backtest(conn, market, RULE)
    cut = date(2023, 11, 30)
    for table, column in [("daily_prices", "date"), ("fundamentals", "known_at"), ("corporate_actions", "ex_date")]:
        conn.execute(f"DELETE FROM {table} WHERE {column} > ?", (cut.isoformat(),))
    conn.execute("DELETE FROM universe_members WHERE month > ?", (cut.isoformat()[:7],))
    short = run_backtest(conn, market, RULE, as_of=cut)
    expected = whole.values["rule"][:cut.isoformat()]
    assert len(short.values) == len(expected) > 200
    np.testing.assert_allclose(short.values["rule"], expected, rtol=1e-5)
    opened = whole.trades[whole.trades.opened_on <= cut.isoformat()]
    assert list(zip(short.trades.symbol, short.trades.opened_on, strict=True)) == list(
        zip(opened.symbol, opened.opened_on, strict=True))


@pytest.mark.parametrize("day", [date(2023, 2, 28), date(2023, 12, 15)])  # Before and after the split.
def test_factors_are_the_same_in_the_backtest_and_on_the_day(conn, market, day):
    """A later split or report must not change what the daily scan would have seen."""
    def factors(as_of):
        view = DataView(conn, as_of)
        panel = view.panel(range(1, 13))
        return panel, FactorData(panel, view.fundamentals(panel.ids, "last_12m"))
    (panel, then), (later_panel, later) = factors(day), factors(date(2024, 7, 1))
    row = later_panel.days.get_loc(day.isoformat())
    assert panel.days[-1] == later_panel.days[row]
    for name in FACTORS:
        np.testing.assert_allclose(then.get(name)[-1], later.get(name)[row], rtol=1e-3, atol=1e-6, err_msg=name)


def test_parameters_are_used(conn, market):
    view = DataView(conn, date(2024, 7, 1))
    panel = view.panel()
    data = FactorData(panel, view.fundamentals(panel.ids, "last_12m"))
    loose, strict = (evaluate(RULE, {"buy": level}, data).buy.sum() for level in (0.6, 0.7))
    assert loose > strict > 0


def test_report_files(conn, market, tmp_path):
    path = save_report(run_backtest(conn, market, RULE), tmp_path, NOW)
    page = path.read_text()
    assert "Loss limit: 50%" in page and "$1 per trade" in page
    assert "Year by year" in page and "&lt;b&gt;that rose" in page and "<b>that rose" not in page
    assert {p.name for p in path.parent.iterdir()} == {"report.html", "trades.csv", "daily_values.csv", "summary.json"}
    summary = json.loads((path.parent / "summary.json").read_text())
    assert summary["params"] == {"buy": 0.7} and summary["closed_trades"] > 0
    assert summary["settings"]["loss_limit"] == 0.5 and summary["settings"]["broker_fee_usd"] == 1


def test_without_enough_data(conn, full_config, provider, fake):
    with pytest.raises(NotEnoughData, match="quant update"):
        run_backtest(conn, full_config, RULE)
    for table in ("stocks", "funds"):
        fake.tables[table] = [row for row in fake.tables[table] if row["date"] > "2024-01-31"]
    update(conn, full_config, provider, NOW)
    with pytest.raises(NotEnoughData, match="history"):
        run_backtest(conn, full_config, RULE)
