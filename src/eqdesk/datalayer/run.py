"""Stage 2 steps the CLI and the daily run call. Each records problems in `gaps`."""

from __future__ import annotations

import sqlite3
from datetime import date

from ..config import Config, now_ist
from .. import universe
from . import actions, adjust, bse_results, bse_xbrl, fundamentals, outcomes, prices


def data_symbols(conn: sqlite3.Connection, cfg: Config) -> list[str]:
    lists = tuple(cfg.get("prices.lists", ["watchlist", "holdings"]) or ["watchlist", "holdings"])
    syms = universe.members(conn, lists)
    # stocks you once traded: their splits, bonuses and dividends shape the tax lots
    have = set(syms)
    syms += [r[0] for r in conn.execute("SELECT DISTINCT symbol FROM trades ORDER BY symbol") if r[0] not in have]
    return syms


def step_prices(conn, cfg, kite, gaps, symbols=None, full=False, progress=print, broad: bool | None = None,
                broad_budget: int | None = -1):
    """Indices, then followed stocks, then (broad) the whole NSE market.

    The whole market updates from ~6 batched quote calls after the close; history
    requests for stocks not yet backfilled are capped per run (prices.broad_daily_requests)
    unless broad_budget=None, which backfills everything (`eqdesk backfill`).
    """
    if kite is None:
        gaps["prices"] = "skipped: not logged in to Kite"
        return
    if symbols:
        stats = prices.sync_prices(conn, cfg, kite, list(symbols), full=full, progress=progress)
        print(f"prices: {stats['candles']} candles for {stats['symbols']} symbols in {stats['requests']} requests")
        gaps["prices"] = _problems(stats["problems"])
        return
    idx = list(dict.fromkeys(list(prices.index_price_symbols(cfg).values()) + list(cfg.get("prices.indices") or [])))
    st_idx = prices.sync_prices(conn, cfg, kite, idx, full=full)
    followed = [s for s in data_symbols(conn, cfg) if s not in idx]
    st = prices.sync_prices(conn, cfg, kite, followed, full=full, progress=progress)
    print(f"prices: {st['candles'] + st_idx['candles']} candles for {st['symbols']} stocks and "
          f"{st_idx['symbols']} indices in {st['requests'] + st_idx['requests']} requests")
    problems = {**{k: v for k, v in st_idx["problems"].items()}, **st["problems"]}
    if broad is None:
        broad = bool(cfg.get("prices.broad_lists"))
    if broad:
        n = universe.sync_nse_list(conn)
        have = set(followed) | set(idx)
        allsyms = [s for s in universe.members(conn, tuple(cfg.get("prices.broad_lists") or ["nse_all"])) if s not in have]
        quotes = {}
        try:
            quotes = prices.quote_candles(kite, allsyms)
        except Exception as exc:  # noqa: BLE001
            gaps["prices:quotes"] = f"failed: {exc}"
        budget = int(cfg.get("prices.broad_daily_requests", 900)) if broad_budget == -1 else broad_budget
        sb = prices.sync_prices(conn, cfg, kite, allsyms, quotes=quotes, max_requests=budget, progress=progress)
        msg = (f"whole market: {n} NSE equities; {sb['from_quotes']} updated from quotes, "
               f"{sb['requests']} history requests")
        if sb["deferred"]:
            msg += f", {sb['deferred']} stocks still waiting for their history (continues next run, or run eqdesk backfill)"
        print(msg)
        gaps["prices:market"] = (f"{sb['deferred']} stocks not yet backfilled" if sb["deferred"] else "")
        # failures across thousands of stocks: report the count, not each one
        if sb["problems"]:
            problems["(whole market)"] = f"{len(sb['problems'])} stocks failed, e.g. " + ", ".join(list(sb["problems"])[:5])
        top = int(cfg.get("universe.liquid_top", 500))
        chosen = universe.build_liquid_list(conn, top=top, list_name=f"liquid{top}")
        if chosen:
            print(f"liquid{top}: top {len(chosen)} stocks by median traded value, from Kite candles")
    gaps["prices"] = _problems(problems)


def step_actions(conn, cfg, bse, codes, gaps):
    if bse is None:
        gaps["corporate_actions"] = "skipped: BSE client unavailable"
        return
    since = date.fromisoformat(str(cfg.get("corporate_actions.history_start", "2010-01-01")))
    stats = actions.sync_actions(conn, bse, codes, since, now_ist().date(),
                                 refresh_days=int(cfg.get("corporate_actions.refresh_days", 7)))
    print(f"corporate actions: {stats['actions']} new from {stats['symbols']} stocks ({stats['skipped']} fresh)")
    gaps["corporate_actions"] = _problems(stats["problems"])


