import sqlite3

import pytest

from quant_service.db import MIGRATIONS, connect


def test_every_schema_change_runs_exactly_once(tmp_path):
    path = tmp_path / "new" / "quant.db"
    connect(path).close()
    conn = connect(path)  # Opening again must not run them a second time.
    assert conn.execute("PRAGMA user_version").fetchone()[0] == len(list(MIGRATIONS.glob("*.sql")))


def test_the_stricter_tables_keep_what_was_saved(tmp_path):
    """Version 5 has already run on a real database."""
    path = tmp_path / "quant.db"
    old = sqlite3.connect(path)
    for file in sorted(MIGRATIONS.glob("00[1-5]_*.sql")):
        old.executescript(file.read_text())
    old.executescript("""
        INSERT INTO strategies VALUES ('s', 'US', 'x', 'x');
        INSERT INTO strategy_versions (id, strategy_id, version, rule, rule_hash, created_at) VALUES (1, 's', 1, '{}', 'x', 'x');
        INSERT INTO instruments (id, market, provider_code, symbol, name, kind, currency) VALUES (1, 'US', '1', 'AAA', 'A', 'stock', 'USD');
        INSERT INTO model_positions VALUES (4, 1, 1, '2024-01-02', 10, 5, 51, 'rule', NULL, NULL, NULL);
        INSERT INTO jobs VALUES (7, 'daily:US:2024-01-02', 'daily', '{}', 'done', 2, 'a', NULL, 'b', 'c', 'd');
        PRAGMA user_version = 5;""")
    old.close()
    conn = connect(path)
    assert tuple(conn.execute("SELECT * FROM model_positions").fetchone()) == (4, 1, 1, "2024-01-02", 10, 5, 51, "rule", None, None, None)
    assert tuple(conn.execute("SELECT * FROM jobs").fetchone()) == (
        7, "daily:US:2024-01-02", "daily", "{}", "done", 2, 0, "a", None, "b", "c", "d")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE model_positions SET sell_reason = 'a mood'")
