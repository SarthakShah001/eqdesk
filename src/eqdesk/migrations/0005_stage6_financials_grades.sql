-- Stage 6 groundwork: full results history from BSE, company profile, peers,
-- and the factor grades computed from them.

-- Every line of a filed result as BSE serves it, for the financials tables.
-- Canonical numbers for screens and grades go to `fundamentals`; this keeps
-- the rest (cost heads, NPAs, notes) so the page can show the whole statement.
CREATE TABLE results_lines (
    symbol       TEXT NOT NULL,
    basis        TEXT NOT NULL,      -- standalone | consolidated
    period_end   TEXT NOT NULL,
    period_type  TEXT NOT NULL,      -- Q | FY
    line_no      INTEGER NOT NULL,
    label        TEXT NOT NULL,
    value        REAL,               -- converted: rupees crore for amounts
    unit         TEXT NOT NULL,      -- inr_cr | inr | pct | count | text
    source       TEXT NOT NULL,
    fetched_at   TEXT NOT NULL,
    PRIMARY KEY (symbol, basis, period_end, period_type, line_no)
) WITHOUT ROWID;

-- What BSE says about the company now (refreshed, not point in time).
CREATE TABLE stock_profile (
    symbol        TEXT PRIMARY KEY,
    bse_code      TEXT,
    sector        TEXT,              -- BSE's sector, the peer group for grades
    industry      TEXT,
    igroup        TEXT,
    isubgroup     TEXT,
    index_name    TEXT,
    face_value    REAL,
    mcap_cr       REAL,
    mcap_ff_cr    REAL,
    pe            REAL,              -- BSE's own figures, for cross-checking ours
    pb            REAL,
    roe_pct       REAL,
    fetched_at    TEXT NOT NULL
);

-- BSE's peer group per stock, with the snapshot BSE shows next to each.
CREATE TABLE peers (
    symbol       TEXT NOT NULL,
    peer_code    TEXT NOT NULL,
    peer_name    TEXT,               -- BSE short name (usually the NSE symbol)
    pos          INTEGER NOT NULL,
    data         TEXT,               -- JSON: ltp, pe, opm, npm, revenue, pat, eps, quarter
    fetched_at   TEXT NOT NULL,
    PRIMARY KEY (symbol, peer_code)
);

-- Factor grades. score is a percentile (0-100) within the peer group;
-- grade is the letter it maps to. One row per stock, factor and date.
CREATE TABLE grades (
    as_of        TEXT NOT NULL,
    symbol       TEXT NOT NULL,
    factor       TEXT NOT NULL,      -- valuation | growth | profitability | momentum | earnings | composite
    score        REAL,
    grade        TEXT,
    peer_group   TEXT,
    n_peers      INTEGER,
    coverage     REAL,               -- share of the factor's inputs that were available
    detail       TEXT,               -- JSON: each input's value and percentile
    computed_at  TEXT NOT NULL,
    PRIMARY KEY (as_of, symbol, factor)
);
CREATE INDEX ix_grades_symbol ON grades(symbol, as_of);
