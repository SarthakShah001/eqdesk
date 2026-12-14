# Roadmap: how stages 2 to 8 fit

The build plan has eight stages. Stage 1 is done. This file records where each
later stage plugs in, so the structure set up now doesn't need rework.

## Conventions every stage follows

- **Key**: the NSE trading symbol (`securities.symbol`). BSE codes, Kite tokens
  and ISINs hang off it.
- **Schema**: add `src/eqdesk/migrations/000N_<stage>.sql`; never edit an
  applied migration. `PRAGMA user_version` tracks what's applied.
- **Universes**: `universe_members` holds named lists. Stage 1 fills
  `watchlist` and `holdings`; stage 6 adds `nifty500` (and keeps past members,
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

- `sources/kite.py`: add historical candles (`historical_data`, 3 requests a
  second; up to 2,000 days of daily data or 60 days of minute data a request).
- New tables: `prices_daily (symbol, date, o, h, l, c, v)`,
  `corporate_actions` (from BSE `actions`, already fetched for the calendar),
  `fundamentals (symbol, period_end, filed_at, metric, value, source)` in long
  form so metrics can be added without migrations.
- Fundamentals source is an open decision in the plan: exchange XBRL filings
  (free, more parsing, bank coverage to check) or Screener.in Premium
  (₹4,999 a year, check its terms on automated use). Ask before paying.
- Stage 1 hook: implied-move history plus daily prices gives the realised
  move after each event, the comparison that makes the implied move useful.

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

## Stage 7: screener and alerts

- Screens are saved SQL over stage 2 and 6 tables. Alerts watch `filing_tags`
  (importance 5 for your stocks), price levels, grade changes and
  implied-move jumps. The delivery channel (phone push) is still to be chosen.

## Stage 8: dividend grades

- Safety, growth, yield and consistency from `corporate_actions` and
  fundamentals.

## Open decisions (from the plan)

- Fundamentals: XBRL parsing or Screener.in Premium.
- Analyst estimates: pay for a source, or run four factors only.
- Interface: markdown pages (current) or a small local web dashboard.
