-- What the AI agents do and hand in. See docs/agents-design.md, section 6.3.

CREATE TABLE agent_runs (
    id             INTEGER PRIMARY KEY,
    key            TEXT NOT NULL,
    agent          TEXT NOT NULL CHECK (agent IN ('trader', 'researcher')),
    status         TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'done', 'failed', 'gave_up')),
    attempt        INTEGER NOT NULL,
    model          TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    input_tokens   INTEGER NOT NULL DEFAULT 0,
    cached_tokens  INTEGER NOT NULL DEFAULT 0,
    output_tokens  INTEGER NOT NULL DEFAULT 0,
    searches       INTEGER NOT NULL DEFAULT 0,
    cost_usd       REAL NOT NULL CHECK (cost_usd >= 0),  -- Until the run ends: the most it may cost.
    error          TEXT,
    started_at     TEXT NOT NULL,
    finished_at    TEXT,
    UNIQUE (key, attempt)
);
CREATE UNIQUE INDEX one_running_agent_run ON agent_runs (key) WHERE status = 'running';

CREATE TABLE trader_reviews (
    id                   INTEGER PRIMARY KEY,
    signal_id            INTEGER NOT NULL UNIQUE REFERENCES signals (id),
    run_id               INTEGER NOT NULL REFERENCES agent_runs (id),
    verdict              TEXT NOT NULL CHECK (verdict IN ('buy', 'skip', 'sell', 'hold')),
    skip_reason          TEXT CHECK (skip_reason IN ('being_acquired', 'accounting_or_fraud', 'survival_in_doubt',
                                                     'one_time_event', 'wrong_data', 'too_concentrated')),
    summary              TEXT NOT NULL,
    would_prove_it_wrong TEXT NOT NULL,
    reasons_for          TEXT NOT NULL,
    reasons_against      TEXT NOT NULL,
    created_at           TEXT NOT NULL,
    CHECK ((verdict IN ('skip', 'hold')) = (skip_reason IS NOT NULL))
);
