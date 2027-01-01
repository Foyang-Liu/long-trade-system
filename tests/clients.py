"""Callers of the API and the web pages."""
from fastapi.testclient import TestClient

from quant_service.api.app import create_app
from quant_service.config import Config

ADDRESS = "http://localhost"


def nobody(config: Config) -> TestClient:
    return TestClient(create_app(config), base_url=ADDRESS, follow_redirects=False)


def owner(config: Config) -> TestClient:
    return _with_key(config, config.keys.owner)


def trader(config: Config) -> TestClient:
    return _with_key(config, config.keys.trader)


def researcher(config: Config) -> TestClient:
    return _with_key(config, config.keys.researcher)


def browser(config: Config) -> TestClient:
    """Logged in on the web pages, and sends forms the way a browser does."""
    client = nobody(config)
    client.headers["Origin"] = ADDRESS
    assert client.post("/login", data={"key": config.keys.owner}).status_code == 303
    return client


def _with_key(config: Config, key: str) -> TestClient:
    return TestClient(create_app(config), base_url=ADDRESS, headers={"Authorization": f"Bearer {key}"})
