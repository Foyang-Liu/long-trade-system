from datetime import date

import pytest
from fake_sharadar import NOW, SPLIT_DAY

from quant_service.ingestion.load import update
from quant_service.portfolio import PortfolioError
from quant_service.portfolio.trades import books, list_trades, record_trade, void_trade
from quant_service.portfolio.value import portfolio


@pytest.fixture
def stocks(conn, config, provider):
    """AAA splits 10 for 1 on 2024-06-10: 1200 before, 120 after. BBB always costs 3."""
    update(conn, config, provider, NOW)
    return conn


def trade(conn, side, shares, price, day, symbol="AAA", fee=1):
    return record_trade(conn, symbol, side, shares, price, fee, NOW, date.fromisoformat(day))


def test_average_price_gain_and_split(stocks):
    trade(stocks, "buy", 2, 1000, "2024-06-03")
    trade(stocks, "buy", 2, 1200, "2024-06-05")
    owned, = books(stocks, date(2024, 6, 7)).owned
    assert (owned.shares, owned.average_price, owned.cost) == (4, 1100, 4402)
    trade(stocks, "sell", 10, 130, "2024-06-11")  # A quarter of the 40 shares after the split.
    result = books(stocks, date(2024, 7, 1))
    assert result.owned[0].shares == 30 and result.owned[0].average_price == pytest.approx(110)
    assert result.realized_gain == pytest.approx(10 * 130 - 1 - 4402 / 4)
    value = portfolio(stocks, date(2024, 7, 1))
    assert value.value == 30 * 120 and value.gain == pytest.approx(3600 - 4402 * 0.75)


def test_a_purchase_on_the_day_of_the_split_is_not_split_again(stocks):
    trade(stocks, "buy", 5, 120, SPLIT_DAY)
    assert books(stocks, date(2024, 7, 1)).owned[0].shares == 5


def test_the_clock_starts_at_the_first_purchase_and_again_after_selling_all(stocks):
    trade(stocks, "buy", 10, 3, "2024-02-01", "BBB")
    trade(stocks, "buy", 10, 3, "2024-03-01", "BBB")
    assert portfolio(stocks, date(2024, 7, 1)).stocks[0].earliest_normal_sell == "2024-05-01"
    trade(stocks, "sell", 20, 3, "2024-05-02", "BBB")
    assert books(stocks, date(2024, 7, 1)).owned == []
    trade(stocks, "buy", 1, 3, "2024-06-03", "BBB")
    assert books(stocks, date(2024, 7, 1)).owned[0].opened_on == date(2024, 6, 3)


@pytest.mark.parametrize("arguments, message", [
    (("sell", 1, 120, "2024-06-12"), "you held 0 shares"),
    (("buy", 0, 120, "2024-06-12"), "above zero"),
    (("buy", float("nan"), 120, "2024-06-12"), "above zero"),
    (("buy", 1, 120, "2024-07-03"), "in the future"),
    (("buy", 1, 120, "2024-06-15"), "market was closed"),
    (("buy", 1, 120, "2024-06-12", "NOPE"), "No stock with symbol NOPE"),
    (("buy", 1, 120, "2024-06-12", "AAA", -1), "fees cannot be negative")])
def test_impossible_trades_are_refused_and_not_saved(stocks, arguments, message):
    with pytest.raises(PortfolioError, match=message):
        trade(stocks, *arguments)
    assert list_trades(stocks) == []


def test_a_mistake_is_voided_not_deleted(stocks):
    wrong = trade(stocks, "buy", 100, 3, "2024-06-03", "BBB")
    void_trade(stocks, wrong, NOW)
    assert books(stocks, date(2024, 7, 1)).owned == [] and list_trades(stocks)[0]["voided_at"]
    with pytest.raises(PortfolioError, match="no trade 1 that still counts"):
        void_trade(stocks, wrong, NOW)


def test_a_purchase_that_was_sold_later_cannot_be_voided(stocks):
    bought = trade(stocks, "buy", 10, 3, "2024-06-03", "BBB")
    trade(stocks, "sell", 10, 3, "2024-06-04", "BBB")
    with pytest.raises(PortfolioError, match="cannot be sold"):
        void_trade(stocks, bought, NOW)
    assert not any(t["voided_at"] for t in list_trades(stocks))


def test_an_unknown_price_makes_the_total_unknown(stocks):
    trade(stocks, "buy", 10, 50, "2024-03-01", "OLD")  # Delisted on 28 March.
    result = portfolio(stocks, date(2024, 7, 1))
    assert result.stocks[0].value is None and result.value is None and result.gain is None
