import re
from dataclasses import replace

import pytest
from clients import ADDRESS, browser, nobody, owner, researcher, trader
from fastapi.routing import APIRoute

from quant_service.api.app import create_app
from quant_service.config import Keys

NOW_FOR_THE_TRADER = {
    "GET /v1/events", "POST /v1/events/{event_id}/confirm", "POST /v1/agent-runs",
    "POST /v1/agent-runs/{run_id}/finish",
    "GET /v1/signals/{signal_id}/briefing", "POST /v1/signals/{signal_id}/review", "POST /v1/agent-program",
    "GET /v1/instruments/{instrument_id}/summary"}
NOW_FOR_THE_RESEARCHER = {
    "GET /v1/events", "POST /v1/events/{event_id}/confirm", "POST /v1/agent-runs",
    "POST /v1/agent-runs/{run_id}/finish", "POST /v1/agent-program", "GET /v1/research/briefing",
    "POST /v1/research/notes", "POST /v1/research/rounds/{round_id}/finish", "POST /v1/strategies/validate",
    "POST /v1/strategies", "POST /v1/versions/{version_id}/experiments", "POST /v1/versions/{version_id}/submit",
    "GET /v1/experiments/{experiment_id}"}
ONLY_FOR_AGENTS = {a for a in NOW_FOR_THE_TRADER if a.startswith("POST")} | {
    "POST /v1/research/notes", "POST /v1/research/rounds/{round_id}/finish"}
OPEN = {"GET /v1/health", "GET /login", "POST /login"}


def every_address(config) -> list[str]:
    return [f"{method} {route.path}" for route in create_app(config).routes if isinstance(route, APIRoute)
            for method in route.methods]


def status_of(client, address) -> int:
    method, path = address.split(" ")
    return client.request(method, re.sub(r"\{\w+\}", "1", path)).status_code


def test_every_address_is_closed_to_callers_it_is_not_for(config, conn):
    """Goes through the addresses that really exist, so a new one is the owner's alone until this list says
    otherwise."""
    addresses = every_address(config)
    assert len(addresses) > 35 and set(addresses) >= NOW_FOR_THE_TRADER | NOW_FOR_THE_RESEARCHER | OPEN
    for address in set(addresses) - OPEN:
        assert status_of(nobody(config), address) == (401 if " /v1" in address else 303), address
        assert (status_of(trader(config), address) != 403) == (address in NOW_FOR_THE_TRADER), address
        assert (status_of(researcher(config), address) != 403) == (address in NOW_FOR_THE_RESEARCHER), address
        assert (status_of(owner(config), address) != 403) == (address not in ONLY_FOR_AGENTS), address


def test_a_wrong_key_is_refused_and_not_repeated(config):
    answer = nobody(config).get("/v1/events", headers={"Authorization": "Bearer wrong-key"})
    assert answer.status_code == 401 and answer.json()["error"]["code"] == "KEY_NEEDED"
    assert "wrong-key" not in answer.text
    assert nobody(config).get("/v1/events", headers={"Authorization": "Bearer é".encode()}).status_code == 401


def test_logging_in_once_opens_the_page_you_wanted(config, conn):
    client = nobody(config)
    asked = client.get("/stock?symbol=AAA&as_of=2024-06-07")
    assert asked.status_code == 303 and asked.headers["location"].startswith("/login?next=%2Fstock")
    login = client.get(asked.headers["location"])
    assert 'value="/stock?symbol=AAA&amp;as_of=2024-06-07"' in login.text
    assert client.post("/login", data={"key": "wrong"}).status_code == 403 and not client.cookies
    done = client.post("/login", data={"key": config.keys.owner, "next": "/stock?symbol=AAA&as_of=2024-06-07"})
    assert done.headers["location"] == "/stock?symbol=AAA&as_of=2024-06-07"
    cookie = done.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie and config.keys.owner not in cookie
    assert client.get("/signals").status_code == client.get("/v1/portfolio").status_code == 200


def test_the_traders_key_does_not_log_in(config):
    assert nobody(config).post("/login", data={"key": config.keys.trader}).status_code == 403


def test_a_new_key_ends_every_login(config, conn, tmp_path):
    old = browser(config)
    client = nobody(replace(config, keys=Keys(owner="another-owner-key-for-the-tests-00000")))
    client.cookies = old.cookies
    assert client.get("/status").status_code == 303


@pytest.mark.parametrize("origin", ["http://localhost:3000", "https://evil.example", "null", None])
def test_another_website_cannot_send_a_form_in_your_name(config, conn, origin):
    client = browser(config)
    client.headers.pop("Origin")
    headers = {"Origin": origin} if origin else {}
    assert client.post("/v1/trades/1/void", headers=headers).status_code == 403
    assert client.post("/v1/trades/1/void", headers={"Origin": ADDRESS}).status_code == 422  # There is no such trade.


def test_without_keys_nobody_gets_in(config, conn):
    client = nobody(replace(config, keys=Keys()))
    assert "quant keys" in client.get("/login").text
    assert client.post("/login", data={"key": ""}).status_code == 403
    assert client.get("/v1/portfolio", headers={"Authorization": "Bearer "}).status_code == 401
    assert client.get("/v1/health").status_code == 200
