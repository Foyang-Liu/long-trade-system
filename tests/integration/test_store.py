from datetime import UTC, datetime
from itertools import product

import pytest
from market import make_rule

from quant_service.registry import store
from quant_service.registry.store import MOVES, NotAllowed

NOW = datetime(2024, 7, 2, tzinfo=UTC)


def test_the_same_rule_is_saved_once(conn):
    first = store.register(conn, make_rule(), NOW)
    assert first["version"] == 1 and first["status"] == "draft"
    assert store.register(conn, make_rule(idea="Another way to describe it"), NOW)["id"] == first["id"]
    assert store.register(conn, make_rule(confirm_days=2), NOW)["version"] == 2


def test_a_copy_under_another_name_is_refused(conn):
    store.register(conn, make_rule(), NOW)
    with pytest.raises(NotAllowed, match="same rule as test-rule version 1"):
        store.register(conn, make_rule(strategy="other-name"), NOW)


@pytest.mark.parametrize("before, after", product(MOVES, MOVES))
def test_only_the_moves_in_the_design_are_possible(conn, before, after):
    version = store.register(conn, make_rule(), NOW)["id"]
    conn.execute("UPDATE strategy_versions SET status = ?", (before,))
    allowed = {("draft", "testing"), ("testing", "paper"), ("testing", "failed"), ("paper", "live"),
               ("paper", "retired"), ("live", "retired")}
    if (before, after) in allowed:
        store.change_status(conn, version, after, "Because", "checks", NOW)
        assert store.get_version(conn, version)["status"] == after
    else:
        with pytest.raises(NotAllowed):
            store.change_status(conn, version, after, "Because", "checks", NOW)


def test_retiring_keeps_the_reason(conn):
    version = store.register(conn, make_rule(), NOW)["id"]
    conn.execute("UPDATE strategy_versions SET status = 'live'")
    assert store.retire(conn, "test-rule", "I no longer trust it", NOW)["status"] == "retired"
    _, (described,) = store.describe(conn, "test-rule")
    assert described["id"] == version and described["history"][-1]["reason"] == "I no longer trust it"


def test_unknown_strategy(conn):
    with pytest.raises(NotAllowed, match="No strategy x with version 3"):
        store.find_version(conn, "x", 3)
