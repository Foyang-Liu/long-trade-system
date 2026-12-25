from datetime import timedelta

import pytest
from fake_sharadar import NOW
from fastapi.testclient import TestClient

from quant_service.api.app import create_app
from quant_service.ingestion.load import update
from quant_service.ingestion.sharadar import AccessDenied
from quant_service.monitor.checks import run_checks


@pytest.fixture
def client(config) -> TestClient:
    return TestClient(create_app(config), base_url="http://localhost")


def states(conn, config, now=NOW):
    return {check.name: check.status for check in run_checks(conn, config.database, now)}


def test_checks_follow_the_data(conn, config, provider, fake):
    assert states(conn, config)["Market data"] == "problem"
    update(conn, config, provider, NOW)
    assert states(conn, config)["Market data"] == "ok"
    assert states(conn, config, NOW + timedelta(days=1))["Market data"] == "warning"
    fake.key = "changed"
    with pytest.raises(AccessDenied):
        update(conn, config, provider, NOW)
    assert states(conn, config)["Data subscription"] == "problem"


def test_status_page_before_and_after_the_first_download(conn, config, provider, client):
    assert "Nothing downloaded yet" in client.get("/status").text
    update(conn, config, provider, NOW)
    assert "Latest downloads" in client.get("/status").text


def test_stock_page_shows_the_past(conn, config, provider, client):
    update(conn, config, provider, NOW)
    page = client.get("/stock", params={"symbol": "aaa", "as_of": "2024-06-07"}).text
    assert "AAA Inc" in page and "1,200.00" in page and "2024-06-10" not in page


def test_one_stock_with_its_latest_factors(conn, config, provider, client):
    update(conn, config, provider, NOW)
    found = client.get("/v1/instruments", params={"query": "AAA"}).json()[0]
    stock = client.get(f"/v1/instruments/{found['id']}", params={"as_of": "2024-07-01"}).json()
    assert stock["symbol"] == "AAA" and stock["factors"]["return_12m"] == pytest.approx(0)
    assert stock["factors"]["revenue_growth_1y"] is None  # Only one yearly report is known.
    assert client.get("/v1/instruments/999").json()["error"]["code"] == "NOT_FOUND"


def test_data_status_lists_runs_and_issues(conn, config, provider, client, fake):
    fake.tables["stocks"][-1].update(ticker="BBB", open=0)
    update(conn, config, provider, NOW)
    status = client.get("/v1/data/status").json()
    assert status["runs"][0]["status"] == "ok"
    assert [(i["symbol"], i["check_name"]) for i in status["open_issues"]] == [("BBB", "bad_price")]


def test_health(client):
    assert client.get("/v1/health").json() == {"status": "ok"}


@pytest.mark.parametrize("coverage, expected", [(0.985, "warning"), (0.99, "ok"), (1, "ok")])
def test_low_but_allowed_coverage_is_a_warning(conn, config, provider, coverage, expected):
    update(conn, config, provider, NOW)
    conn.execute("UPDATE data_runs SET coverage = ?", (coverage,))
    assert states(conn, config)["Market data"] == expected


def test_unknown_stock_is_escaped(client):
    page = client.get("/stock", params={"symbol": "<script>"}).text
    assert "<SCRIPT>" not in page and "No stock with symbol" in page


def test_api_returns_data(conn, config, provider, client):
    update(conn, config, provider, NOW)
    found = client.get("/v1/instruments", params={"query": "AAA"}).json()[0]
    prices = client.get(f"/v1/instruments/{found['id']}/prices", params={"as_of": "2024-06-07", "days": 3}).json()
    assert [p["close"] for p in prices] == [1200, 1200, 1200]
    assert len(client.get(f"/v1/instruments/{found['id']}/fundamentals").json()) == 2
    assert client.get("/v1/instruments/999/prices").status_code == 404
    assert client.get("/v1/data/status").json()["stored"]["Stocks"] == "3"


def test_other_websites_cannot_call_the_service(config):
    assert TestClient(create_app(config), base_url="http://evil.example").get("/v1/health").status_code == 400
