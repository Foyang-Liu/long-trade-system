-- SQLite cannot add a CHECK to an existing table, so both tables are copied into a new one.

CREATE TABLE new_model_positions (
    id            INTEGER PRIMARY KEY,
    version_id    INTEGER NOT NULL REFERENCES strategy_versions (id),
    instrument_id INTEGER NOT NULL REFERENCES instruments (id),
    opened_on     TEXT NOT NULL,
    open_price    REAL NOT NULL,
    shares        REAL NOT NULL,
    cost          REAL NOT NULL,
    sell_reason   TEXT CHECK (sell_reason IN ('rule', 'loss_limit', 'financial_collapse')),  -- Decided, waiting for the next open.
    closed_on     TEXT,
    proceeds      REAL,
    close_reason  TEXT CHECK (close_reason IN ('rule', 'loss_limit', 'financial_collapse', 'delisted'))
);
INSERT INTO new_model_positions SELECT id, version_id, instrument_id, opened_on, open_price, shares, cost, sell_reason, closed_on,
    proceeds, close_reason FROM model_positions;
DROP TABLE model_positions;
ALTER TABLE new_model_positions RENAME TO model_positions;
CREATE UNIQUE INDEX one_open_model_position ON model_positions (version_id, instrument_id) WHERE closed_on IS NULL;

-- crashes counts the tries that ended in an unexpected error. attempts counts all of them, also those with late data.
CREATE TABLE new_jobs (
    id          INTEGER PRIMARY KEY,
    key         TEXT NOT NULL UNIQUE,
    kind        TEXT NOT NULL CHECK (kind IN ('daily', 'backup', 'weekly')),
    payload     TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('queued', 'running', 'done', 'failed')),
    attempts    INTEGER NOT NULL DEFAULT 0,
    crashes     INTEGER NOT NULL DEFAULT 0,
    next_try_at TEXT NOT NULL,
    error       TEXT,
    created_at  TEXT NOT NULL,
    started_at  TEXT,
    finished_at TEXT
);
INSERT INTO new_jobs (id, key, kind, payload, status, attempts, next_try_at, error, created_at, started_at, finished_at)
    SELECT id, key, kind, payload, status, attempts, next_try_at, error, created_at, started_at, finished_at FROM jobs;
DROP TABLE jobs;
ALTER TABLE new_jobs RENAME TO jobs;
