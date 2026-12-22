-- Index option snapshots from each outlook run: ATM straddle per expiry, for term structure and history.
CREATE TABLE option_snapshots (
    taken_at    TEXT NOT NULL,
    underlying  TEXT NOT NULL,      -- NIFTY, BANKNIFTY
    expiry      TEXT NOT NULL,
    spot        REAL NOT NULL,
    strike      REAL NOT NULL,
    call_price  REAL NOT NULL,
    put_price   REAL NOT NULL,
    straddle    REAL NOT NULL,
    dte         REAL NOT NULL,      -- calendar days to the 15:30 expiry
    iv          REAL,               -- approximate, % a year: straddle / spot / (0.8 √(dte/365))
    PRIMARY KEY (taken_at, underlying, expiry)
);
CREATE INDEX ix_option_snapshots ON option_snapshots(underlying, taken_at);
