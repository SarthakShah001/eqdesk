# Market outlook: a repeatable top-down brief

`eqdesk outlook` writes the same brief every time it runs: evening (after the
close, for tomorrow) and pre-market (before 9:15, with what happened
overnight). Every number comes from code; every claim about what tends to
happen next comes from a study run on our own history, with its sample size.
An optional AI write-up turns the numbers into a short view, off by default.

## Principles (from the research behind it, Dec 2026)

1. **Evidence, not indicators.** Most macro indicators move *with* the market;
   few predict it. Each signal the brief uses is tested on our data
   (`eqdesk research`), and the brief prints its record (cases, hit rate,
   average). Signals without an edge are shown as context only.
2. **Risk is more forecastable than direction.** India VIX forecasts the day's
   range (R² 0.37); regimes change the spread of outcomes far more than the
   average. The brief leads with expected range and gap, then direction.
3. **Lead with the one call, keep it to a page, own the misses.** Each run logs
   its calls; the next run scores them (practice from professional morning notes).
4. **Free, official or openly published sources first.** No NSE website
   scraping. Each source is an adapter; a missing one shows as a data gap.

## What the research found (16 years of our data, 2010-2026)

| Finding | Numbers | Use |
|---|---|---|
| US close predicts the Nifty's opening gap | gap ≈ 0.09% + 0.28 × S&P 500 move; out-of-sample direction right 71-87% a year (weaker since GIFT Nifty trades overnight) | Expected open |
| Gaps under 0.2% close during the day; large gaps rarely do | fill rate 86% (flat) vs 18-27% (over 1%) | Opening plan |
| India VIX ranks the next day's range well and carries a modest premium | range = −0.22 + 1.27 × VIX/√252 (R² 0.37); implied 17.6% vs realised 16.2% since 2015. (79% of days inside VIX's 1-sd band is mostly fat tails, kurtosis 22, not overpricing.) | Expected range, option pricing |
| Pre-holiday sessions | +0.12% avg, up 59% (others +0.04%, 53%) | Calendar flag |
| Stress states are followed by *better* returns, with more risk | VIX ≥ 25: next 20 days up 78%; breadth < 25%: up 69% | Regime table |
| US 10-year up > 25 bp in 20 sessions | next 20 days up 44%, avg −0.36% (baseline 61%, +0.90%) | The one bearish macro signal found |
| Stock setups vs a survivorship baseline (liquid 500, 2016+), after a 0.4% round trip, tradable stocks only, same-open benchmark | dip of 8% in an uptrend: +1.17 pts over 20 sessions, holdout 2024+ +1.03; 52-week high on volume: +0.92, holdout +1.30; near the high +0.57, holdout +0.59; strong-uptrend pullback +0.67, holdout +0.29; "held up in a down week": no edge. Caveat: the rules were chosen after seeing 2016-2026 data, so the holdout is not blind; survivorship remains. | Setup list |

Literature agrees: FII flows mostly follow returns (feedback trading) rather
than lead them; PCR and max pain have no published predictive record; trend
filters cut drawdowns more than they add return.

## Sources

| Data | Source | Cost / sign-up | Freshness |
|---|---|---|---|
| S&P 500, VIX, VIX9D, VIX3M, VVIX, SKEW, VXN, VXEEM (EM), VXFXI (China), OVX (oil), GVZ (gold) | Cboe daily index files | free, none | US close |
| US Treasury yields (1m-30y) | US Treasury daily CSV | free, none | US close |
| FPI flows (equity, debt, derivatives OI), domestic MF flows | NSDL daily report | free, none | same evening |
| World economic calendar (US, China, Japan, Europe, UK, India) with forecasts | Fair Economy weekly feed (personal use; no redistribution) | free, none | live |
| Headlines | publisher RSS, Google News topic feeds, RBI press releases | free, none | live |
| Dollar index, Brent, Nasdaq, Nikkei, US credit spreads, US breakevens | FRED API | free key (you sign up) | next morning |
| Indian prices, breadth, sectors, India VIX, grades | the eqdesk store (Kite, BSE) | existing | daily |
| Option chain OI, straddle, commodities, USD/INR futures | Kite (when logged in) | existing plan | live |
| GIFT Nifty | none clean (NSE IX site) | — | enter by hand: `--gift 25430` |

