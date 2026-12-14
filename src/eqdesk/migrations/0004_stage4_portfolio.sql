-- Stage 4: portfolio. Daily Kite snapshots plus trades imported from the
-- Zerodha Console tradebook (Kite's API only returns today's trades).

-- One row per stock per trading day, as Kite reported it at capture time.
-- `date` is the session the prices describe (a pre-market run describes the
-- previous session). Raw Kite quantities are kept so the held quantity can be
-- recomputed if the reading of Kite's fields turns out wrong.
CREATE TABLE holdings_snapshots (
    date            TEXT NOT NULL,
    symbol          TEXT NOT NULL,
    exchange        TEXT,
    isin            TEXT,
    quantity        REAL NOT NULL,      -- held: Kite quantity + t1_quantity
    kite_quantity   REAL,
    t1_quantity     REAL,
    collateral_quantity REAL,
    average_price   REAL,
    last_price      REAL,
    close_price     REAL,               -- previous close, per Kite
    pnl             REAL,               -- Kite's figure
    day_change_pct  REAL,
    captured_at     TEXT NOT NULL,
    PRIMARY KEY (date, symbol)
);

CREATE TABLE positions_snapshots (
    date            TEXT NOT NULL,
    exchange        TEXT NOT NULL,
    symbol          TEXT NOT NULL,
    product         TEXT NOT NULL,
    quantity        REAL NOT NULL,
    average_price   REAL,
    last_price      REAL,
    pnl             REAL,
    realised        REAL,
    unrealised      REAL,
    m2m             REAL,
    captured_at     TEXT NOT NULL,
    PRIMARY KEY (date, exchange, symbol, product)
);

-- Totals per trading day, so the value history survives later edits.
CREATE TABLE portfolio_daily (
    date            TEXT PRIMARY KEY,
    invested        REAL NOT NULL,      -- sum of Kite average price x quantity
    market_value    REAL NOT NULL,
    day_change      REAL,               -- rupees, from Kite's previous close
    cash            REAL,               -- equity segment net, when margins were read
    n_holdings      INTEGER NOT NULL,
    captured_at     TEXT NOT NULL
);

-- Equity delivery and intraday trades. trade_id is unique per exchange;
-- manual rows (IPO allotments, transfers in) get a synthetic id.
CREATE TABLE trades (
    exchange        TEXT NOT NULL,
    trade_id        TEXT NOT NULL,
    symbol          TEXT NOT NULL,      -- NSE symbol where the ISIN maps to one
    isin            TEXT,
    trade_date      TEXT NOT NULL,      -- YYYY-MM-DD
    side            TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    quantity        REAL NOT NULL CHECK (quantity > 0),
    price           REAL NOT NULL CHECK (price >= 0),
    order_id        TEXT,
    executed_at     TEXT,
    source          TEXT NOT NULL,      -- console_tradebook | manual
    imported_at     TEXT NOT NULL,
    PRIMARY KEY (exchange, trade_id)
);
CREATE INDEX ix_trades_symbol ON trades(symbol, trade_date);
