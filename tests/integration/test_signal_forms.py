"""Recording what you did, in the browser and through the API."""
from datetime import date

import pytest
from clients import browser, owner
from fake_sharadar import NOW
from test_agent_api import RULE

from quant_service.portfolio.trades import list_trades
from quant_service.scanner.signals import get_signal, list_signals

FORM = {"shares": "3", "price": "50.25", "fee": "1", "traded_on": "2024-06-18"}


@pytest.fixture
def signal(conn, market):
    from scanning import put_on, scan_days
    put_on(conn, RULE)
    scan_days(conn, market, "2024-06-14", "2024-06-14")
    return list_signals(conn)[0]


@pytest.fixture
def client(market, signal):
    return browser(market)


def test_a_trade_is_recorded_from_the_page(conn, client, signal):
    page = client.get("/signals").text
    assert f'action="/signals/{signal["id"]}/trade"' in page and 'name="fee" type="number" required value="1"' in page
    done = client.post(f"/signals/{signal['id']}/trade", data=FORM)
    assert done.status_code == 303 and done.headers["location"] == "/signals?saved=1"
    trade, = list_trades(conn)
    assert (trade["symbol"], trade["side"], trade["shares"], trade["price"], trade["fees"], trade["traded_on"],
            trade["signal_id"]) == (
        signal["symbol"], "buy", 3, 50.25, 1, "2024-06-18", signal["id"])
    after = client.get("/signals?saved=1").text
    assert "Trade 1 is saved" in after and "Your decision: buy" in after
    assert f'action="/signals/{signal["id"]}/trade"' not in after


def test_a_double_click_saves_one_trade(conn, client, signal):
    client.post(f"/signals/{signal['id']}/trade", data=FORM)
    second = client.post(f"/signals/{signal['id']}/trade", data=FORM)
    assert second.status_code == 422 and "already decided" in second.text and len(list_trades(conn)) == 1


def test_a_skip_is_recorded_from_the_page(conn, client, signal):
    done = client.post(f"/signals/{signal['id']}/skip", data={"reasons": " Too <b>much</b> already "})
    assert done.headers["location"] == f"/signals?skipped={signal['id']}"
    page = client.get(done.headers["location"]).text
    assert "is skipped" in page and "Your decision: skip. Too &lt;b&gt;much&lt;/b&gt; already" in page
    assert client.post(f"/signals/{signal['id']}/trade", data=FORM).status_code == 422 and list_trades(conn) == []


@pytest.mark.parametrize("changes, message", [
    ({"shares": "0"}, "above zero"), ({"shares": "nan"}, "above zero"), ({"shares": ""}, "Shares: Field required"),
    ({"price": "<b>50"}, "Price: "), ({"traded_on": "2024-06-15"}, "market was closed"),
    ({"traded_on": "2999-01-02"}, "in the future"),
    ({"symbol": "S05"}, None)])
def test_a_mistake_is_explained_and_keeps_what_you_typed(conn, client, signal, changes, message):
    answer = client.post(f"/signals/{signal['id']}/trade", data={**FORM, **changes})
    if message is None:  # The form cannot change which stock it is about.
        assert answer.status_code == 303 and list_trades(conn)[0]["symbol"] == signal["symbol"]
        return
    assert answer.status_code == 422 and "Not saved." in answer.text and message in answer.text
    assert "<details open>" in answer.text and answer.text.count("Not saved.") == 1
    assert "price" in changes or 'value="50.25"' in answer.text
    assert "<b>50" not in answer.text and list_trades(conn) == [] and get_signal(conn, signal["id"])["status"] == "new"


def test_a_skip_needs_a_reason(conn, client, signal):
    assert client.post(f"/signals/{signal['id']}/skip", data={"reasons": "  "}).status_code == 422
    assert get_signal(conn, signal["id"])["status"] == "new"
    assert client.post("/signals/999/skip", data={"reasons": "x"}).status_code == 404


def test_the_same_through_the_api(conn, market, signal):
    client = owner(market)
    trade = {"symbol": signal["symbol"], "side": "buy", "shares": 3, "price": 50, "traded_on": "2024-06-18",
             "signal_id": signal["id"]}
    assert client.post("/v1/trades", json=trade).json() == {"id": 1}
    assert client.get("/v1/trades").json()[0]["fees"] == 1  # The usual fee.
    refused = client.post(f"/v1/signals/{signal['id']}/decision", json={"decision": "skip", "reasons": "x"})
    assert refused.status_code == 422 and "already traded" in refused.json()["error"]["message"]
    assert client.post("/v1/trades/1/void").json() == {"id": 1} and client.get("/v1/trades").json()[0]["voided_at"]
    assert client.post(f"/v1/signals/{signal['id']}/decision",
                       json={"decision": "skip", "reasons": "x"}).json()["status"] == "decided"
    assert client.post(f"/v1/signals/{signal['id']}/decision",
                       json={"decision": "buy", "reasons": "x"}).status_code == 422


def test_the_form_starts_with_the_last_trading_day():
    from quant_service.calendar import latest_trading_day
    assert latest_trading_day(date(2024, 7, 7)) == date(2024, 7, 5)
    assert latest_trading_day(NOW.date()) == date(2024, 7, 2)
