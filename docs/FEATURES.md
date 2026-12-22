# Feature inventory

Every feature a full research tool for investors offers, rebuilt for Indian
markets from our own data and code: no other service's content, ratings or
branding. Each row says where its data comes from and how far along it is.
Updated 15 Dec 2026.

**Status**

- **Built**: in the code and tested (most not yet run on a full live market).
- **Partial**: some of it built; the gap is named.
- **Next**: the free source is proven (probed live), code still to write.
- **Free**: a free official source exists but hasn't been probed yet.
- **Paid**: no free source; needs a paid data plan (ask before buying).
- **Product**: only matters once eqdesk serves other users.

**Sources**

| Short name | What it is |
|---|---|
| Kite | Zerodha Kite Connect: instruments, daily history, quotes, holdings, positions, margins (personal-use licence) |
| BSE results | BSE's results APIs: P&L by quarter and year (available back to about 2011; 6 years fetched by default), standalone and consolidated |
| BSE XBRL | BSE's integrated financial filings (SEBI XBRL): balance sheet and cash flow, half-yearly and yearly, from Mar 2025 |
| BSE profile | BSE company header, trading stats, shareholding summary, peer table |
| BSE filings | BSE announcements and corporate actions |
| Console | The tradebook CSV you download from Zerodha Console |
| FRED | US macro series (free key) |
| RSS | News headlines from publishers' feeds (title and link only) |
| LLM | Optional, off by default, paid per use |

## 1. Stock page

| Feature | Source | Status | Stage |
|---|---|---|---|
| Header: price, day change, close date, sector and list tags | Kite, BSE profile | Built | 3 |
| Key stats: market cap, P/E, P/B, ROE, dividend yield, TTM revenue and profit, promoter % | Kite, BSE results, BSE profile | Built | 3 |
| 52-week range bar | Kite | Built | 3 |
| Price chart, 1M to max, with Nifty comparison rebased to 100 | Kite | Built | 3 |
| Split- and bonus-adjusted history | Kite, BSE filings | Built | 2 |
| Factor grade strip with peer percentiles | own grades | Built | 6 |
| What drives the grade (strongest and weakest measures) | own grades | Built | 6 |
| Your position on the stock page | Kite, Console | Built | 4 |
| Upcoming events for the stock | BSE filings | Built | 1 |
| Index level charts (Nifty, sectors, VIX, factor indices) | Kite | Built | 2 |
| Daily commodity, rupee and index futures series (gold, silver, crude, gas, base metals, USDINR, Nifty) | Kite continuous futures | Built: first live run pending | 2 |
| Technical overlays: moving averages, RSI, volume bars | Kite | Free | 3 |
| Intraday chart | Kite (minute candles) | Free | later |
| Risk stats: beta, volatility, max drawdown | Kite | Partial: portfolio level only | 3 |
| Company description and management | BSE profile / annual report | Free | 3 |

## 2. Financial statements

| Feature | Source | Status | Stage |
|---|---|---|---|
| Income statement, quarterly and annual, standalone and consolidated | BSE results | Built | 6 |
| Bank income statement (interest earned, NII, provisions, NPAs, capital ratios) | BSE results | Built | 6 |
| YoY growth rows and charts | BSE results | Built | 6 |
| Full statement exactly as filed | BSE results | Built | 6 |
| Balance sheet (assets, equity, borrowings, receivables, inventory, cash) | BSE XBRL | Built: Mar 2025 on; live-tested on 7 stocks, full run pending | 2 |
| Bank balance sheet (advances, deposits, investments) | BSE XBRL | Built; NBFC formats not yet mapped | 2 |
| Cash flow statement (operating, investing, capex, free cash flow) | BSE XBRL | Built: half-year and full-year | 2 |
| Balance sheet and cash flow before Mar 2025 | older results XBRL or annual-report XBRL | Free: endpoint not yet found | 2 |
| Segment results | BSE XBRL (segment tags) | Next | 3 |
| Ratios: ROCE, debt/equity, interest cover, working-capital days, asset turnover | BSE XBRL + BSE results | Partial: ROCE, debt/equity, net debt, current ratio, cash conversion, FCF yield built | 3 |
| Excel/CSV export of a company's financials | own store | Free | 3 |
| Restated/revised filings handled by filing date | BSE XBRL (`revised_date_time`) | Built: a restatement never takes the original's date | 2 |

## 3. Valuation

| Feature | Source | Status | Stage |
|---|---|---|---|
| P/E now and P/E history at month-ends (point in time) | Kite, BSE results | Built | 3 |
| Sector median P/E | own store | Built | 3 |
| Earnings, sales and EBITDA yields vs peers | Kite, BSE results | Built | 6 |
| EV/EBITDA, EV/sales, price/book history, price/cash flow | Kite, BSE XBRL | Next | 3 |
| Valuation vs own 5-year range | own store | Free | 3 |
| Simple fair-value bands (P/E reversion, DCF calculator you fill in) | own store | Free | later |