def make_sources(cfg: Config, bse) -> list:
    out = []
    for name in cfg.get("fundamentals.sources", ["bse_snapshot"]) or []:
        if name == "bse_snapshot":
            if bse is not None:
                out.append(fundamentals.BseSnapshotSource(bse))
        else:
            raise ValueError(f"unknown fundamentals source {name!r} in settings")
    return out


def step_fundamentals(conn, cfg, bse, codes, gaps):
    fundamentals.ensure_ranks(conn, cfg.get("fundamentals.source_ranks"))
    sources = make_sources(cfg, bse)
    if not sources:
        gaps["fundamentals"] = "skipped: no usable source (BSE client unavailable?)"
        return
    for src in sources:
        stats = fundamentals.sync_source(conn, src, codes, int(cfg.get("fundamentals.refresh_days", 7)))
        print(f"fundamentals[{src.name}]: {stats['rows']} values from {stats['symbols']} stocks ({stats['skipped']} fresh)")
        gaps[f"fundamentals:{src.name}"] = _problems(stats["problems"])
    fundamentals.tighten_known_at(conn)


def step_results(conn, cfg, bse, codes, gaps, progress=print):
    """Full results history, company profile, shareholding and peers from BSE's API."""
    if bse is None:
        gaps["results_history"] = "skipped: BSE client unavailable"
        return
    from ..sources import bse_api

    fundamentals.ensure_ranks(conn, cfg.get("fundamentals.source_ranks"))
    api = bse_api.BseApi(bse, pause=float(cfg.get("fundamentals.bse_pause_seconds", 0.35)))
    stats = bse_results.sync_all(conn, api, codes, years=int(cfg.get("fundamentals.history_years", 6)),
                                 stale_days=float(cfg.get("fundamentals.results_refresh_days", 1)), progress=progress)
    print(f"results history: {stats['periods']} periods for {stats['symbols']} stocks ({stats['skipped']} fresh)")
    gaps["results_history"] = _problems(stats["problems"])
    # balance sheet and cash flow (integrated XBRL filings, Mar 2025 on)
    xs = bse_xbrl.sync_all(conn, api, codes, stale_days=float(cfg.get("fundamentals.xbrl_refresh_days", 7)),
                           progress=progress)
    print(f"balance sheets and cash flow: {xs['files']} new filings for {xs['stocks']} stocks")
    gaps["balance_sheets"] = (f"{len(xs['failed'])} stocks failed, e.g. {xs['failed'][0][0]}: {xs['failed'][0][1]}"
                              if xs["failed"] else "")
    fundamentals.tighten_known_at(conn)


def step_grades(conn, cfg, gaps):
    from ..quant import grades

    try:
        out = grades.run(conn, cfg)
    except Exception as exc:  # noqa: BLE001
        gaps["grades"] = f"failed: {type(exc).__name__}: {exc}"
        return
    print(f"grades: {out['graded']} of {out['symbols']} stocks graded as of {out['as_of']}")
    if out["symbols"] < 50:
        gaps["grades"] = (f"only {out['symbols']} stocks in the graded universe: grades are relative to them. "
                          "Import the Nifty 500 list (eqdesk universe import nifty500 FILE) and run "
                          "eqdesk sync results --list nifty500 for sector-relative grades.")
    else:
        gaps["grades"] = ""


def step_adjust(conn, cfg, gaps):
    counts = adjust.check_all(conn)
    if counts:
        print(f"split/bonus checks: {counts}")
    if counts.get("unclear"):
        gaps["price_adjustment"] = (f"{counts['unclear']} split/bonus events unclear "
                                    "(see `SELECT * FROM price_adjustments WHERE status='unclear'`)")


def step_outcomes(conn, cfg, gaps):
    n = outcomes.compute(conn, cfg)
    if n:
        print(f"event outcomes: {n} updated")


def _problems(problems: dict[str, str]) -> str:
    if not problems:
        return "ok"
    items = sorted(problems.items())
    head = "; ".join(f"{k}: {v}" for k, v in items[:5])
    more = f" (+{len(items) - 5} more)" if len(items) > 5 else ""
    return f"{len(items)} failed: {head}{more}"
