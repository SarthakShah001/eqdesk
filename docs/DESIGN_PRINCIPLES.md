# Design principles

Standing rules for every stage from here on. They sit alongside the hard rules
in `CLAUDE.md` and the plan in `docs/ROADMAP.md`.

## 1. Personal now, product later

eqdesk is for personal use today. The plan is to turn it into a product later,
so build with that in mind, but never in a way that slows down the personal
version. When a choice costs little now and saves a rewrite later, take it. When
it would hold up a personal feature, ship the feature and note the debt.

## 2. Every data feed sits behind a swappable adapter

Each source (Kite Connect, BSE, FRED, user downloads, any paid feed later) is
reached through an adapter with a stable interface. The rest of the code never
calls a vendor's API directly, so a feed can be replaced without touching the
analysis or the pages.

Kite Connect data is licensed for personal use only. A product would need a
different, licensed feed, and the adapter is the place that swap happens.

## 3. No single-user shortcuts

API keys, settings and watchlists belong to a user, never hard-coded and never
assumed to be global. Even while there is only one user, code reads them as
"this user's" so that adding a second user is a data change, not a rewrite.

## 4. Data, analysis and display are separate layers

- **Data**: sources, adapters, the store.
- **Analysis**: metrics, grades, backtests, screens. Reads the store, returns
  plain data, knows nothing about how it will be shown.
- **Display**: CLI, markdown reports, the local web app.

A web app can then replace the CLI later without changing the layers below it.

## 5. Engineering basics

- Tests for every feature, run before every commit.
- Behaviour that may change lives in config files, not in code.
- No secrets in git: keys live only in `.env`, which is git-ignored.

## Where the code stands today

Known gaps against these rules, to close as the stages touch them:

- Watchlist, settings and Kite keys are single files (`config/watchlist.yaml`,
  `config/settings.yaml`, `.env`), not per user.
- Sources are passed in as clients (so tests use fakes), and fundamentals
  already rank sources, but there is no common adapter interface yet across
  prices, filings and results.
- The stock key is the NSE trading symbol; see `docs/ROADMAP_MULTI_ASSET.md`
  for the move to a generic asset key.