## 4. Earnings and estimates

| Feature | Source | Status | Stage |
|---|---|---|---|
| Results calendar with board-meeting dates | BSE filings | Built | 1 |
| Implied move before results (options) | Kite | Built | 1 |
| Price reaction after past results | Kite | Built | 2 |
| Event study: abnormal return and volume around every kind of filing, whole market, with monthly-clustered t-stats | Kite, BSE filings | Built: runs after the announcements backfill | 6 |
| Post-results drift by profit growth (does the price keep moving after strong or weak quarters?) | Kite, BSE results, BSE filings | Built | 6 |
| Research page: backtest and event-study reports in the app | own reports | Built | 6 |
| Daily top-down outlook: global, macro, flows, events, India state, regime evidence, validated setups, expected open and range | Cboe, US Treasury, NSDL, world calendar, Kite, BSE, own research | Built: first live run pending | 7 |
| Outlook scorecard: each run's calls scored against what happened (gap, range, move band, setups, option-implied moves) | own store | Built | 7 |
| Index options view: ATM straddles by expiry, implied move and vol, history percentile | Kite | Built: first live run pending | 7 |
| Scheduled evening and pre-market runs with notifications | launchd | Built: install with `eqdesk schedule install` | 7 |
| NSE holiday and official macro calendars (RBI, MoSPI, FOMC) | committed from official schedules | Built: refresh yearly | 1 |
| Research behind the outlook (gap model, gaps after the open, VIX range, calendar, regimes, setups vs a survivorship baseline) | own store | Built | 6 |
| Earnings trend (acceleration, consecutive growth) | BSE results | Built | 6 |
| Results vs last year and last quarter on the day | BSE results | Partial: next-day sync, not live | 1 |
| Analyst consensus estimates, revisions, surprises | none free | Paid | — |
| Estimate revision grade | needs estimates | Paid (earnings trend stands in) | 6 |

## 5. Factor grades and ratings

| Feature | Source | Status | Stage |
|---|---|---|---|
| Valuation, growth, profitability, momentum, earnings-trend grades | own grades | Built | 6 |
| Overall grade (weighted composite) | own grades | Built | 6 |
| Sector-relative ranking; banks graded as their own group | own grades | Built | 6 |
| Point-in-time inputs (filing dates, never look-ahead) | own store | Built | 6 |
| Backtest: quintile returns, spread, hit rate, information coefficient | own grades | Built: first live run 16 Dec 2026 (overall grade IC t 2.2 over 35 months) | 6 |
| Grade history per stock and grade-change list | own grades | Partial: stored daily, no page yet | 6 |
| Quality measures in the profitability grade (ROCE, debt/equity, cash conversion; FCF yield in valuation) | BSE XBRL | Built | 6 |
| Financial-health / bankruptcy risk score (Altman-style, interest cover) | BSE XBRL | Next | 6 |
| Top-rated lists by sector | own grades | Partial: screener presets | 7 |
| Custom factor weights per user | config | Partial: config file, no UI | 6 |

## 6. Dividends

| Feature | Source | Status | Stage |
|---|---|---|---|
| Dividend yield, payment history, per-share by financial year | BSE filings | Built | 3 |
| Dividend growth rate | BSE filings | Built | 3 |
| Upcoming ex-dates | BSE filings | Built | 1 |
| Payout ratio, cash-flow cover | BSE results, BSE XBRL | Next | 8 |
| Dividend safety, growth, yield and consistency grades | own grades | Free (after XBRL) | 8 |
| Dividend income calendar and forecast for your holdings | Console, BSE filings | Partial: received dividends only | 8 |

## 7. Ownership

| Feature | Source | Status | Stage |
|---|---|---|---|
| Promoter / public holding by quarter | BSE profile | Built | 3 |
| FII and DII holding | BSE profile (peer table) | Partial: latest quarter only | 3 |
| Full shareholding pattern history | BSE (shareholding endpoints) | Free | 3 |
| Promoter pledges | BSE | Free | 3 |
| Insider trades (SEBI PIT disclosures) | BSE | Free | 3 |
| Substantial acquisitions (SAST) | BSE | Free | 3 |
| Bulk and block deals | BSE | Free | 3 |
| Mutual-fund holdings of a stock | AMFI / fund factsheets | Free: user download | later |

## 8. Peers

| Feature | Source | Status | Stage |
|---|---|---|---|
| BSE peer table (price, P/E, revenue, profit, margins) | BSE profile | Built | 3 |
| Graded peers in the same group with sortable metrics | own grades | Built | 6 |
| Side-by-side compare of 2–5 chosen stocks | own store | Free | 3 |

