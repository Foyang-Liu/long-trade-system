from datetime import date

import numpy as np
import pytest
from fake_sharadar import NOW, SPLIT_DAY

from quant_service.data_view import DataView
from quant_service.ingestion.load import update


@pytest.fixture
def aaa(conn, config, provider) -> int:
    update(conn, config, provider, NOW)
    return conn.execute("SELECT id FROM instruments WHERE symbol = 'AAA'").fetchone()[0]


def test_before_a_split_prices_look_as_they_did_then(conn, aaa):
    last = DataView(conn, date(2024, 6, 7)).prices([aaa], 5).iloc[-1]
    assert (last.date, last.close, last.volume, last.close_with_dividends) == ("2024-06-07", 1200, 1e5, 1200)


def test_after_a_split_older_prices_are_comparable(conn, aaa):
    prices = DataView(conn, date.fromisoformat(SPLIT_DAY)).prices([aaa], 5)
    assert len(prices) == 5 and set(prices.close) == {120}


def test_share_numbers_before_a_split(conn, aaa):
    before = DataView(conn, date(2024, 6, 7)).fundamentals([aaa]).iloc[-1]
    after = DataView(conn, date(2024, 6, 10)).fundamentals([aaa]).iloc[-1]
    assert (before.eps, before.shares_outstanding) == (pytest.approx(6.0), 2460)
    assert (after.eps, after.shares_outstanding) == (pytest.approx(0.6), 24600)


def test_reports_are_hidden_until_filed(conn, aaa):
    def periods(day):
        return list(DataView(conn, day).fundamentals([aaa]).period_end)
    assert periods(date(2024, 5, 28)) == ["2023-12-31"]
    assert periods(date(2024, 5, 29)) == ["2023-12-31", "2024-03-31"]


def test_deleting_the_future_changes_nothing(conn, aaa):
    """The most important test: no answer may depend on later data."""
    day = date(2024, 6, 28)
    def answers():
        view = DataView(conn, day)
        return (view.prices([aaa], 100).to_csv(), view.fundamentals([aaa]).to_csv(),
                view.fundamentals([aaa], "last_12m").to_csv(), view.universe())
    before = answers()
    conn.execute("DELETE FROM daily_prices WHERE date > ?", (day.isoformat(),))
    conn.execute("DELETE FROM fundamentals WHERE known_at > ?", (day.isoformat(),))
    conn.execute("DELETE FROM universe_members WHERE month > ?", (day.isoformat()[:7],))
    assert answers() == before


def test_no_stocks_gives_empty_tables(conn, aaa):
    view = DataView(conn, date(2024, 6, 7))
    assert view.prices([], 5).empty and view.fundamentals([]).empty


def test_panel_agrees_with_prices(conn, aaa):
    """The backtest reads the panel and the stock page reads prices. Both must show the same numbers."""
    view = DataView(conn, date(2024, 6, 7))
    panel, prices = view.panel([aaa]), view.prices([aaa], 1000)
    assert list(panel.days.strftime("%Y-%m-%d")) == list(prices.date)
    assert panel.close[:, 0] == pytest.approx(prices.close) and panel.open[:, 0] == pytest.approx(prices.open)
    assert panel.total_return[:, 0] == pytest.approx(prices.close_with_dividends)


def test_wrong_prices_are_kept_out(conn, config, provider, fake):
    prices = {r["date"]: r for r in fake.tables["stocks"] if r["ticker"] == "AAA"}
    prices["2023-05-02"].update(open=0)
    prices["2023-09-01"].update(close=1200)
    update(conn, config, provider, NOW)
    stock = conn.execute("SELECT id FROM instruments WHERE symbol = 'AAA'").fetchone()[0]
    view = DataView(conn, date(2024, 7, 1))
    panel = view.panel([stock])
    assert np.isnan(panel.close[panel.days == "2023-05-02"]).all()  # Impossible: as if there were no price.
    assert list(panel.days[panel.suspect[:, 0]].strftime("%Y-%m-%d")) == ["2023-09-01", "2023-09-05"]
    assert view.price_issues([stock]) == 3 and "2023-05-02" not in set(view.prices([stock], 1000).date)


def test_panel_marks_allowed_stocks_per_month(conn, aaa):
    panel = DataView(conn, date(2024, 7, 1)).panel()
    old = conn.execute("SELECT id FROM instruments WHERE symbol = 'OLD'").fetchone()[0]
    member = panel.member[:, list(panel.ids).index(old)]
    assert member[panel.days == "2024-04-15"] and not member[panel.days == "2024-05-15"]
