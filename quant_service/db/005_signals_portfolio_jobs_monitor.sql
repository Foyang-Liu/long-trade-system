-- Signals, portfolio, jobs, events and monitoring. See docs/quant-service-design.md, sections 4.3 and 4.4.

CREATE TABLE signals (
    id            INTEGER PRIMARY KEY,
    version_id    INTEGER REFERENCES strategy_versions (id),
    instrument_id INTEGER NOT NULL REFERENCES instruments (id),
    date          TEXT NOT NULL,
    action        TEXT NOT NULL CHECK (action IN ('buy', 'sell')),
    reason        TEXT NOT NULL CHECK (reason IN ('rule', 'loss_limit', 'financial_collapse')),
    is_trial      INTEGER NOT NULL CHECK (is_trial IN (0, 1)),
    facts         TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'decided', 'expired')),
    expires_on    TEXT NOT NULL,
    created_at    TEXT NOT NULL
);
-- An empty version counts as a value here. SQLite would otherwise allow the same early warning twice.
CREATE UNIQUE INDEX one_signal ON signals (COALESCE(version_id, 0), instrument_id, date, action, reason);

CREATE TABLE decisions (
    id              INTEGER PRIMARY KEY,
    signal_id       INTEGER NOT NULL UNIQUE REFERENCES signals (id),
    decision        TEXT NOT NULL CHECK (decision IN ('buy', 'sell', 'skip')),
    reasons         TEXT NOT NULL,
    sources         TEXT NOT NULL DEFAULT '[]',
    message_sent_at TEXT,
    created_at      TEXT NOT NULL
);

CREATE TABLE trades (
    id            INTEGER PRIMARY KEY,
    instrument_id INTEGER NOT NULL REFERENCES instruments (id),
    signal_id     INTEGER REFERENCES signals (id),
    side          TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    traded_on     TEXT NOT NULL,
    shares        REAL NOT NULL CHECK (shares > 0),
    price         REAL NOT NULL CHECK (price > 0),
    fees          REAL NOT NULL CHECK (fees >= 0),
    created_at    TEXT NOT NULL,
    voided_at     TEXT
);

CREATE TABLE instrument_preferences (
    instrument_id INTEGER PRIMARY KEY REFERENCES instruments (id),
    mode          TEXT NOT NULL CHECK (mode IN ('watch', 'block')),
    note          TEXT
);

-- One row per finished daily scan. sent = 0 for a missed day that was caught up without signals.
CREATE TABLE scans (
    market      TEXT NOT NULL,
    date        TEXT NOT NULL,
    sent        INTEGER NOT NULL CHECK (sent IN (0, 1)),
    signals     INTEGER NOT NULL,
    finished_at TEXT NOT NULL,
    PRIMARY KEY (market, date)
) WITHOUT ROWID;

-- The simulated account of each paper and live version. Prices and shares are as they were on the day of purchase.
CREATE TABLE model_positions (
    id            INTEGER PRIMARY KEY,
    version_id    INTEGER NOT NULL REFERENCES strategy_versions (id),
    instrument_id INTEGER NOT NULL REFERENCES instruments (id),
    opened_on     TEXT NOT NULL,
    open_price    REAL NOT NULL,
    shares        REAL NOT NULL,
    cost          REAL NOT NULL,
    sell_reason   TEXT,  -- Decided, and waiting for the next opening price.
    closed_on     TEXT,
    proceeds      REAL,
    close_reason  TEXT
);
CREATE UNIQUE INDEX one_open_model_position ON model_positions (version_id, instrument_id) WHERE closed_on IS NULL;

-- What each simulated account buys at the next opening price, best first.
CREATE TABLE model_buys (
    version_id    INTEGER NOT NULL REFERENCES strategy_versions (id),
    place         INTEGER NOT NULL,
    instrument_id INTEGER NOT NULL REFERENCES instruments (id),
    PRIMARY KEY (version_id, place)
) WITHOUT ROWID;

CREATE TABLE model_values (
    version_id  INTEGER NOT NULL REFERENCES strategy_versions (id),
    date        TEXT NOT NULL,
    value       REAL NOT NULL,
    cash        REAL NOT NULL,
    index_value REAL NOT NULL,
    PRIMARY KEY (version_id, date)
) WITHOUT ROWID;

CREATE TABLE jobs (
    id          INTEGER PRIMARY KEY,
    key         TEXT NOT NULL UNIQUE,
    kind        TEXT NOT NULL,
    payload     TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('queued', 'running', 'done', 'failed')),
    attempts    INTEGER NOT NULL DEFAULT 0,
    next_try_at TEXT NOT NULL,
    error       TEXT,
    created_at  TEXT NOT NULL,
    started_at  TEXT,
    finished_at TEXT
);

CREATE TABLE events (
    id          INTEGER PRIMARY KEY,
    type        TEXT NOT NULL,
    recipient   TEXT NOT NULL,
    payload     TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'confirmed', 'expired')),
    attempts    INTEGER NOT NULL DEFAULT 0,
    next_try_at TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

-- Every email that was tried. The text is not kept. error is empty when it was sent.
CREATE TABLE emails (
    id       INTEGER PRIMARY KEY,
    subject  TEXT NOT NULL,
    tried_at TEXT NOT NULL,
    error    TEXT
);

CREATE TABLE service_runs (
    id           INTEGER PRIMARY KEY,
    started_at   TEXT NOT NULL,
    heartbeat_at TEXT NOT NULL,
    stopped_at   TEXT,
    after_crash  INTEGER NOT NULL CHECK (after_crash IN (0, 1))
);

CREATE TABLE check_status (
    check_name TEXT PRIMARY KEY,
    status     TEXT NOT NULL CHECK (status IN ('ok', 'warning', 'problem')),
    detail     TEXT NOT NULL,
    since      TEXT NOT NULL,
    checked_at TEXT NOT NULL
);

CREATE TABLE check_history (
    id         INTEGER PRIMARY KEY,
    check_name TEXT NOT NULL,
    status     TEXT NOT NULL CHECK (status IN ('ok', 'warning', 'problem')),
    detail     TEXT NOT NULL,
    changed_at TEXT NOT NULL
);

CREATE TABLE alerts (
    id               INTEGER PRIMARY KEY,
    check_name       TEXT NOT NULL,
    level            TEXT NOT NULL CHECK (level IN ('warning', 'problem')),
    message          TEXT NOT NULL,
    opened_at        TEXT NOT NULL,
    seen_at          TEXT,
    fixed_at         TEXT,
    last_emailed_at  TEXT,
    fixed_emailed_at TEXT
);
CREATE UNIQUE INDEX one_open_alert ON alerts (check_name) WHERE fixed_at IS NULL;
