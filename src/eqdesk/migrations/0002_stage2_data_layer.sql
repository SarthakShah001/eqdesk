-- Stage 2: data layer. Prices, index membership over time, corporate actions,
-- fundamentals (long form, point in time) and what happened after each event.

-- Membership of a list over time (e.g. nifty500), so backtests can use the
-- index as it stood on a date and keep stocks that later left it.
CREATE TABLE universe_history (
    list        TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    from_date   TEXT NOT NULL,       -- first as-of date it was seen in the list
    to_date     TEXT,                -- as-of date of the first file without it; NULL = still in
    source      TEXT,
    PRIMARY KEY (list, symbol, from_date)
);

-- Daily candles as Kite serves them. Equities keyed by NSE symbol; indices
-- by Kite's index name ('NIFTY 50', 'NIFTY BANK'), which can't clash.
CREATE TABLE prices_daily (
    symbol  TEXT NOT NULL,
    date    TEXT NOT NULL,
    open    REAL,
    high    REAL,
    low     REAL,
    close   REAL NOT NULL,
    volume  INTEGER,
    source  TEXT NOT NULL DEFAULT 'kite',
    PRIMARY KEY (symbol, date)
) WITHOUT ROWID;

CREATE TABLE price_sync_state (
    symbol            TEXT PRIMARY KEY,
    instrument_token  INTEGER,
    first_date        TEXT,
    last_date         TEXT,
    synced_at         TEXT NOT NULL,
    note              TEXT
);

-- Historical corporate actions, parsed. ratio_from:ratio_to means
-- splits: old face value : new face value; bonus: new shares : held shares.
CREATE TABLE corporate_actions (
    id           TEXT PRIMARY KEY,
    symbol       TEXT,
    bse_code     TEXT,
    ex_date      TEXT NOT NULL,
    record_date  TEXT,
    kind         TEXT NOT NULL,      -- dividend | split | bonus | buyback | rights | other
    purpose      TEXT NOT NULL,
    amount       REAL,               -- rupees per share for dividends
    ratio_from   REAL,
    ratio_to     REAL,
    source       TEXT NOT NULL,
    fetched_at   TEXT NOT NULL
);
CREATE INDEX ix_ca_symbol ON corporate_actions(symbol, ex_date);

-- Fundamentals in long form: one number per row, so a new metric or source
-- needs no migration. A value is usable in a backtest only from known_at.
CREATE TABLE fundamentals (
    symbol       TEXT NOT NULL,
    period_end   TEXT NOT NULL,      -- YYYY-MM-DD
    period_type  TEXT NOT NULL,      -- Q (quarter) | FY (financial year) | TTM
    basis        TEXT NOT NULL,      -- consolidated | standalone | unknown
    metric       TEXT NOT NULL,      -- see datalayer/fundamentals.py METRICS
    value        REAL,
    unit         TEXT NOT NULL,      -- inr_cr | inr | pct | ratio | count
    source       TEXT NOT NULL,
    known_at     TEXT NOT NULL,      -- filing date when known, else when first fetched
    fetched_at   TEXT NOT NULL,
    PRIMARY KEY (symbol, period_end, period_type, basis, metric, source)
);
CREATE INDEX ix_fund_metric ON fundamentals(metric, period_end);

-- Which source wins when several report the same number (lower = preferred).
CREATE TABLE fundamentals_source_rank (
    source  TEXT PRIMARY KEY,
    rank    INTEGER NOT NULL
);

-- What each event did to its underlying: realised move against the implied move
-- captured before it. 1-day and to-expiry both, since the straddle prices to expiry.
CREATE TABLE event_outcomes (
    event_id          TEXT NOT NULL,
    underlying        TEXT NOT NULL,
    event_kind        TEXT NOT NULL,
    event_date        TEXT NOT NULL,
    ref_date          TEXT NOT NULL,     -- last close before the event was known
    ref_close         REAL NOT NULL,
    next_date         TEXT,
    next_close        REAL,
    move_1d_pct       REAL,
    expiry            TEXT,
    expiry_close      REAL,
    move_to_expiry_pct REAL,
    implied_pct       REAL,
    implied_captured_at TEXT,
    computed_at       TEXT NOT NULL,
    PRIMARY KEY (event_id, underlying)
);

-- When each (source, key) was last fetched, including fetches that returned
-- nothing, so refresh intervals work per stock. Generic for later stages.
CREATE TABLE fetch_state (
    source      TEXT NOT NULL,
    key         TEXT NOT NULL,
    fetched_at  TEXT NOT NULL,
    ok          INTEGER NOT NULL,
    note        TEXT,
    PRIMARY KEY (source, key)
);