## 9. Filings, news and research

| Feature | Source | Status | Stage |
|---|---|---|---|
| Filings feed per stock with tags and importance | BSE filings | Built | 1 |
| Daily digest of important filings | BSE filings | Built | 1 |
| News headlines from 10 publisher feeds, matched to every listed stock | RSS | Built: history builds from Dec 2026 | 1 |
| Whole-market announcements archive (every BSE company, ~500 a day) | BSE filings | Built: backfill from 2021 | 2 |
| Daily brief (markdown + web) | all of the above | Built | 1 |
| One-line filing summaries | LLM | Built, off by default | 1 |
| Earnings-call transcripts (from company filings) | BSE filings (PDF) | Free | 5 |
| Transcript summaries, tone and Q&A highlights | LLM | Paid per use | 5 |
| Investor presentations archive | BSE filings | Free | 5 |
| Your own analysis notes per stock, dated | own store | Free | 5 |
| Annual reports archive and key-section extracts | BSE (annual report filings) | Free | 5 |
| Credit rating actions | BSE filings | Partial: tagged in feed | 1 |

## 10. Screener

| Feature | Source | Status | Stage |
|---|---|---|---|
| Filter by grade, P/E, market cap, sector, your stocks | own grades | Built | 7 |
| Presets (quality growth, value, momentum, top overall, cheap and improving) | own grades | Built | 7 |
| Sortable table, CSV export | own store | Built | 7 |
| Whole-market universe (all NSE equities, top 500 by liquidity) | Kite | Built: backfill running | 2 |
| Any metric as a filter, saved screens, custom columns | own store | Free | 7 |
| Screen backtests (how a saved screen did historically) | own store | Free | 7 |

## 11. Portfolio

| Feature | Source | Status | Stage |
|---|---|---|---|
| Holdings, value, day change, unrealised P&L | Kite | Built | 4 |
| Tradebook import, tax lots, realised gains | Console | Built | 4 |
| XIRR vs Nifty (mirror portfolio) | Console, Kite | Built | 4 |
| Capital-gains estimate, harvesting room, lots turning long-term | Console | Built | 4 |
| Sector exposure, concentration, beta, volatility, drawdown | Kite | Built | 4 |
| Events with rupees at stake (implied moves) | Kite, BSE filings | Built | 4 |
| Portfolio grade profile (value-weighted grades) | own grades | Built | 6 |
| F&O positions | Kite | Built | 4 |
| Value history chart | Kite | Built: one point per sync | 4 |
| Dividend income received | Console, BSE filings | Built | 4 |
| Portfolio health check (weak grades, overlap, concentration warnings) | own grades | Free | 7 |
| Multiple portfolios and model portfolios | own store | Free | later |
| Rebalance suggestions to target weights | own store | Free | later |

## 12. Alerts and watchlists

| Feature | Source | Status | Stage |
|---|---|---|---|
| Watchlist (one list) | config | Built | 1 |
| Multiple watchlists, editable in the app | own store | Free | 7 |
| Price and % move alerts | Kite | Free | 7 |
| Grade-change alerts | own grades | Free | 7 |
| Filing, results and ex-date alerts | BSE filings | Partial: in daily brief | 7 |
| Delivery: Mac notification, email | local / your mail | Free | 7 |

## 13. Markets overview

| Feature | Source | Status | Stage |
|---|---|---|---|
| Index tiles, sparklines, ticker | Kite | Built | 2 |
| Movers among liquid stocks | Kite | Built | 2 |
| Sector performance heatmap | Kite (sector indices) | Free | 7 |
| Market breadth (advances/declines, % above 200-day) | Kite | Free | 7 |
| Factor-index performance (momentum, value, quality, low-vol) | Kite | Partial: stored, no page | 7 |
| Macro calendar (RBI, CPI, Fed, jobs, budget) | config + FRED | Built | 1 |
| FII/DII daily flows | NSE publishes; no scraping | Free only as a file you download | later |

## 14. Beyond Indian equities

See `docs/ROADMAP_MULTI_ASSET.md`: crypto, US stocks, commodities, bonds,
cross-asset view.

## 15. Product (later)

| Feature | Status |
|---|---|
| Accounts, login, per-user keys, settings and watchlists | Product |
| Licensed market and fundamentals data (Kite is personal-use only) | Product, Paid |
| Hosting, backups, billing | Product |

## What a paid plan would add

Only one thing in this list has no free source: **analyst consensus estimates**
(estimates, revisions, surprises). Everything else is built, or is free from
Kite, BSE or files you download. The one weak spot among the free sources is
balance-sheet and cash-flow history from before Mar 2025 (the XBRL filings
start there; the first file's prior-year column holds only cash), which needs an older
BSE XBRL source we haven't found yet.
