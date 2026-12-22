# eqdesk: notes for Claude sessions

Personal Seeking-Alpha-style research tool for Indian markets, for one user,
built in 8 stages (plan and status: docs/ROADMAP.md). Python 3.11+, SQLite,
CLI `eqdesk`.

## Hard rules from the user
- No Seeking Alpha content, ratings or branding: only the user's own build.
- Never scrape NSE's website (or Screener.in). Use Kite Connect, BSE (the
  `bse` library and BSE's JSON API and XBRL filings through its session),
  official downloads the user fetches themselves, FRED.
- Secrets live only in `.env` (git-ignored). Never ask for keys in chat, never
  write them anywhere else. `data/`, `reports/`, `config/watchlist.yaml`,
  `config/macro_events.yaml`, `config/local.yaml` stay out of git.
- Ask before paying for or signing up to anything (data plans, APIs, LLM use).
- LLM features are off by default (`llm.enabled`); numbers and grades always
  come from code, never from the model (the outlook's AI write-up is rejected if
  it cites a number the computed state doesn't contain).

## Conventions
- Canonical stock key: NSE trading symbol (`securities.symbol`).
- Schema: add `src/eqdesk/migrations/000N_<stage>.sql`; never edit one that
  has been merged to main (the user's DB has applied it).
- Sources in `src/eqdesk/sources/`, features in a package per stage
  (`desk/` = stage 1, `datalayer/` = stage 2, `pages/` = stage 3,
  `portfolio/` = stage 4, `quant/` = stage 6, `outlook/` = the daily top-down brief
  (design and research: docs/OUTLOOK.md), `web/` = the browser app).
  Standing design rules: docs/DESIGN_PRINCIPLES.md; feature status:
  docs/FEATURES.md (update it when a feature lands). Clients are passed in so tests
  use fakes (`tests/conftest.py`: FakeKite, FakeBSE; `tests/bse_fixture.py`:
  FakeBseApi; `tests/synth.py`: a synthetic graded market).
- Wrap source pulls in `db.sync_run` or record problems in `gaps`; the brief's
  "Data gaps" section must show what failed. Use `db.mark_fetched` /
  `fetched_since` for per-stock refresh intervals.
- Point in time: anything a backtest reads stores when it became public
  (`known_at`), never earlier than the truth.
- The sandbox can't reach Kite or BSE: test offline with fakes, and say plainly
  what has not been run live.

## Workflow
- Work on a branch per stage (`stage-N-...`), push it, let the user merge.
- Run `.venv/bin/pytest -q` before every commit.
