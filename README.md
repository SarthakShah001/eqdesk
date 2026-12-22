# eqdesk

## Run on my Mac

```bash
git clone https://github.com/<you>/eqdesk.git && cd eqdesk
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e '.[llm,dev]'
cp .env.example .env              # then fill in KITE_API_KEY and KITE_API_SECRET yourself
eqdesk init                       # local config files + database
eqdesk login                      # each morning; opens Kite in your browser
eqdesk daily                      # writes reports/briefs/latest.md
```

Then, any day:

```bash
cd ~/eqdesk && source .venv/bin/activate
eqdesk serve                      # opens the desk in your browser at http://127.0.0.1:8765
```

The browser view has the brief, your portfolio, a page per stock (type a
symbol in the box at the top right) and a Status page with **Log in to Kite**
and **Sync everything** buttons, so after the first setup you don't need the
other commands. It runs only on your Mac (127.0.0.1); stop it with Ctrl+C in
Terminal. eqdesk needs Python 3.11 or newer: macOS's built-in `python3` is
3.9, so install 3.12 (`brew install python@3.12` or python.org) and create
the venv with `python3.12 -m venv .venv`.

On your Kite Connect app, set the redirect URL to
`http://127.0.0.1:5678/kite/callback` (the same value as `KITE_REDIRECT_URL`
in `.env`), so `eqdesk login` catches the token by itself.

A personal research desk for Indian equities, built on Kite Connect and exchange
filings. It follows the eight-stage build plan (status in `docs/ROADMAP.md`).

**Stage 1, the event desk**:

- **Event calendar**: results dates and ex-dates (BSE), index option expiries
  (Kite instrument list), RBI policy and FOMC dates (your `macro_events.yaml`),
  India CPI (estimated from the release rule until you confirm it), US CPI and
  jobs reports (FRED, optional).
- **Filings digest**: BSE announcements for your watchlist and Kite holdings,
  triaged by rules, and optionally by an LLM that adds a one-line summary.
  Routine compliance noise is hidden.
- **Implied move**: for each macro event and each results date of a stock with
  options, the ATM straddle on the first expiry after the event, as a
  percentage of spot. Every snapshot is stored, which builds the
  implied-move history.
- **Daily brief**: one markdown page in `reports/briefs/` with all of the
  above, plus a "Data gaps" section listing anything that failed or was skipped.

**Stage 2, the data layer**:

- **Nifty 500 list over time**: import the constituents CSV you download
  (`ind_nifty500list.csv` from NSE Indices) with
  `eqdesk universe import nifty500 path/to/file.csv`. Each import is a dated
  snapshot; stocks that leave stay on record, for survivorship-free backtests.
- **Daily prices** from Kite's historical API for the watchlist, holdings,
  Nifty 500 and the indices: a one-time backfill from 2010 (about 1,500
  requests for 500 stocks, roughly 10 minutes), then only new days.
- **Corporate actions history** (dividends, splits, bonuses, buybacks) from
  BSE, parsed into amounts and ratios, refreshed weekly per stock.
- **Fundamentals store**: one number per row with the date it became public,
  so backtests never see results early. The free source today is BSE's
  results snapshot (latest two quarters and the last year; history builds up
  from each weekly fetch). Any other source, including a paid one later,
  plugs in as a source class or a long-format CSV
  (`eqdesk import-fundamentals file.csv --source name`).
- **Event outcomes**: what each past event actually moved, next close and to
  expiry, next to the implied move captured before it. Shown in the brief
  for upcoming events of the same kind.

**Stage 3, stock pages** (`reports/stocks/SYMBOL.md`, one per watchlist and
holdings stock, plus an index page):

- Price chart (split- and bonus-adjusted close with its 200-day average),
  52-week range, returns against the Nifty 50.
- Valuation: P/E on trailing four quarters, where it sits in its own history,
  the sector median among stored peers, dividend yield.
- Quarterly and annual results with profit growth, dividends by financial
  year, corporate actions, upcoming events with implied moves, how past
  results moved the stock, and recent filings above the noise threshold.
- Splits and bonuses are checked against the stored candles: a jump that's
  really in the data is adjusted out; history the source already adjusted is
  left alone; anything ambiguous shows up as a data gap.

