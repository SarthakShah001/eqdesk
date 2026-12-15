# Roadmap

The build plan has eight stages. This file tracks status and records where
each stage plugs in, so the structure set up now doesn't need rework.

| Stage | Status |
|---|---|
| 1. Event desk | Done; not yet run against live data |
| 2. Data layer | Done: daily history for every NSE equity and 26 indices (Kite), top-500 liquidity list, corporate actions, P&L history from BSE's results API (6 years by default; BSE has about 2011 on), event outcomes, balance sheet and cash flow from BSE's integrated XBRL filings (Mar 2025 on; live-tested on 7 stocks, full run pending). Next: NBFC balance-sheet tags; older history |
| 3. Stock pages | Done: pages, price adjustment for splits and bonuses, `eqdesk doctor` |
| 4. Portfolio | Done: snapshots, tradebook import, tax lots, XIRR vs Nifty, exposure, risk, page |
| 5. Transcripts and notes | Not started (summaries need a paid LLM: ask first) |
| 6. Quant and factor grades | Done: five sector-relative grades plus overall, banks separate, point-in-time backtest |
| 7. Screener and alerts | Screener done in the web app; alerts not started |
| 8. Dividend grades | Not started (its cash-flow input now exists) |

The full feature list, with sources and status: `docs/FEATURES.md`.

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
2. ~~Price adjustment for splits and bonuses.~~ Done in stage 3
   (`datalayer/adjust.py`, table `price_adjustments`): each event is checked
   against the stored candles rather than assuming either way.
3. **Paid fallback.** If XBRL proves too thin (bank coverage, pre-2018
   history), a paid provider slots in as another source with a better rank.
   Ask before paying.

## Stage 3: stock, dividend and valuation pages

Done (`src/eqdesk/pages/`, `metrics.py`, `doctor.py`, migration 0003):

- `pages/stock.py`: `reports/stocks/SYMBOL.md` with an SVG chart, returns,
  valuation, results, dividends and actions, events, outcomes and filings;
  `reports/stocks/README.md` indexes them. Written by `eqdesk daily` and
  `eqdesk pages`.
- `metrics.py`: point-in-time helpers (trailing EPS, P/E and its history,
  sector median, dividend yield, returns) that stage 6 grades will reuse.
- `datalayer/adjust.py`: split and bonus adjustment, checked per event.
- `doctor.py`: `eqdesk doctor` runs every live call and writes a shareable
  report, since none of the live paths can be exercised from the sandbox.

Next: EV/EBITDA and historical P/B, now that the XBRL balance sheet exists.

## Stage 4: portfolio

Done (`src/eqdesk/portfolio/`, `pages/portfolio.py`, migration 0004):

- `snapshot.py`: holdings (Kite `quantity` + `t1_quantity`), net positions
  and equity cash per session into `holdings_snapshots`,
  `positions_snapshots` and `portfolio_daily`. A run before 09:15 IST is
  filed under the previous session.
- `trades.py`: Console tradebook import (header found past any preamble,
  equity rows only, idempotent), plus a manual CSV for allotments and
  transfers. BSE symbols map to NSE ones through the ISIN.
- `lots.py`: FIFO replay with same-day intraday netting, splits (rescale),
  bonuses (zero-cost lot), estimated dividends, 31 Jan 2018 grandfathering
  (refused when it can't tell whether the stored price is split-adjusted),
  and reconciliation against Kite's holdings.
- `perf.py`: XIRR, the benchmark mirror, risk at today's weights, exposure.
- `tax.py`: gains by financial year, a rough estimate with STCL set-off,
  exemption left, FIFO-aware harvesting room, lots turning long-term.

Not verified live: the reading of Kite's `quantity` and `t1_quantity` (the
doctor compares Kite's own P&L against both readings), and the Console
tradebook's exact columns (the importer takes several spellings).

Next: mutual funds (Kite's Coin holdings API), a charges and STT model for
net XIRR, and the dividend payment date rather than the ex-date.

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
- Interface: decided Dec 2026, both. Pages are written as markdown and served
  by `eqdesk serve`, a local web view (`web.py`) that builds them live from
  the store and runs login and sync from buttons.