## The brief, in order

1. **The call**: one paragraph. Expected open (model, or GIFT Nifty if given),
   expected range, regime, and the stance that follows.
2. **Overnight / global**: US equities and vol, yields and their 20-day change,
   EM and China vol, oil and gold vol, dollar and Brent if FRED is set up.
3. **Macro and events**: next 48 hours of world events (impact, forecast),
   India events (results, ex-dates, expiries, holidays), central-bank news.
4. **Flows and positioning**: FPI equity flow (day, 5-day, 20-day), MF flow,
   FPI index-futures OI; Nifty options PCR, call/put OI walls, ATM straddle
   (with Kite).
5. **India state**: trend, levels (swing highs/lows, averages), breadth and
   its direction, sector leaders and laggards, factor indices, India VIX and
   realised volatility.
6. **What history says about now**: each validated study applied to today's
   state, with its sample.
7. **Setups**: stocks matching validated setups today, ranked by grade; an
   avoid list; each with the setup's historical record.
8. **News**: top matched and macro headlines.
9. **Scorecard**: yesterday's calls against what happened; running hit rates.
10. **Data gaps**: what failed or is stale.

## Code

```
sources/cboe.py, sources/treasury.py, sources/fred.py   global daily series
sources/nsdl.py                                          FPI daily report
sources/econ_calendar.py                                 world calendar feed
datalayer/macro.py      sync into macro_series, fpi_daily, econ_calendar
quant/studies.py        the research; results in research_results
outlook/state.py        today's numbers from the store
outlook/signals.py      studies applied to today's state
outlook/setups.py       validated stock setups and the avoid list
outlook/calls.py        log calls, score the previous run
outlook/report.py       markdown and JSON; the Outlook page renders the JSON
outlook/narrative.py    optional AI write-up (llm.outlook_model)
```

Commands: `eqdesk research` (weekly), `eqdesk outlook [--evening|--premarket]
[--gift LEVEL] [--no-sync] [--ai]`. Reports go to `reports/outlook/`; the Outlook
page in the app shows the latest.

## Index options (with a Kite login)

Each run prices the ATM straddle on the nearest three Nifty and Bank Nifty expiries: the market's 1-sd move
to each expiry (straddle / 0.8) and an approximate implied vol (straddle / spot / (0.8 √T)). Every run is
stored (`option_snapshots`), so a percentile for today's implied vol appears after 20 runs, and the
scorecard checks each expiry's implied move against what happened: the honest test of whether options
are rich (inside about 68% of the time if fairly priced).

## Daily routine

`eqdesk schedule install` (macOS) runs it for you:

| When | Job |
|---|---|
| Weekdays 8:40 | pre-market outlook (notification with the call) |
| Weekdays 15:00 | reminder to log in to Kite, only if you haven't (skips holidays) |
| Weekdays 18:15 | `eqdesk daily` (prices, results, filings, announcements, futures, grades, brief), then the evening outlook |
| Saturdays 10:00 | research, event study, source health check (notifies if a source breaks), database backup (newest 4 kept) |

Logs go to `data/logs/`. You still log in once a day (Kite's
TOTP can't be automated); a run on stale prices writes the brief but logs no calls. By hand:

1. Evening, after the close: `eqdesk login` (once a day), then `eqdesk outlook`.
   It syncs prices, global series, flows, the calendar and headlines, scores
   yesterday's calls, and writes the outlook for the next session.
2. Before 9:15: `eqdesk outlook --gift 25430` with GIFT Nifty's level, which
   replaces the model's expected open.
3. Weekly (or after a big backfill): `eqdesk research`.

## AI write-up (optional, costs money)

`eqdesk outlook --ai` asks Claude (`llm.outlook_model`, default Claude Opus 5.6
at high effort) to write the call from the run's own numbers. Every number in
the reply is checked against the computed state; a reply citing anything else is
rejected and the rule-based call stands. Needs `llm.enabled: true` and
credentials (`ant auth login`, or ANTHROPIC_API_KEY in `.env`). Opus 5.6 needs
30-day data retention on the API account. A run costs roughly ₹2-4 at these
sizes (about 10,000 tokens in, 1,000 out).