**Stage 4, portfolio** (`reports/portfolio/README.md`, plus a "Your position"
section on each held stock's page and a short Portfolio section in the brief):

- Kite holdings, positions and cash are stored every day, which builds a value
  history Kite's API doesn't keep.
- Value, invested amount, unrealised and day P&L, weights, sector exposure,
  concentration, and the last year's volatility, beta and drawdown at today's
  weights.
- Upcoming results for your holdings with the rupees at stake (position value
  times the options market's implied move).
- With your Console tradebook imported (`eqdesk import-tradebook FILE`):
  XIRR, the same cash flows run through the Nifty 50 for comparison,
  first-in first-out tax lots with splits, bonuses and pre-2018
  grandfathering, short- and long-term gains by financial year, a rough tax
  figure, the long-term exemption left this year and which lots fit in it,
  lots turning long-term soon, and estimated dividends received.

These are my own features for my own use: no Seeking Alpha content, ratings or
branding, and no scraping of NSE's website.

## Setup (macOS)

```bash
cd eqdesk
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e '.[llm,dev]'      # drop "llm" if you won't use the LLM features
eqdesk init                       # creates .env, config/watchlist.yaml, config/macro_events.yaml, the database
```

Then:

1. **Kite keys**: put `KITE_API_KEY` and `KITE_API_SECRET` in `.env` (git
   ignores it). On your Kite Connect app, set the redirect URL to
   `http://127.0.0.1:5678/kite/callback` so `eqdesk login` catches the token
   itself. Market data (quotes, option chains, instruments) needs the paid
   Kite Connect plan; without it, everything except implied moves still works.
2. **Watchlist**: edit `config/watchlist.yaml` (NSE symbols).
3. **Macro dates**: fill `config/macro_events.yaml` from the RBI and Federal
   Reserve schedules. Nothing is pre-filled, so nothing is guessed.
4. Optional: `FRED_API_KEY` in `.env` for US CPI and jobs-report dates.
5. Optional, paid: LLM triage and the brief's overview. Set `llm.enabled: true`
   in `config/local.yaml`, then either run `ant auth login` once or put
   `ANTHROPIC_API_KEY` in `.env`. The model is `llm.model` in settings;
   `eqdesk usage` shows tokens used by month, to check against the plan's
   cost estimate (which assumed `claude-haiku-5-5`).

## Daily use

```bash
eqdesk login        # once a day; Kite tokens expire at 6 AM IST
eqdesk daily        # sync everything, write reports/briefs/YYYY-MM-DD.md and latest.md
```

`daily` also runs the stage 2 steps: new candles, weekly actions and
fundamentals refreshes, and event outcomes. The first run after importing the
Nifty 500 does the long backfill; start it once by hand with
`eqdesk sync prices` and let it finish.

Other commands: `eqdesk status`, `eqdesk calendar [--days 30] [--all]`,
`eqdesk sync calendar|filings|news|instruments|prices|actions|fundamentals`,
`eqdesk tag [--llm]`, `eqdesk implied-move`, `eqdesk brief [--no-llm]`,
`eqdesk usage`, `eqdesk universe show [list]`, `eqdesk fundamentals SYMBOL`,
`eqdesk outcomes`, `eqdesk pages [SYMBOL ...]`, `eqdesk portfolio [--no-sync]`,
`eqdesk backfill` (whole-market price history, then results),
`eqdesk sync announcements [--since 2021-01-01]` (every BSE company's filings),
`eqdesk sync futures` (daily commodity, rupee and index futures series),
`eqdesk study [--since]` (event study of price reactions to filings; the Research page shows it),
`eqdesk research` (the outlook's studies on our history, weekly), `eqdesk outlook [--gift LEVEL] [--ai]`
(the top-down brief for the next session; run it in the evening and again before 9:15; see docs/OUTLOOK.md),
`eqdesk sync macro` (Cboe, US Treasury, NSDL FPI flows, world calendar; FRED with a free key), `eqdesk grades
[--backtest]`, `eqdesk serve` (the browser app at http://127.0.0.1:8765).

### Portfolio history from Console

Kite's API only returns today's trades. For XIRR and tax lots, download the
tradebook from Console (Reports > Tradebook, segment Equity, CSV; one file per
financial year is fine) and import each file:

```bash
eqdesk import-tradebook ~/Downloads/tradebook-*.csv
```

Importing the same file twice adds nothing. Shares that never went through an
exchange trade (IPO allotments, transfers in, gifts) go in a small CSV with
columns `symbol,trade_date,trade_type,quantity,price` and
`eqdesk import-tradebook --manual FILE`. The portfolio page lists any stock
where the lots and Kite's holdings disagree, so you can see what's missing.
The tax figures use the rates in `portfolio.tax` in settings and are a guide,
not a tax computation.

### Check the live sources once

Everything here was built and tested offline against fake Kite and BSE
clients. After your first `eqdesk login`, run:

```bash
eqdesk doctor       # writes reports/doctor.md
```

It checks each live call the tool relies on (Kite session, instruments, the
BSE scrip-code mapping, quotes, option depth, candles, holdings; BSE
announcements, attachment links, results calendar, action history, results
snapshot; FRED; split adjustment of stored candles) and writes a PASS/WARN/FAIL
table. The report holds no keys, tokens or holdings symbols, so you can share
it to get anything that fails fixed.

To run the evening brief automatically at 18:30 on weekdays (after you've
logged in that morning), add to `crontab -e`:

```
30 18 * * 1-5 cd /path/to/eqdesk && .venv/bin/eqdesk daily >> data/daily.log 2>&1
```

## Data sources and their limits

| Data | Source | Notes |
|---|---|---|
| Quotes, option chains, instruments, holdings | Kite Connect | Paid plan for market data; 1 quote request a second, up to 500 instruments each |
| Announcements, results calendar, corporate actions | BSE, through the unofficial [`bse`](https://bennythadikaran.github.io/BseIndiaApi/) library | Unofficial; queried per scrip code. If BSE changes its API, this breaks until the library updates |
| US CPI and jobs dates | FRED API | Free key |
| RBI, FOMC, confirmed CPI dates | `config/macro_events.yaml` | You fill these from the official schedules |
| Headlines | 10 publisher RSS feeds (ET, Moneycontrol, Mint, Business Standard, BusinessLine) | Headlines and links only; only recent items, so history builds from the first run |
| Every company's announcements | BSE, whole market by day | About 500 a day; backfilled from 2021 |
| Commodity, rupee and index futures | Kite continuous futures (MCX, CDS, NFO) | Daily, stitched across expiries, not roll-adjusted |
| Trades history | Console tradebook CSV you download | Imported, never fetched by the tool; equity segment only |
| Daily candles | Kite historical API | Paid plan; 3 requests a second; current listings only (no delisted stocks) |
| Index constituents | CSV you download from NSE Indices | Imported, never fetched by the tool |
| Results history | BSE's JSON API (`api.bseindia.com`, the same calls its own pages make) | Every quarter and year, standalone and consolidated: 6 years by default (`fundamentals.history_years`; BSE has them back to about 2011); dated by the filing |
| Balance sheet and cash flow | BSE's integrated XBRL filings (SEBI format) | Half-year and full-year files from Mar 2025 (prior-year columns fill a few earlier cash-flow periods); nothing earlier yet |
| Analyst estimates | none | No free source; the only feature that would need a paid plan |

NSE's website is not scraped. BSE scrip codes come from the Kite BSE
instrument list (Kite's `exchange_token` for a BSE equity is its scrip code),
then BSE's search, then a `bse_code` you add in the watchlist.

## Secrets

- `.env`, `data/` (database, Kite session) and `reports/` (briefs list your
  holdings) are git-ignored. `config/watchlist.yaml`, `macro_events.yaml` and
  `local.yaml` are too.
- The Kite access token is stored in `data/secrets/kite_session.json` with
  mode 600. The password and TOTP step is always done by you in the browser.

## Layout

```
config/settings.yaml          non-secret settings (committed); local.yaml overrides
src/eqdesk/
  config.py  db.py            settings/secrets loading; SQLite + numbered migrations
  migrations/000N_*.sql       schema, one file per stage; never edit an applied one
  universe.py                 watchlist + holdings, NSE symbol <-> BSE code
  sources/                    kite, bse, macro (yaml/rule/FRED), rss
  desk/                       stage 1: calendar, filings, implied_move, news, brief
  datalayer/                  stage 2: prices, universe_import, actions, fundamentals, outcomes, adjust, run
  metrics.py                  returns, P/E, dividend yield, financial years (shared by pages and later grades)
  pages/                      stage 3 and 4: stock pages, the portfolio page, SVG charts
  portfolio/                  stage 4: snapshots, tradebook import, tax lots, performance, tax
  doctor.py                   live self-check of every source
  quant/                      stage 6: factor inputs (point in time), sector-relative grades, backtest
  web/                        eqdesk serve: the browser app (server, views, charts, static css/js)
  llm.py                      structured Claude calls, usage logging
  cli.py                      eqdesk commands
tests/                        offline tests with fake Kite and BSE clients
docs/ROADMAP.md               how stages 2 to 8 plug in
docs/FEATURES.md              every feature, its source and status
docs/DESIGN_PRINCIPLES.md     standing rules for all stages
```

Run the tests with `pytest`.
