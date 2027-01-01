-- A closed round has either a report or the reason why there is none. Practice rounds and the runs of a round are marked
-- as such, so that no program has to read it out of a name. SQLite cannot add a CHECK, so the tables are copied.

CREATE TABLE new_research_rounds (
    id                 INTEGER PRIMARY KEY,
    name               TEXT NOT NULL UNIQUE,  -- The month, such as 2027-01. For a practice round, when it started.
    is_practice        INTEGER NOT NULL CHECK (is_practice IN (0, 1)),
    status             TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    report             TEXT,                  -- NULL: the Researcher did not write one.
    unfinished_because TEXT,                  -- NULL while it is open, and if the Researcher finished it.
    started_at         TEXT NOT NULL,
    ends_at            TEXT NOT NULL,
    closed_at          TEXT,
    CHECK ((status = 'closed') = (closed_at IS NOT NULL)),
    CHECK ((report IS NOT NULL) + (unfinished_because IS NOT NULL) = (status = 'closed'))
);
INSERT INTO new_research_rounds (id, name, is_practice, status, report, unfinished_because, started_at, ends_at, closed_at)
    SELECT id, replace(name, 'practice ', ''), name LIKE 'practice %', status, report, unfinished_because, started_at,
           ends_at, closed_at FROM research_rounds;

CREATE TABLE new_research_notes (
    id         INTEGER PRIMARY KEY,
    round_id   INTEGER NOT NULL REFERENCES new_research_rounds (id),
    version_id INTEGER REFERENCES strategy_versions (id),
    kind       TEXT NOT NULL CHECK (kind IN ('idea', 'lesson', 'factor_wish')),
    text       TEXT NOT NULL,
    sources    TEXT NOT NULL,
    created_at TEXT NOT NULL
);
INSERT INTO new_research_notes (id, round_id, version_id, kind, text, sources, created_at)
    SELECT id, round_id, version_id, kind, text, sources, created_at FROM research_notes;

DROP TABLE research_notes;
DROP TABLE research_rounds;
ALTER TABLE new_research_rounds RENAME TO research_rounds;
ALTER TABLE new_research_notes RENAME TO research_notes;
CREATE UNIQUE INDEX one_open_round ON research_rounds (status) WHERE status = 'open';

-- NULL: a run of the Trader.
ALTER TABLE agent_runs ADD COLUMN round_id INTEGER REFERENCES research_rounds (id);
UPDATE agent_runs SET round_id = CAST(substr(key, length('research:') + 1) AS INTEGER) WHERE agent = 'researcher';
