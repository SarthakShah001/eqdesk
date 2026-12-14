-- Stage 3: price adjustment for splits and bonuses, plus stock page bookkeeping.

-- One row per split/bonus checked against the stored candles. status:
--   applied           raw jump found in the candles; adjusted series divides by it
--   already_adjusted  no jump: the source had already adjusted history
--   no_data           candles missing around the ex-date
--   unclear           the observed move fits neither (big news on the ex-date?)
CREATE TABLE price_adjustments (
    action_id       TEXT PRIMARY KEY REFERENCES corporate_actions(id) ON DELETE CASCADE,
    symbol          TEXT NOT NULL,
    ex_date         TEXT NOT NULL,
    factor          REAL NOT NULL,     -- multiply pre-ex-date prices by this
    observed_ratio  REAL,              -- close on ex-date / previous close
    status          TEXT NOT NULL,
    checked_at      TEXT NOT NULL
);
CREATE INDEX ix_padj_symbol ON price_adjustments(symbol, ex_date);
