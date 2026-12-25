from dataclasses import replace
from datetime import timedelta

import httpx
import pytest
from fake_sharadar import NOW, price

from quant_service.db import connect
from quant_service.ingestion.load import update
from quant_service.ingestion.quality import LowCoverage
from quant_service.ingestion.sharadar import AccessDenied, Sharadar


def one(conn, sql, *params):
    return conn.execute(sql, params).fetchone()


def test_first_load_saves_everything(conn, config, provider):
    update(conn, config, provider, NOW)
    assert one(conn, "SELECT status, coverage FROM data_runs")[:] == ("ok", 1.0)
    symbols = {row[0] for row in conn.execute("SELECT symbol FROM instruments")}
    assert symbols == {"AAA", "BBB", "OLD", "SPY"}  # Foreign companies are left out.
    assert one(conn, "SELECT MIN(date) FROM daily_prices")[0] == "2023-01-03"  # Not just the last year.
    assert one(conn, "SELECT delisted_on, delist_reason FROM instruments WHERE symbol = 'OLD'")[:] == ("2024-03-28", "failed")


def test_dividends_on_the_same_day_are_added(conn, config, provider):
    update(conn, config, provider, NOW)
    assert one(conn, "SELECT value FROM corporate_actions WHERE kind = 'dividend'")[0] == pytest.approx(0.06)


def test_reports_are_as_first_reported(conn, config, provider):
    update(conn, config, provider, NOW)
    assert one(conn, "SELECT MAX(revenue), COUNT(*) FROM fundamentals")[:] == (4000, 3)
    assert one(conn, "SELECT capital_spending FROM fundamentals")[0] == 40


def test_full_mode_gives_the_same_data_as_sample_mode(tmp_path, conn, config, full_config, provider):
    update(conn, config, provider, NOW)
    other = connect(tmp_path / "full.db")
    update(other, replace(full_config, database=tmp_path / "full.db"), provider, NOW)
    for table in ("daily_prices", "fundamentals", "corporate_actions", "universe_members"):
        sql = f"SELECT i.symbol, t.* FROM {table} t JOIN instruments i ON i.id = t.instrument_id"
        def rows(c, sql=sql):
            return sorted(tuple(v for k, v in dict(r).items() if k != "instrument_id") for r in c.execute(sql))
        assert rows(conn) == rows(other), table


@pytest.mark.parametrize("mode", ["sample", "full"])
def test_second_run_asks_only_for_changes_and_applies_them(conn, config, full_config, provider, fake, mode):
    config = config if mode == "sample" else full_config
    update(conn, config, provider, NOW)
    fake.requests.clear()
    fake.tables["stocks"].append(price("AAA", "2024-07-02", 130, lastupdated="2024-07-02"))
    fake.tables["stocks"].append(price("BBB", "2024-07-02", 3, lastupdated="2024-07-02"))
    fake.tables["stocks"][0].update(close=60, lastupdated="2024-07-02")  # The provider corrects an old price.
    update(conn, config, provider, NOW + timedelta(days=1))
    assert all(r["lastupdated.gte"] == "2024-06-30" for r in fake.requests if r["endpoint"] in ("stocks", "fundamentals"))
    prices = dict(conn.execute("SELECT date, close FROM daily_prices p JOIN instruments i ON i.id = p.instrument_id "
                               "WHERE symbol = 'AAA' AND date IN ('2023-01-03', '2024-07-02')").fetchall())
    assert prices == {"2023-01-03": 60, "2024-07-02": 130}


@pytest.mark.parametrize("mode", ["sample", "full"])
def test_a_stock_added_later_gets_its_whole_history(conn, config, full_config, provider, fake, mode):
    config = config if mode == "sample" else full_config
    extra = fake.tables["tickers"].pop(0)
    update(conn, config, provider, NOW)
    fake.tables["tickers"].append(extra)
    update(conn, config, provider, NOW + timedelta(hours=1))
    sql = "SELECT MIN({}) FROM {} JOIN instruments ON id = instrument_id WHERE symbol = 'AAA'"
    assert one(conn, sql.format("date", "daily_prices"))[0] == "2023-01-03"
    assert one(conn, sql.format("known_at", "fundamentals"))[0] == "2024-02-21"


