-- Event study: how each stock moved around each of its filings, against the Nifty 500.
CREATE TABLE filing_reactions (
    filing_id     TEXT PRIMARY KEY,
    symbol        TEXT NOT NULL,
    tag           TEXT NOT NULL,
    importance    INTEGER,
    published_at  TEXT NOT NULL,
    event_date    TEXT NOT NULL,      -- first session that could react
    ref_date      TEXT NOT NULL,      -- last close before the filing was public
    ar_0          REAL,               -- abnormal return on the event day, %
    car_1         REAL,               -- days 0 to +1
    car_5         REAL,
    car_20        REAL,
    car_60        REAL,
    pre_5         REAL,               -- the 5 sessions before: a leak shows here
    vol_ratio     REAL,               -- event-day volume / average of the 20 sessions before
    profit_growth REAL,               -- results filings: YoY net profit growth of the quarter, %
    computed_at   TEXT NOT NULL
);
CREATE INDEX ix_reactions_tag ON filing_reactions(tag, event_date);
CREATE INDEX ix_reactions_symbol ON filing_reactions(symbol, event_date);
