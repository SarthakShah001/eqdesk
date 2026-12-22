-- Market outlook: global daily series, FPI flows, world calendar, research results, logged calls.
CREATE TABLE macro_series (
    series      TEXT NOT NULL,      -- 'CBOE:SPX', 'UST:10Y', 'FRED:DTWEXBGS'
    date        TEXT NOT NULL,
    value       REAL NOT NULL,
    source      TEXT NOT NULL,
    fetched_at  TEXT NOT NULL,
    PRIMARY KEY (series, date)
);

CREATE TABLE fpi_daily (            -- NSDL daily trends in FPI investments, Rs crore
    date        TEXT NOT NULL,
    segment     TEXT NOT NULL,      -- Equity, Debt-General Limit, Debt-VRR, Debt-FAR, Hybrid, Mutual Funds, AIFs, Total
    route       TEXT NOT NULL,      -- Stock Exchange, Primary market & others, Sub-total, Equity schemes, ...
    gross_buy   REAL,
    gross_sell  REAL,
    net_inr     REAL,
    net_usd     REAL,               -- US$ million
    fetched_at  TEXT NOT NULL,
    PRIMARY KEY (date, segment, route)
);

CREATE TABLE fpi_derivatives (      -- NSDL: FPI derivative trades and open interest
    date            TEXT NOT NULL,
    product         TEXT NOT NULL,  -- Index Futures, Index Options, Stock Futures, ...
    buy_contracts   REAL, buy_cr  REAL,
    sell_contracts  REAL, sell_cr REAL,
    oi_contracts    REAL, oi_cr   REAL,
    fetched_at      TEXT NOT NULL,
    PRIMARY KEY (date, product)
);

CREATE TABLE econ_calendar (
    id          TEXT PRIMARY KEY,
    at          TEXT NOT NULL,      -- ISO time with offset, as published
    country     TEXT,               -- currency code: USD, CNY, JPY, EUR, GBP, INR
    title       TEXT NOT NULL,
    impact      TEXT,               -- High, Medium, Low, Holiday
    forecast    TEXT,
    previous    TEXT,
    source      TEXT NOT NULL,
    fetched_at  TEXT NOT NULL
);
CREATE INDEX ix_econ_calendar_at ON econ_calendar(at);

CREATE TABLE research_results (     -- eqdesk research: one row per study and case
    study       TEXT NOT NULL,
    key         TEXT NOT NULL,
    stats       TEXT NOT NULL,      -- JSON
    sample_from TEXT,
    sample_to   TEXT,
    computed_at TEXT NOT NULL,
    PRIMARY KEY (study, key)
);

CREATE TABLE outlook_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at      TEXT NOT NULL,
    session     TEXT NOT NULL,      -- the trading day the outlook is for
    kind        TEXT NOT NULL,      -- evening | premarket
    state       TEXT NOT NULL,      -- JSON: every number the report used
    report_path TEXT
);

CREATE TABLE outlook_calls (
    run_id      INTEGER NOT NULL REFERENCES outlook_runs(id),
    call        TEXT NOT NULL,      -- 'gap', 'range', 'setup:SYMBOL:kind', ...
    session     TEXT NOT NULL,
    predicted   TEXT NOT NULL,      -- JSON
    actual      TEXT,               -- JSON, filled when scored
    scored_at   TEXT,
    PRIMARY KEY (run_id, call)
);