def test_running_twice_changes_nothing(conn, config, provider):
    update(conn, config, provider, NOW)
    before = one(conn, "SELECT COUNT(*), SUM(close) FROM daily_prices")[:]
    update(conn, config, provider, NOW)
    assert one(conn, "SELECT COUNT(*), SUM(close) FROM daily_prices")[:] == before


def test_missing_prices_fail_the_run_but_keep_the_download(conn, config, provider, fake):
    fake.tables["stocks"] = [r for r in fake.tables["stocks"] if not (r["ticker"] == "BBB" and r["date"] == "2024-07-01")]
    with pytest.raises(LowCoverage, match="1 of 2"):
        update(conn, config, provider, NOW)
    assert one(conn, "SELECT status FROM data_runs")[0] == "failed"
    assert one(conn, "SELECT COUNT(*) FROM daily_prices")[0] > 0


def test_failed_download_saves_nothing(conn, config, provider, fake):
    for row in fake.tables["fundamentals"]:
        del row["eps"]  # The provider changes its format.
    with pytest.raises(KeyError):
        update(conn, config, provider, NOW)
    assert one(conn, "SELECT COUNT(*) FROM daily_prices")[0] == 0
    assert "KeyError" in one(conn, "SELECT error FROM data_runs")[0]


def test_suspicious_prices_are_reported_and_later_resolved(conn, config, provider, fake):
    last = [r for r in fake.tables["stocks"] if r["ticker"] == "BBB"][-1]
    last.update(close=9, high=9, open=9, low=9)
    update(conn, config, provider, NOW)
    assert "+200%" in one(conn, "SELECT detail FROM data_issues WHERE check_name = 'big_move'")[0]
    last.update(close=3, open=0)
    update(conn, config, provider, NOW)
    open_issues = conn.execute("SELECT check_name FROM data_issues WHERE resolved_at IS NULL").fetchall()
    assert [row[0] for row in open_issues] == ["bad_price"]


def test_old_wrong_prices_are_found_once_and_closed_when_corrected(conn, config, provider, fake):
    wrong = [r for r in fake.tables["stocks"] if r["ticker"] == "AAA" and r["date"] in ("2023-05-02", "2023-09-01")]
    wrong[0].update(close=0)
    wrong[1].update(close=1200)  # Ten times too high for one day, so it moves twice.
    for _ in range(2):  # The second run must not add the same issues again.
        update(conn, config, provider, NOW)
        issues = conn.execute("SELECT date, check_name FROM data_issues WHERE resolved_at IS NULL ORDER BY date").fetchall()
        assert [tuple(i) for i in issues] == [("2023-05-02", "bad_price"), ("2023-09-01", "big_move"), ("2023-09-05", "big_move")]
    wrong[0].update(close=120)
    wrong[1].update(close=120)
    update(conn, config, provider, NOW)
    assert one(conn, "SELECT COUNT(*) FROM data_issues WHERE resolved_at IS NULL")[0] == 0
    assert one(conn, "SELECT COUNT(*) FROM data_issues")[0] == 3


def test_refused_key_is_reported_without_leaking_it(conn, config, fake):
    client = httpx.Client(transport=httpx.MockTransport(fake))
    with pytest.raises(AccessDenied) as caught:
        update(conn, config, Sharadar("secret-key", client, retry_wait=0), NOW)
    assert "secret-key" not in str(caught.value) + one(conn, "SELECT error FROM data_runs")[0]


def test_universe_uses_only_past_data(conn, config, provider):
    update(conn, config, provider, NOW)
    members = {}
    for month, symbol in conn.execute("SELECT month, symbol FROM universe_members JOIN instruments ON id = instrument_id"):
        members.setdefault(symbol, []).append(month)
    assert "2024-03" in members["OLD"] and "2024-04" in members["OLD"] and "2024-05" not in members["OLD"]
    assert "BBB" not in members  # Price of 3 dollars is too low.
    assert members["AAA"][-1] == "2024-07"
