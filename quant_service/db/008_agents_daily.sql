-- The Trader in the daily run. See docs/agents-design.md, sections 3.6 and 10.

-- One row per agent: the newest sign of life of its program.
CREATE TABLE agent_programs (
    agent      TEXT PRIMARY KEY CHECK (agent IN ('trader', 'researcher')),
    started_at TEXT NOT NULL,
    seen_at    TEXT NOT NULL,
    stopped_at TEXT,
    problem    TEXT,           -- Why it cannot work at the moment, such as a refused key.
    spent_usd  REAL NOT NULL   -- In the month of seen_at, by its own count. That includes practice.
) WITHOUT ROWID;

-- 1: this signal was emailed to you without the review that it should have had.
ALTER TABLE events ADD COLUMN without_review INTEGER NOT NULL DEFAULT 0 CHECK (without_review IN (0, 1));

-- The newest moment when the agent's program said that it is still working on this run. NULL: it was started by hand.
ALTER TABLE agent_runs ADD COLUMN seen_at TEXT;
