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
    assert tuple(conn.execute("SELECT * FROM model_positions").fetchone()) == (4, 1, 1, "2024-01-02", 10, 5, 51, "rule",
                                                                               None, None, None)
    assert tuple(conn.execute("SELECT * FROM jobs").fetchone()) == (
        7, "daily:US:2024-01-02", "daily", "{}", "done", 2, 0, "a", None, "b", "c", "d")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE model_positions SET sell_reason = 'a mood'")


def test_jobs_and_history_are_kept_when_research_is_added(tmp_path):
    """Version 9 has already run on a real database."""
    path = tmp_path / "quant.db"
    old = sqlite3.connect(path)
    for file in sorted(MIGRATIONS.glob("00[1-9]_*.sql")):
        old.executescript(file.read_text())
    old.executescript("""
        INSERT INTO strategies VALUES ('s', 'US', 'x', 'x');
        INSERT INTO strategy_versions (id, strategy_id, version, rule, rule_hash, created_at) VALUES (1, 's', 1, '{}', 'x', 'x');
        INSERT INTO strategy_status_history VALUES (3, 1, NULL, 'draft', 'Created', 'owner', 'a');
        INSERT INTO experiments (id, version_id, kind, is_practice, status, code_version, config, started_at)
            VALUES (5, 1, 'train', 1, 'done', 'x', '{}', 'x');
        INSERT INTO jobs VALUES (7, 'weekly:2026-12-27', 'weekly', '{}', 'done', 2, 1, 'a', NULL, 'b', 'c', 'd');
        PRAGMA user_version = 9;""")
    old.close()
    conn = connect(path)
    assert tuple(conn.execute("SELECT * FROM strategy_status_history").fetchone()) == (3, 1, None, "draft", "Created",
                                                                                       "owner", "a")
    assert tuple(conn.execute("SELECT * FROM jobs").fetchone()) == (
        7, "weekly:2026-12-27", "weekly", "{}", "done", 2, 1, "a", None, "b", "c", "d")
    assert conn.execute("SELECT job_id FROM experiments").fetchone()[0] is None
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE strategy_status_history SET changed_by = 'trader'")


def test_earlier_research_rounds_are_kept(tmp_path):
    """Version 10 has already run on a real database, and practice copies hold rounds."""
    path = tmp_path / "quant.db"
    old = sqlite3.connect(path)
    for file in sorted([*MIGRATIONS.glob("00[1-9]_*.sql"), *MIGRATIONS.glob("010_*.sql")]):
        old.executescript(file.read_text())
    old.executescript("""
        INSERT INTO research_rounds VALUES (1, 'practice 2026-12-30 21:43:27', 'closed', 'Done', NULL, 'a', 'b', 'c');
        INSERT INTO research_rounds VALUES (12, '2027-01', 'open', NULL, NULL, 'a', 'b', NULL);
        INSERT INTO research_notes VALUES (3, 12, NULL, 'idea', 'An idea', '[]', 'x');
        INSERT INTO agent_runs (key, agent, attempt, model, prompt_version, cost_usd, started_at) VALUES
            ('research:12-15', 'researcher', 1, 'x', 'x', 0.1, 'x'), ('review:8', 'trader', 1, 'x', 'x', 0.1, 'x');
        PRAGMA user_version = 10;""")
    old.close()
    conn = connect(path)
    assert [tuple(row) for row in conn.execute("SELECT id, name, is_practice, status FROM research_rounds")] == [
        (1, "2026-12-30 21:43:27", 1, "closed"), (12, "2027-01", 0, "open")]
    assert [tuple(row) for row in conn.execute("SELECT id, round_id, text FROM research_notes")] == [(3, 12, "An idea")]
    assert [row[0] for row in conn.execute("SELECT round_id FROM agent_runs ORDER BY id")] == [12, None]
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    with pytest.raises(sqlite3.IntegrityError):  # Closed, but without a report or a reason.
        conn.execute("UPDATE research_rounds SET status = 'closed', closed_at = 'x' WHERE id = 12")


def test_counts_that_were_never_known_are_no_longer_zero(tmp_path):
    """Version 8 may have run on a real database."""
    path = tmp_path / "quant.db"
    old = sqlite3.connect(path)
    for file in sorted(MIGRATIONS.glob("00[1-8]_*.sql")):
        old.executescript(file.read_text())
    old.executescript("""
        INSERT INTO agent_runs (key, agent, status, attempt, model, prompt_version, input_tokens, searches, cost_usd, error, started_at)
        VALUES ('review:1', 'trader', 'done', 1, 'x', 'x', 70, 0, 0.1, NULL, 'x'),
               ('review:2', 'trader', 'failed', 1, 'x', 'x', 0, 0, 0.0, 'The connection to Claude failed', 'x'),
               ('review:3', 'trader', 'failed', 1, 'x', 'x', 0, 0, 0.5, 'It ended without a result', 'x'),
               ('review:4', 'trader', 'running', 1, 'x', 'x', 0, 0, 0.5, NULL, 'x');
        PRAGMA user_version = 8;""")
    old.close()
    conn = connect(path)
    assert [tuple(row)
            for row in conn.execute("SELECT input_tokens, searches, cost_usd FROM agent_runs ORDER BY id")] == [
        (70, 0, 0.1), (0, 0, 0.0), (None, None, 0.5), (None, None, 0.5)]
    with pytest.raises(sqlite3.IntegrityError):  # The other rules of the table are still there.
        conn.execute("INSERT INTO agent_runs (key, agent, attempt, model, prompt_version, cost_usd, started_at) "
                     "VALUES ('review:4', 'trader', 2, 'x', 'x', 0, 'x')")
