-- The Researcher's monthly rounds, and training as a background job. See docs/agents-design.md, sections 4 and 6.3.

CREATE TABLE research_rounds (
    id                 INTEGER PRIMARY KEY,
    name               TEXT NOT NULL UNIQUE,  -- The month, such as 2027-01. A practice round has its starting time.
    status             TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    report             TEXT,                  -- NULL: the Researcher did not write one.
    unfinished_because TEXT,                  -- NULL while it is open, and if the Researcher finished it.
    started_at         TEXT NOT NULL,
    ends_at            TEXT NOT NULL,
    closed_at          TEXT,
    CHECK ((status = 'closed') = (closed_at IS NOT NULL))
);
CREATE UNIQUE INDEX one_open_round ON research_rounds (status) WHERE status = 'open';

CREATE TABLE research_notes (
    id         INTEGER PRIMARY KEY,
    round_id   INTEGER NOT NULL REFERENCES research_rounds (id),
    version_id INTEGER REFERENCES strategy_versions (id),
    kind       TEXT NOT NULL CHECK (kind IN ('idea', 'lesson', 'factor_wish')),
    text       TEXT NOT NULL,
    sources    TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- SQLite cannot change a CHECK, so these two tables are copied into new ones.
CREATE TABLE new_jobs (
    id          INTEGER PRIMARY KEY,
    key         TEXT NOT NULL UNIQUE,
    kind        TEXT NOT NULL CHECK (kind IN ('daily', 'backup', 'weekly', 'train', 'final')),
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
INSERT INTO new_jobs (id, key, kind, payload, status, attempts, crashes, next_try_at, error, created_at, started_at, finished_at)
    SELECT id, key, kind, payload, status, attempts, crashes, next_try_at, error, created_at, started_at, finished_at FROM jobs;
DROP TABLE jobs;
ALTER TABLE new_jobs RENAME TO jobs;

CREATE TABLE new_strategy_status_history (
    id          INTEGER PRIMARY KEY,
    version_id  INTEGER NOT NULL REFERENCES strategy_versions (id),
    from_status TEXT,
    to_status   TEXT NOT NULL,
    reason      TEXT NOT NULL,
    changed_by  TEXT NOT NULL CHECK (changed_by IN ('checks', 'owner', 'researcher')),
    changed_at  TEXT NOT NULL
);
INSERT INTO new_strategy_status_history (id, version_id, from_status, to_status, reason, changed_by, changed_at)
    SELECT id, version_id, from_status, to_status, reason, changed_by, changed_at FROM strategy_status_history;
DROP TABLE strategy_status_history;
ALTER TABLE new_strategy_status_history RENAME TO strategy_status_history;

-- NULL: started from the command line.
ALTER TABLE experiments ADD COLUMN job_id INTEGER REFERENCES jobs (id);
