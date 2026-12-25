-- Market data tables. See docs/quant-service-design.md, section 4.1.

CREATE TABLE instruments (
    id            INTEGER PRIMARY KEY,
    market        TEXT NOT NULL,
    provider_code TEXT NOT NULL,
    symbol        TEXT NOT NULL,
    name          TEXT NOT NULL,
    sector        TEXT,
    kind          TEXT NOT NULL CHECK (kind IN ('stock', 'index_fund')),
    currency      TEXT NOT NULL,
    listed_on     TEXT,
    delisted_on   TEXT,
    delist_reason TEXT CHECK (delist_reason IN ('failed', 'acquired', 'other')),
    UNIQUE (market, provider_code)
);
CREATE INDEX instruments_symbol ON instruments (symbol);

CREATE TABLE trading_days (
    market    TEXT NOT NULL,
    date      TEXT NOT NULL,
    closes_at TEXT NOT NULL,
    PRIMARY KEY (market, date)
) WITHOUT ROWID;

CREATE TABLE daily_prices (
    instrument_id        INTEGER NOT NULL REFERENCES instruments (id),
    date                 TEXT NOT NULL,
    open                 REAL,
    high                 REAL,
    low                  REAL,
    close                REAL NOT NULL,
    volume               REAL,
    close_with_dividends REAL NOT NULL,
    close_as_traded      REAL NOT NULL,
    updated_on           TEXT NOT NULL,
    PRIMARY KEY (instrument_id, date)
) WITHOUT ROWID;
CREATE INDEX daily_prices_date ON daily_prices (date);

CREATE TABLE corporate_actions (
    instrument_id INTEGER NOT NULL REFERENCES instruments (id),
    ex_date       TEXT NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('split', 'dividend', 'spinoff', 'delisting')),
    value         REAL,
    PRIMARY KEY (instrument_id, ex_date, kind)
) WITHOUT ROWID;

CREATE TABLE fundamentals (
    instrument_id       INTEGER NOT NULL REFERENCES instruments (id),
    period_end          TEXT NOT NULL,
    period_type         TEXT NOT NULL CHECK (period_type IN ('quarter', 'last_12m')),
    known_at            TEXT NOT NULL,
    revenue             REAL,
    gross_profit        REAL,
    net_income          REAL,
    eps                 REAL,
    operating_cash_flow REAL,
    capital_spending    REAL,
    total_assets        REAL,
    total_equity        REAL,
    total_debt          REAL,
    shares_outstanding  REAL,
    PRIMARY KEY (instrument_id, period_end, period_type, known_at)
) WITHOUT ROWID;

CREATE TABLE universe_members (
    market        TEXT NOT NULL,
    month         TEXT NOT NULL,
    instrument_id INTEGER NOT NULL REFERENCES instruments (id),
    PRIMARY KEY (market, month, instrument_id)
) WITHOUT ROWID;

CREATE TABLE data_runs (
    id          INTEGER PRIMARY KEY,
    market      TEXT NOT NULL,
    mode        TEXT NOT NULL,
    date        TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('running', 'ok', 'failed')),
    rows_saved  INTEGER NOT NULL DEFAULT 0,
    coverage    REAL,
    error       TEXT,
    started_at  TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE data_issues (
    id            INTEGER PRIMARY KEY,
    run_id        INTEGER NOT NULL REFERENCES data_runs (id),
    instrument_id INTEGER REFERENCES instruments (id),
    check_name    TEXT NOT NULL,
    detail        TEXT NOT NULL,
    resolved_at   TEXT
);
