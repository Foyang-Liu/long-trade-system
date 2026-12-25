"""Checks Sharadar's real answers. Runs only with: uv run pytest -m live"""
import pytest

from quant_service.ingestion.sharadar import Sharadar

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def sharadar() -> Sharadar:
    return Sharadar("test-api-key")


def test_the_format_has_not_changed(sharadar):
    price = next(sharadar.rows("stocks", ticker="NVDA", **{"from": "2024-06-07", "to": "2024-06-07"}))
    assert price["date"] == "2024-06-07" and float(price["closeunadj"]) == 1208.88
    assert {"open", "high", "low", "close", "volume", "closeadj", "lastupdated"} <= set(price)


def test_a_known_report(sharadar):
    """From Nvidia's own results for the quarter that ended on 28 April 2024."""
    row, = sharadar.rows("fundamentals", ticker="NVDA", dimension="ARQ", **{"from": "2024-05-29", "to": "2024-05-29"})
    numbers = {name: float(row[name]) / 1e6 for name in ("revenue", "gp", "netinc", "ncfo", "assets", "equity")}
    assert numbers == {"revenue": 26044, "gp": 20406, "netinc": 14881, "ncfo": 15345, "assets": 77072, "equity": 49142}


def test_a_known_split(sharadar):
    row, = sharadar.rows("actions", ticker="NVDA", action="split", **{"from": "2024-01-01", "to": "2024-12-31"})
    assert (row["date"], float(row["value"])) == ("2024-06-10", 10)
