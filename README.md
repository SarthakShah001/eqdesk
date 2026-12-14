# eqdesk

## Run on my Mac

```bash
git clone https://github.com/<you>/eqdesk.git && cd eqdesk
python3 -m venv .venv && source .venv/bin/activate
pip install -e '.[llm,dev]'
cp .env.example .env              # then fill in KITE_API_KEY and KITE_API_SECRET yourself
eqdesk init                       # local config files + database
eqdesk login                      # each morning; opens Kite in your browser
eqdesk daily                      # writes reports/briefs/latest.md
```

On your Kite Connect app, set the redirect URL to
`http://127.0.0.1:5678/kite/callback` (the same value as `KITE_REDIRECT_URL`
in `.env`), so `eqdesk login` catches the token by itself.

A personal research desk for Indian equities, built on Kite Connect and exchange
filings. It follows the eight-stage build plan; this repo currently holds
**stage 1, the event desk**:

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

These are my own features for my own use: no Seeking Alpha content, ratings or
branding, and no scraping of NSE's website.

## Setup (macOS)

```bash
cd eqdesk
python3 -m venv .venv && source .venv/bin/activate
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

Other commands: `eqdesk status`, `eqdesk calendar [--days 30] [--all]`,
`eqdesk sync calendar|filings|news|instruments`, `eqdesk tag [--llm]`,
`eqdesk implied-move`, `eqdesk brief [--no-llm]`, `eqdesk usage`.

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
| Headlines | RSS feeds you add in settings | Headlines and links only; check each publisher's terms first |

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
  migrations/0001_*.sql       stage 1 schema; each later stage adds a file
  universe.py                 watchlist + holdings, NSE symbol <-> BSE code
  sources/                    kite, bse, macro (yaml/rule/FRED), rss
  desk/                       stage 1: calendar, filings, implied_move, news, brief
  llm.py                      structured Claude calls, usage logging
  cli.py                      eqdesk commands
tests/                        offline tests with fake Kite and BSE clients
docs/ROADMAP.md               how stages 2 to 8 plug in
```

Run the tests with `pytest`.
