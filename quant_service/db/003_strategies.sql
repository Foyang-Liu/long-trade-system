-- Strategies and research. See docs/quant-service-design.md, section 4.2.

CREATE TABLE strategies (
    id         TEXT PRIMARY KEY,
    market     TEXT NOT NULL,
    idea       TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE strategy_versions (
    id            INTEGER PRIMARY KEY,
    strategy_id   TEXT NOT NULL REFERENCES strategies (id),
    version       INTEGER NOT NULL,
    rule          TEXT NOT NULL,
    rule_hash     TEXT NOT NULL UNIQUE,
    chosen_params TEXT,
    status        TEXT NOT NULL DEFAULT 'draft'
                  CHECK (status IN ('draft', 'testing', 'failed', 'paper', 'live', 'retired')),
    created_at    TEXT NOT NULL,
    UNIQUE (strategy_id, version)
);

CREATE TABLE strategy_status_history (
    id          INTEGER PRIMARY KEY,
    version_id  INTEGER NOT NULL REFERENCES strategy_versions (id),
    from_status TEXT,
    to_status   TEXT NOT NULL,
    reason      TEXT NOT NULL,
    changed_by  TEXT NOT NULL CHECK (changed_by IN ('checks', 'owner')),
    changed_at  TEXT NOT NULL
);

-- is_practice = 1 for runs on the free sample. They never count and never change a status.
CREATE TABLE experiments (
    id           INTEGER PRIMARY KEY,
    version_id   INTEGER NOT NULL REFERENCES strategy_versions (id),
    kind         TEXT NOT NULL CHECK (kind IN ('train', 'final')),
    is_practice  INTEGER NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('running', 'done', 'failed')),
    code_version TEXT NOT NULL,
    config       TEXT NOT NULL,
    data_cutoff  TEXT,
    summary      TEXT,
    report_path  TEXT,
    error        TEXT,
    started_at   TEXT NOT NULL,
    finished_at  TEXT
);
CREATE UNIQUE INDEX one_final_per_version ON experiments (version_id)
    WHERE kind = 'final' AND status = 'done' AND is_practice = 0;

-- Rounds 1, 2, 3 and so on are the training rounds. Round 0 holds each variation's result over all unseen years.
CREATE TABLE experiment_trials (
    experiment_id INTEGER NOT NULL REFERENCES experiments (id),
    round         INTEGER NOT NULL,
    trial_no      INTEGER NOT NULL,
    params        TEXT NOT NULL,
    train_result  TEXT,
    test_result   TEXT,
    PRIMARY KEY (experiment_id, round, trial_no)
) WITHOUT ROWID;

CREATE TABLE check_results (
    id            INTEGER PRIMARY KEY,
    version_id    INTEGER NOT NULL REFERENCES strategy_versions (id),
    experiment_id INTEGER REFERENCES experiments (id),
    stage         TEXT NOT NULL CHECK (stage IN ('enter_paper', 'go_live', 'stay_live')),
    check_name    TEXT NOT NULL,
    value         REAL,
    pass_mark     REAL NOT NULL,
    passed        INTEGER NOT NULL CHECK (passed IN (0, 1)),
    checked_at    TEXT NOT NULL
);
