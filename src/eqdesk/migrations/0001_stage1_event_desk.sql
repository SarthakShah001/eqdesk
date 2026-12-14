-- Stage 1: event desk. Later stages add numbered files; never edit an applied one.

-- One row per listed company the desk knows about. symbol = NSE trading symbol,
-- the canonical key every later stage joins on.
CREATE TABLE securities (
    symbol      TEXT PRIMARY KEY,
    name        TEXT,
    isin        TEXT,
    bse_code    TEXT,
    nse_token   INTEGER,          -- Kite instrument_token on NSE
    bse_token   INTEGER,          -- Kite instrument_token on BSE
    sector      TEXT,             -- filled in stage 2
    updated_at  TEXT NOT NULL
);
CREATE UNIQUE INDEX ix_securities_bse ON securities(bse_code) WHERE bse_code IS NOT NULL;

-- Named lists of symbols: 'watchlist', 'holdings'; stage 6 adds 'nifty500'.
CREATE TABLE universe_members (
    list        TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    added_at    TEXT NOT NULL,
    PRIMARY KEY (list, symbol)
);

-- Snapshot of Kite's instrument master (equities, F&O). Replaced on each sync.
CREATE TABLE instruments (
    instrument_token INTEGER PRIMARY KEY,
    exchange_token   TEXT,
    tradingsymbol    TEXT NOT NULL,
    name             TEXT,
    exchange         TEXT NOT NULL,
    segment          TEXT,
    instrument_type  TEXT,
    expiry           TEXT,
    strike           REAL,
    lot_size         INTEGER,
    tick_size        REAL,
    synced_on        TEXT NOT NULL
);
CREATE INDEX ix_instruments_chain ON instruments(exchange, name, instrument_type, expiry);
CREATE INDEX ix_instruments_symbol ON instruments(exchange, tradingsymbol);

-- Calendar: results dates, ex-dates, expiries, macro releases.
CREATE TABLE events (
    id          TEXT PRIMARY KEY,  -- deterministic, so re-syncs update in place
    event_date  TEXT NOT NULL,     -- YYYY-MM-DD, IST
    event_time  TEXT,              -- HH:MM IST when known
    kind        TEXT NOT NULL,     -- results | ex_date | expiry | rbi_policy | cpi_in | cpi_us | jobs_us | fomc | budget | other
    symbol      TEXT,
    bse_code    TEXT,
    title       TEXT NOT NULL,
    detail      TEXT,
    source      TEXT NOT NULL,
    estimated   INTEGER NOT NULL DEFAULT 0,
    updated_at  TEXT NOT NULL
);
CREATE INDEX ix_events_date ON events(event_date);

-- Exchange announcements (BSE corporate filings).
CREATE TABLE filings (
    id              TEXT PRIMARY KEY,   -- source:native id
    source          TEXT NOT NULL,
    bse_code        TEXT,
    symbol          TEXT,
    company         TEXT,
    published_at    TEXT NOT NULL,      -- ISO, IST
    headline        TEXT,
    subject         TEXT,
    category        TEXT,
    subcategory     TEXT,
    body            TEXT,
    url             TEXT,
    attachment_url  TEXT,
    critical        INTEGER NOT NULL DEFAULT 0,
    raw_json        TEXT,
    fetched_at      TEXT NOT NULL
);
CREATE INDEX ix_filings_published ON filings(published_at);
CREATE INDEX ix_filings_symbol ON filings(symbol, published_at);

-- Triage result per filing. tagger = 'rules' or the LLM model id; LLM overwrites rules.
CREATE TABLE filing_tags (
    filing_id   TEXT PRIMARY KEY REFERENCES filings(id) ON DELETE CASCADE,
    tag         TEXT NOT NULL,
    importance  INTEGER NOT NULL CHECK (importance BETWEEN 1 AND 5),
    summary     TEXT,
    tagger      TEXT NOT NULL,
    tagged_at   TEXT NOT NULL
);

-- RSS headlines (title + link only).
CREATE TABLE news_items (
    id           TEXT PRIMARY KEY,
    feed         TEXT NOT NULL,
    title        TEXT NOT NULL,
    link         TEXT,
    published_at TEXT,
    symbols      TEXT,               -- comma-separated matches against the universe
    fetched_at   TEXT NOT NULL
);

-- Every straddle snapshot is kept: this table is the implied-move history.
CREATE TABLE implied_moves (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    captured_at     TEXT NOT NULL,
    underlying      TEXT NOT NULL,
    event_id        TEXT,
    event_kind      TEXT,
    event_date      TEXT,
    expiry          TEXT NOT NULL,
    spot            REAL NOT NULL,
    strike          REAL NOT NULL,
    ce_symbol       TEXT NOT NULL,
    pe_symbol       TEXT NOT NULL,
    ce_price        REAL NOT NULL,
    pe_price        REAL NOT NULL,
    straddle        REAL NOT NULL,
    move_pct        REAL NOT NULL,
    days_to_expiry  REAL NOT NULL,
    price_basis     TEXT NOT NULL      -- 'mid' or 'ltp'
);
CREATE INDEX ix_im_underlying ON implied_moves(underlying, captured_at);

-- LLM spend, so the monthly cost estimate can be checked against reality.
CREATE TABLE llm_usage (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    at            TEXT NOT NULL,
    job           TEXT NOT NULL,
    model         TEXT NOT NULL,
    input_tokens  INTEGER,
    output_tokens INTEGER,
    request_id    TEXT
);

-- What each sync did, and what failed (shown as data gaps in the brief).
CREATE TABLE sync_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source      TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    ok          INTEGER,
    message     TEXT
);
