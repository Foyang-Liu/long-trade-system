from quant_service.db import MIGRATIONS, connect


def test_every_schema_change_runs_exactly_once(tmp_path):
    path = tmp_path / "new" / "quant.db"
    connect(path).close()
    conn = connect(path)  # Opening again must not run them a second time.
    assert conn.execute("PRAGMA user_version").fetchone()[0] == len(list(MIGRATIONS.glob("*.sql")))
