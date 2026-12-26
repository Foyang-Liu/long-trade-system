"""When a paper trial ends, and when a live version is retired."""
import json
from datetime import UTC, datetime

import pandas as pd
import pytest
from market import make_rule
from scanning import put_on

from quant_service.registry import store
from quant_service.registry.lifecycle import review

NOW = datetime(2024, 7, 2, tzinfo=UTC)
DAY = NOW.date()


def play(conn, version, months, rule_return, index_return=0.0, positions=10, peak=None):
    """A model account that grew evenly, with positions that were held for 4 months."""
    days = pd.bdate_range(end="2024-07-02", start=pd.Timestamp("2024-07-02") - pd.DateOffset(months=months))
    grown = [1 + rule_return * n / (len(days) - 1) for n in range(len(days))]
    if peak:
        grown[len(days) // 2] = peak
    conn.executemany("INSERT INTO model_values VALUES (?, ?, ?, 0, ?)",
                     [(version, day.date().isoformat(), 1000 * g, 1000 * (1 + index_return * n / (len(days) - 1)))
                      for n, (day, g) in enumerate(zip(days, grown, strict=True))])
    conn.execute("INSERT OR IGNORE INTO instruments VALUES (1, 'US', '1', 'AAA', 'Aaa', NULL, 'stock', 'USD', NULL, NULL, NULL)")
    conn.executemany("INSERT INTO model_positions (version_id, instrument_id, opened_on, open_price, shares, cost, closed_on, proceeds, close_reason) "
                     "VALUES (?, 1, '2024-01-10', 1, 1, 1, '2024-05-10', 1, 'rule')", [(version,)] * positions)
    conn.commit()


def status_after(conn, config, version):
    with conn:
        review(conn, config, DAY, NOW)
    return store.get_version(conn, version)["status"]


@pytest.mark.parametrize("months, positions, rule_return, expected", [
    (5, 10, 0.05, "paper"),     # Too short.
    (7, 9, 0.05, "paper"),      # Too few positions.
    (7, 10, 0.05, "live"),
    (7, 10, -0.02, "live"),     # Behind the index, but normal: up to 4.5% behind is, going by the backtest.
    (7, 10, -0.06, "retired")])
def test_the_end_of_a_trial(conn, config, months, positions, rule_return, expected):
    version = put_on(conn, make_rule())  # In the backtest the lead was +1% and -1% in turn.
    play(conn, version, months, rule_return, positions=positions)
    assert status_after(conn, config, version) == expected
    events = [json.loads(row[0])["to"] for row in conn.execute("SELECT payload FROM events")]
    assert events == ([] if expected == "paper" else [expected])


def test_an_open_data_problem_keeps_the_trial_going(conn, config):
    version = put_on(conn, make_rule())
    play(conn, version, 7, 0.05)
    conn.execute("INSERT INTO model_positions (version_id, instrument_id, opened_on, open_price, shares, cost) VALUES (?, 1, '2024-06-03', 1, 1, 1)", (version,))
    conn.execute("INSERT INTO data_runs (id, market, mode, date, status, started_at) VALUES (1, 'US', 'full', '2024-07-02', 'ok', 'x')")
    conn.execute("INSERT INTO data_issues (run_id, instrument_id, check_name, detail, date) VALUES (1, 1, 'missing_price', 'x', '2024-07-02')")
    assert status_after(conn, config, version) == "paper"
    conn.execute("UPDATE data_issues SET resolved_at = 'now'")
    assert status_after(conn, config, version) == "live"


def test_a_new_live_version_replaces_the_old_one(conn, config):
    old, new = put_on(conn, make_rule(), "live"), put_on(conn, make_rule(confirm_days=2))
    other = put_on(conn, make_rule(strategy="another", confirm_days=3), "live")
    play(conn, new, 7, 0.05)
    assert status_after(conn, config, new) == "live"
    assert store.get_version(conn, old)["status"] == "retired" and store.get_version(conn, other)["status"] == "live"


@pytest.mark.parametrize("months, rule_return, index_return, peak, expected", [
    (25, 0.10, 0.05, None, "live"),
    (25, 0.10, 0.15, None, "retired"),     # Behind the index fund for two years.
    (12, 0.10, 0.15, None, "live"),        # Not two years yet.
    (12, 0.00, 0.00, 1.40, "live"),        # 29% below its peak. The backtest's worst was 20%, so 30% is allowed.
    (12, 0.00, 0.00, 1.50, "retired")])    # 33% below.
def test_a_live_version_that_stops_working(conn, config, months, rule_return, index_return, peak, expected):
    version = put_on(conn, make_rule(), "live")
    play(conn, version, months, rule_return, index_return, peak=peak)
    assert status_after(conn, config, version) == expected
    saved = conn.execute("SELECT COUNT(*) FROM check_results WHERE stage = 'stay_live' AND passed = 0").fetchone()[0]
    assert saved == (expected == "retired")


def test_a_replaced_version_is_not_judged_again(conn, config):
    """The old version would also fail its own check on the day the new one goes live."""
    old, new = put_on(conn, make_rule(), "live"), put_on(conn, make_rule(confirm_days=2))
    play(conn, old, 12, 0.0, peak=1.5)
    play(conn, new, 7, 0.05)
    assert status_after(conn, config, new) == "live"
    assert [h["to_status"] for h in store.describe(conn, "test-rule")[1][1]["history"]].count("retired") == 1
    assert store.get_version(conn, old)["status"] == "retired"


@pytest.mark.parametrize("newer_status", ["paper", "live"])
def test_an_older_version_never_replaces_a_newer_one(conn, config, newer_status):
    old, new = put_on(conn, make_rule()), put_on(conn, make_rule(confirm_days=2), newer_status)
    for version in (old, new):
        play(conn, version, 7, 0.05)
    assert status_after(conn, config, new) == "live"
    assert store.get_version(conn, old)["status"] == "retired"
    assert "live" not in [json.loads(row[0])["to"] for row in conn.execute("SELECT payload FROM events") if json.loads(row[0])["version"] == 1]
