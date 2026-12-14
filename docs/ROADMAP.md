# Roadmap

The build plan has eight stages. This file tracks status and records where
each stage plugs in, so the structure set up now doesn't need rework.

| Stage | Status |
|---|---|
| 1. Event desk | Done; not yet run against live data |
| 2. Data layer | Prices, Nifty 500 snapshots, corporate actions, fundamentals store with the free BSE snapshot source, event outcomes: done. Deeper free fundamentals (XBRL): next |
| 3 to 8 | Not started |

## Conventions every stage follows

- **Key**: the NSE trading symbol (`securities.symbol`). BSE codes, Kite tokens
  and ISINs hang off it.
- **Schema**: add `src/eqdesk/migrations/000N_<stage>.sql`; never edit an
  applied migration. `PRAGMA user_version` tracks what's applied.
- **Universes**: `universe_members` holds named lists. Stage 1 fills
  `watchlist` and `holdings`; stage 2 adds `nifty500` (and keeps past members
  for survivorship-free backtests).
- **Sources** go in `src/eqdesk/sources/`, one module each, with a client that
  tests can replace with a fake. **Features** go in their own package beside
  `desk/`.
- **LLM**: only through `llm.structured_call` (logged to `llm_usage`, off by
  default). Numbers and grades always come from code, never from the model.
- **Sync logging**: wrap each source pull in `db.sync_run`, so failures show
  up as data gaps instead of silently stale pages.
- **Point in time**: anything that will feed a backtest stores the date it
  became public (filing date), not only the period it describes.

## Stage 2: data layer

Done (`src/eqdesk/datalayer/`, migration 0002):

- `prices.py`: Kite daily candles, backfill from `prices.history_start` in
  2,000-day chunks, then incremental. Indices stored under Kite's names
  ('NIFTY 50', 'NIFTY BANK').
- `universe_import.py`: dated snapshots of index constituent CSVs into
  `universe_history`; `members_on(list, date)` gives the index as of a date.
- `actions.py`: BSE corporate actions per stock with parsed amounts and ratios.
- `fundamentals.py`: long-form store with `known_at`, source ranking, the
  `FundamentalsSource` protocol, the free `BseSnapshotSource`, and a
  long-format CSV importer for anything else.
- `outcomes.py`: realised move after each event versus the implied move.

Decided Dec 2026: fundamentals start free and stay adaptable to a paid source.

Next in stage 2:

1. **Deeper free fundamentals (XBRL).** BSE results filings carry XBRL
   documents. Add an `XbrlSource` that finds results filings per stock,
   downloads the XBRL, and maps Ind AS tags to `METRICS` (P&L first, then
   balance sheet and cash flow; a separate tag map for banks). Needs a live
   look at BSE's XBRL links first, which this sandbox can't reach: run a
   probe on the Mac before writing the parser.
2. **Price adjustment for splits and bonuses.** Check whether Kite's daily
   candles come adjusted (compare around a known split in
   `corporate_actions`); if not, build adjusted closes from the ratios.
3. **Paid fallback.** If XBRL proves too thin (bank coverage, pre-2018
   history), a paid provider slots in as another source with a better rank.
   Ask before paying.

## Stage 3: stock, dividend and valuation pages

- New package `pages/`: one markdown page per stock under `reports/stocks/`,
  built from stage 2 tables plus `filings` and `events`.
- Dividend history from `corporate_actions`; valuation bands from prices and
  fundamentals.

## Stage 4: portfolio

- `universe.sync_holdings` already pulls Kite holdings. Add a
  `holdings_snapshots` table (daily), positions, and P&L and sector exposure
  views in a `portfolio/` package.

## Stage 5: transcripts and analysis notes

- Filings already carry `attachment_url`. A `research/` package downloads the
  transcript, deck and results PDFs for watchlist filings tagged
  `earnings_call`, `investor_presentation` and `results`, extracts text, and
  writes quarter-on-quarter summaries (bank-specific: NIM, deposits, asset
  quality).
- Weekly bull and bear notes cite the filing id for every claim and are
  marked as generated.

## Stage 6: quant and factor grades

- `quant/` package: sector-relative percentiles on value, growth,
  profitability, momentum and (where estimates exist) EPS revisions; banks and
  NBFCs get their own metric set.
- Backtest before showing grades: monthly, filing-date aligned, including
  stocks that left the index, with trading costs.
- Known gap: Kite has no history for delisted stocks, so a stock that left
  the Nifty 500 because it delisted has no prices after the fact. Record
  these cases rather than silently dropping them.

## Stage 7: screener and alerts

- Screens are saved SQL over stage 2 and 6 tables. Alerts watch `filing_tags`
  (importance 5 for your stocks), price levels, grade changes and
  implied-move jumps. The delivery channel (phone push) is still to be chosen.

## Stage 8: dividend grades

- Safety, growth, yield and consistency from `corporate_actions` and
  fundamentals.

## Open decisions (from the plan)

- Analyst estimates: pay for a source, or run four factors only.
- Interface: markdown pages (current) or a small local web dashboard.
