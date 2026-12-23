"""Command line: `eqdesk <command>`. Run `eqdesk --help` for the list."""

from __future__ import annotations

import argparse
import re
import logging
import shutil
import sys
from pathlib import Path
from datetime import date, timedelta

from . import db, universe
from .config import Config, load_config, now_ist
from .desk import brief as brief_mod
from .desk import calendar as cal
from .desk import filings as fil
from .desk import implied_move as im
from .desk import news
from .datalayer import fundamentals as fund
from .datalayer import outcomes as outc
from .datalayer import run as data_run
from .datalayer import universe_import
from .portfolio import snapshot
from .sources import bse as bse_src
from .sources import kite as kite_src

KITE_EXCHANGES = ("NSE", "BSE", "NFO", "BFO", "MCX", "CDS")


# ---------------------------------------------------------------- steps (each returns a status string)


def _kite_or_reason(cfg: Config):
    try:
        return kite_src.client(cfg), None
    except kite_src.KiteNotReady as exc:
        return None, str(exc)


def step_universe(conn, cfg, kite, gaps, force_instruments=False):
    universe.sync_watchlist(conn, cfg)
    if kite is not None:
        if force_instruments or kite_src.instruments_synced_on(conn) != now_ist().date().isoformat():
            try:
                n = kite_src.sync_instruments(conn, kite, KITE_EXCHANGES)
                print(f"instruments: {n} rows")
                gaps["kite_instruments"] = "ok"
            except Exception as exc:
                gaps["kite_instruments"] = f"failed: {exc}"
        try:
            raw = kite_src.holdings(kite)
            hs = universe.sync_holdings(conn, raw)
            on = snapshot.session_date(conn, benchmark=str(cfg.get("portfolio.benchmark", "NIFTY 50")))
            tot = snapshot.store_holdings(conn, raw, on)
            print(f"holdings: {len(hs)} stocks, value {tot['market_value']:,.0f} ({on} session)")
            gaps["kite_holdings"] = "ok"
        except Exception as exc:
            gaps["kite_holdings"] = f"failed: {exc} (using last known holdings)"


def step_codes(conn, bse, gaps, symbols: list[str] | None = None) -> dict:
    syms = symbols if symbols is not None else universe.members(conn)
    lookup = (lambda s: bse.getScripCode(s)) if bse is not None else None
    codes = universe.resolve_codes(conn, syms, lookup)
    missing = sorted(s for s, c in codes.items() if not c)
    if missing:
        shown = ", ".join(missing[:10]) + (f" (+{len(missing) - 10} more)" if len(missing) > 10 else "")
        gaps["bse_codes"] = "no BSE scrip code for " + shown + " (add bse_code in watchlist.yaml)"
    return codes


def step_filings(conn, cfg, bse, codes, gaps):
    if bse is None:
        gaps["filings"] = "skipped: BSE client unavailable"
        return
    try:
        counts = fil.sync_filings(conn, cfg, bse, codes)
        print(f"filings: {sum(counts.values())} new")
        gaps["filings"] = "ok"
    except Exception as exc:
        gaps["filings"] = f"failed: {exc}"
    fil.tag_with_rules(conn)


def market_symbols(conn) -> list[str]:
    """Every listed stock: the whole NSE list, plus anything already in the store."""
    return universe.members(conn, ("nse_all", "liquid500", "nifty500", "watchlist", "holdings"))


def step_market_filings(conn, cfg, bse, gaps, since=None, quiet=False):
    """Whole-market BSE announcements: the last few days, or a backfill from `since`."""
    if bse is None:
        gaps["market_filings"] = "skipped: BSE client unavailable"
        return
    step_codes(conn, None, gaps, market_symbols(conn))       # BSE codes from Kite's BSE list (no extra calls)
    today = now_ist().date()
    start = since or today - timedelta(days=3)
    st = fil.sync_market(conn, bse, start, today, progress=(lambda m: None) if quiet else print)
    print(f"market announcements: {st['new']} new over {st['days']} days ({st['mapped']} matched to NSE symbols)")
    gaps["market_filings"] = (f"{len(st['failed'])} days failed, e.g. {st['failed'][0][0]}: {st['failed'][0][1]}"
                              if st["failed"] else "ok")


def step_futures(conn, cfg, kite, gaps):
    if kite is None:
        gaps["futures"] = "skipped: Kite not logged in"
        return
    from .datalayer import futures

    st = futures.sync_continuous(conn, cfg, kite)
    print(f"futures series: {st['series']} series, {st['candles']} candles")
    gaps["futures"] = "; ".join(f"{k}: {v}" for k, v in st["problems"].items()) or "ok"


def step_llm_tag(conn, cfg, gaps, client):
    if client is None:
        return
    try:
        since = now_ist() - timedelta(days=7)
        n = fil.tag_with_llm(conn, cfg, client, since=since)
        print(f"llm tagged: {n}")
        gaps["llm_tagging"] = "ok"
    except Exception as exc:
        gaps["llm_tagging"] = f"failed: {exc} (rule tags used)"


def step_implied(conn, cfg, kite, gaps):
    if not cfg.get("implied_move.enabled", True):
        return
    if kite is None:
        gaps["implied_move"] = "skipped: not logged in to Kite"
        return
    today = now_ist().date()
    events = cal.upcoming(conn, today, today + timedelta(days=int(cfg.get("calendar.brief_days", 7))),
                          universe.members(conn))
    try:
        snaps = im.capture(conn, cfg, kite, events)
        print(f"implied moves: {len(snaps)} snapshots")
        gaps["implied_move"] = "ok"
    except Exception as exc:
        gaps["implied_move"] = f"failed: {exc}"


def _llm_client(cfg, gaps):
    if not cfg.get("llm.enabled", False):
        return None
    from .llm import LLMUnavailable, make_client

    try:
        return make_client(cfg)
    except LLMUnavailable as exc:
        gaps["llm"] = str(exc)
        return None


def _bse_client(cfg, gaps):
    try:
        return bse_src.open_client(cfg.data_dir / "bse")
    except Exception as exc:
        gaps["bse"] = f"unavailable: {exc}"
        return None


# ---------------------------------------------------------------- commands


def cmd_init(cfg: Config, args) -> int:
    for src, dst in (("watchlist.example.yaml", "watchlist.yaml"), ("macro_events.example.yaml", "macro_events.yaml")):
        s, d = cfg.root / "config" / src, cfg.root / "config" / dst
        if not d.exists():
            shutil.copy(s, d)
            print(f"created config/{dst}")
    env = cfg.root / ".env"
    if not env.exists():
        shutil.copy(cfg.root / ".env.example", env)
        env.chmod(0o600)
        print("created .env (fill in your Kite keys; git ignores it)")
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    conn = db.connect(cfg.db_path)
    print(f"database ready at {cfg.db_path} (schema v{conn.execute('PRAGMA user_version').fetchone()[0]})")
    return 0


def cmd_login(cfg: Config, args) -> int:
    try:
        user = kite_src.login(cfg, open_browser=not args.no_browser)
    except kite_src.KiteNotReady as exc:
        print(f"login failed: {exc}", file=sys.stderr)
        return 1
    print(f"Logged in to Kite as {user}. Session valid until 6 AM IST tomorrow.")
    return 0


def cmd_status(cfg: Config, args) -> int:
    conn = db.connect(cfg.db_path)
    print(f"root: {cfg.root}")
    print(f"secrets present: {cfg.secrets!r}")
    s = kite_src.load_session(cfg)
    print(f"kite session: {'valid until ' + s['expires_at'] if s else 'none (run eqdesk login)'}")
    print(f"llm: {'on, ' + cfg.get('llm.model') if cfg.get('llm.enabled') else 'off'}")
    print(f"universe: {len(universe.members(conn))} stocks")
    print(f"instruments synced on: {kite_src.instruments_synced_on(conn) or 'never'}")
    for name in [r[0] for r in conn.execute("SELECT DISTINCT list FROM universe_members ORDER BY list")]:
        print(f"  list {name}: {len(universe.members(conn, (name,)))}")
    p = conn.execute("SELECT COUNT(DISTINCT symbol), COUNT(*), MAX(date) FROM prices_daily").fetchone()
    print(f"prices: {p[0]} symbols, {p[1]:,} candles, latest {p[2] or 'none'}")
    f = conn.execute("SELECT COUNT(DISTINCT symbol), COUNT(*) FROM fundamentals").fetchone()
    print(f"fundamentals: {f[1]:,} values for {f[0]} stocks")
    a = conn.execute("SELECT COUNT(*) FROM corporate_actions").fetchone()[0]
    o = conn.execute("SELECT COUNT(*) FROM event_outcomes").fetchone()[0]
    print(f"corporate actions: {a:,}; event outcomes: {o}")
    for r in conn.execute("SELECT source, MAX(started_at) AS at, ok, message FROM sync_log GROUP BY source ORDER BY source"):
        print(f"  {r['source']:<24} {r['at'][:16]}  {'ok' if r['ok'] else 'FAILED'}  {r['message'] or ''}")
    return 0


def cmd_sync(cfg: Config, args) -> int:
    conn = db.connect(cfg.db_path)
    gaps: dict[str, str] = {}
    kite, why = _kite_or_reason(cfg)
    if why:
        gaps["kite"] = why
    what = args.what
    if what in ("all", "universe", "instruments", "filings", "calendar", "prices", "actions", "fundamentals",
                "announcements", "futures"):
        step_universe(conn, cfg, kite, gaps, force_instruments=(what == "instruments"))
    bse = (_bse_client(cfg, gaps) if what in ("all", "filings", "calendar", "actions", "fundamentals", "results",
                                              "announcements") else None)
    codes = step_codes(conn, bse, gaps) if what in ("all", "filings", "calendar") else {}
    if what in ("all", "actions", "fundamentals"):
        data_codes = step_codes(conn, bse, gaps, data_run.data_symbols(conn, cfg))
    if what in ("all", "prices"):
        data_run.step_prices(conn, cfg, kite, gaps, symbols=args.symbols or None, full=args.full)
    if what in ("all", "actions"):
        data_run.step_actions(conn, cfg, bse, data_codes, gaps)
    if what in ("all", "prices", "actions"):
        data_run.step_adjust(conn, cfg, gaps)
    if what in ("all", "fundamentals"):
        data_run.step_fundamentals(conn, cfg, bse, data_codes, gaps)
    if what in ("all", "results"):
        syms = (universe.members(conn, tuple(args.list)) if args.list else data_run.data_symbols(conn, cfg))
        if args.list:
            print(f"results history for {len(syms)} stocks in {', '.join(args.list)}: about "
                  f"{len(syms) * 2 * 5 * int(cfg.get('fundamentals.history_years', 6)) * 0.4 / 60:.0f} minutes the first time")
        data_run.step_results(conn, cfg, bse, step_codes(conn, bse, gaps, syms), gaps)
    if what in ("all", "calendar"):
        gaps.update({f"calendar:{k}": v for k, v in cal.sync_calendar(conn, cfg, bse=bse).items()})
    if what in ("all", "filings"):
        step_filings(conn, cfg, bse, codes, gaps)
    if what in ("all", "announcements"):
        since = (date.fromisoformat(args.since) if args.since else
                 date.fromisoformat(str(cfg.get("filings.market_history_start", "2021-01-01")))
                 if what == "announcements" else None)
        step_market_filings(conn, cfg, bse, gaps, since=since)
    if what in ("all", "futures"):
        step_futures(conn, cfg, kite, gaps)
    if what in ("all", "macro"):
        from .datalayer import macro as macro_data

        gaps.update(macro_data.sync_all(conn, cfg, force=getattr(args, "full", False)))
    if what in ("all", "news"):
        gaps.update({f"news:{k}": v for k, v in news.sync_news(conn, cfg, market_symbols(conn)).items()})
    _print_gaps(gaps)
    return 0


def cmd_tag(cfg: Config, args) -> int:
    conn = db.connect(cfg.db_path)
    print(f"rule-tagged: {fil.tag_with_rules(conn)}")
    if args.llm:
        gaps: dict[str, str] = {}
        step_llm_tag(conn, cfg, gaps, _llm_client(cfg, gaps))
        _print_gaps(gaps)
    return 0


def cmd_implied(cfg: Config, args) -> int:
    conn = db.connect(cfg.db_path)
    gaps: dict[str, str] = {}
    kite, why = _kite_or_reason(cfg)
    if why:
        gaps["kite"] = why
    step_implied(conn, cfg, kite, gaps)
    today = now_ist().date()
    for e in cal.upcoming(conn, today, today + timedelta(days=int(cfg.get("calendar.brief_days", 7))), universe.members(conn)):
        for s in im.latest_for_event(conn, e["id"]):
            print(f"{e['event_date']}  {e['title'][:40]:<40} {s['underlying']:<10} ±{s['move_pct']:.2f}%  "
                  f"exp {s['expiry']}  ({s['days_to_expiry']:.1f}d, {s['price_basis']})")
    _print_gaps(gaps)
    return 0


def cmd_calendar(cfg: Config, args) -> int:
    conn = db.connect(cfg.db_path)
    today = now_ist().date()
    rows = cal.upcoming(conn, today, today + timedelta(days=args.days), universe.members(conn),
                        include_all_results=args.all)
    for e in rows:
        est = " (est.)" if e["estimated"] else ""
        print(f"{e['event_date']} {e['event_time'] or '     '}  {cal.KIND_LABEL.get(e['kind'], e['kind']):<11} {e['title']}{est}")
    if not rows:
        print("No events. Run `eqdesk sync calendar` first.")
    return 0


def cmd_brief(cfg: Config, args) -> int:
    conn = db.connect(cfg.db_path)
    gaps: dict[str, str] = {}
    text = _render_brief(conn, cfg, gaps, use_llm=not args.no_llm)
    path = brief_mod.write(cfg, text)
    print(f"brief written to {path}")
    return 0


def _render_brief(conn, cfg, gaps, use_llm=True, client=None):
    overview = None
    if use_llm and cfg.get("llm.enabled") and cfg.get("llm.overview_in_brief", True):
        client = client or _llm_client(cfg, gaps)
        if client is not None:
            try:
                overview = brief_mod.llm_overview(conn, cfg, client)
            except Exception as exc:
                gaps["llm_overview"] = f"failed: {exc}"
    return brief_mod.build(conn, cfg, gaps=gaps, overview=overview)


def cmd_daily(cfg: Config, args) -> int:
    """Everything, in order: universe, calendar, filings, tagging, news, implied moves, brief."""
    conn = db.connect(cfg.db_path)
    gaps: dict[str, str] = {}
    kite, why = _kite_or_reason(cfg)
    if why:
        gaps["kite"] = why
    step_universe(conn, cfg, kite, gaps)
    bse = _bse_client(cfg, gaps)
    codes = step_codes(conn, bse, gaps)
    gaps.update({f"calendar:{k}": v for k, v in cal.sync_calendar(conn, cfg, bse=bse).items()})
    step_filings(conn, cfg, bse, codes, gaps)
    step_market_filings(conn, cfg, bse, gaps, quiet=True)
    client = _llm_client(cfg, gaps)
    step_llm_tag(conn, cfg, gaps, client)
    gaps.update({f"news:{k}": v for k, v in news.sync_news(conn, cfg, market_symbols(conn)).items()})
    step_implied(conn, cfg, kite, gaps)
    # stage 2: incremental prices, weekly-refreshed actions and fundamentals, event outcomes
    data_run.step_prices(conn, cfg, kite, gaps)
    step_futures(conn, cfg, kite, gaps)
    data_codes = step_codes(conn, bse, gaps, data_run.data_symbols(conn, cfg))
    data_run.step_actions(conn, cfg, bse, data_codes, gaps)
    data_run.step_fundamentals(conn, cfg, bse, data_codes, gaps)
    data_run.step_results(conn, cfg, bse, data_codes, gaps)
    data_run.step_adjust(conn, cfg, gaps)
    data_run.step_outcomes(conn, cfg, gaps)
    try:   # event study: measure new filings (the report is rewritten by `eqdesk study`)
        from .quant import events as ev

        ev.compute(conn, progress=lambda m: None)
    except Exception as exc:  # noqa: BLE001
        gaps["event_study"] = f"failed: {exc}"
    data_run.step_grades(conn, cfg, gaps)
    step_pages(conn, cfg, gaps)
    step_portfolio(conn, cfg, kite, gaps)
    text = _render_brief(conn, cfg, gaps, use_llm=True, client=client)
    path = brief_mod.write(cfg, text)
    _print_gaps(gaps)
    print(f"brief written to {path}")
    return 0


def cmd_usage(cfg: Config, args) -> int:
    conn = db.connect(cfg.db_path)
    rows = conn.execute(
        """SELECT substr(at,1,7) AS month, model, job, COUNT(*) n, SUM(input_tokens) i, SUM(output_tokens) o
           FROM llm_usage GROUP BY month, model, job ORDER BY month DESC"""
    ).fetchall()
    if not rows:
        print("No LLM calls recorded.")
    for r in rows:
        print(f"{r['month']}  {r['model']:<20} {r['job']:<16} {r['n']:>5} calls  {r['i'] or 0:>10,} in  {r['o'] or 0:>9,} out")
    return 0


def cmd_universe(cfg: Config, args) -> int:
    conn = db.connect(cfg.db_path)
    if args.action == "import":
        from datetime import date as _date

        as_of = _date.fromisoformat(args.as_of) if args.as_of else now_ist().date()
        res = universe_import.import_constituents(conn, args.list, Path(args.file), as_of)
        print(f"{args.list}: {res['members']} members as of {as_of} ({res['added']} added, {res['removed']} removed)")
        return 0
    lists = [args.list] if args.list else [r[0] for r in conn.execute("SELECT DISTINCT list FROM universe_members")]
    for name in lists:
        syms = universe.members(conn, (name,))
        print(f"{name}: {len(syms)}")
        if args.list:
            print("  " + " ".join(syms))
    return 0


def cmd_import(cfg: Config, args) -> int:
    conn = db.connect(cfg.db_path)
    fund.ensure_ranks(conn, cfg.get("fundamentals.source_ranks"))
    n = fund.import_csv(conn, Path(args.file), source=args.source)
    fund.tighten_known_at(conn)
    print(f"imported {n} values as source {args.source!r}")
    return 0


def cmd_fundamentals(cfg: Config, args) -> int:
    conn = db.connect(cfg.db_path)
    sym = args.symbol.upper()
    shown = False
    for metric in fund.METRICS:
        rows = fund.latest(conn, sym, metric, args.period)
        if rows:
            shown = True
            vals = "  ".join(f"{r['period_end'][:7]}: {r['value'] if r['value'] is not None else '-'}" for r in rows)
            print(f"{metric:<18} {vals}   [{rows[0]['source']}]")
    if not shown:
        print(f"No {args.period} fundamentals for {sym}. Run `eqdesk sync fundamentals`.")
    return 0


def cmd_backfill(cfg: Config, args) -> int:
    """One-off, resumable: whole-market price history from Kite, then results history from BSE for the
    liquid list, corporate actions, split adjustment and grades. Safe to stop and rerun."""
    conn = db.connect(cfg.db_path)
    gaps: dict[str, str] = {}
    kite, why = _kite_or_reason(cfg)
    if why:
        print(f"Needs a Kite login first: {why}. Run `eqdesk login`.")
        return 1
    step_universe(conn, cfg, kite, gaps)
    print("1/4 prices: every NSE equity from 2010 (about an hour the first time; resumes where it stopped)")
    data_run.step_prices(conn, cfg, kite, gaps, broad=True, broad_budget=None)
    if args.prices_only:
        _print_gaps(gaps)
        return 0
    top = int(cfg.get("universe.liquid_top", 500))
    syms = list(dict.fromkeys(universe.members(conn, (f"liquid{top}",)) + data_run.data_symbols(conn, cfg)))
    bse = _bse_client(cfg, gaps)
    codes = step_codes(conn, bse, gaps, syms)
    print(f"2/4 corporate actions for {len(syms)} stocks (splits and bonuses, for adjusted prices)")
    data_run.step_actions(conn, cfg, bse, codes, gaps)
    data_run.step_adjust(conn, cfg, gaps)
    if not args.skip_results:
        years = int(cfg.get("fundamentals.history_years", 6))
        print(f"3/4 results history from BSE for {len(syms)} stocks, {years} years, standalone and consolidated: "
              f"up to {len(syms) * years * 10 * 0.4 / 3600:.1f} hours the first time (resumes where it stopped)")
        data_run.step_results(conn, cfg, bse, codes, gaps)
    print("4/4 grades")
    data_run.step_grades(conn, cfg, gaps)
    _print_gaps(gaps)
    return 0


def cmd_outlook(cfg: Config, args) -> int:
    """The top-down brief: sync the fast sources (and prices with Kite), score past calls, write the outlook."""
    from .outlook import run as outlook_run

    conn = db.connect(cfg.db_path)
    gaps: dict[str, str] = {}
    kite = None
    if not args.no_sync:
        kite, why = _kite_or_reason(cfg)
        if why:
            gaps["kite"] = why + " (prices and the option chain are as last stored)"
        else:
            step_universe(conn, cfg, kite, gaps)
            data_run.step_prices(conn, cfg, kite, gaps)
            data_run.step_adjust(conn, cfg, gaps)
            step_futures(conn, cfg, kite, gaps)
    kind = "evening" if args.evening else "premarket" if args.premarket else None
    gift = args.gift
    if gift is None and kind != "evening" and not args.notify and sys.stdin.isatty():
        # by hand before the open: GIFT Nifty carries more than any model, so ask for it
        ans = input("GIFT Nifty level now (Enter to skip): ").strip().replace(",", "")
        try:
            gift = float(ans) if ans else None
        except ValueError:
            print("not a number; using the model")
    path, st, md = outlook_run.run(conn, cfg, kind=kind, gift=gift, sync=not args.no_sync, kite=kite,
                                   symbols_for_news=market_symbols(conn), narrative=args.ai, gaps=gaps)
    print(md)
    print(f"written to {path}")
    if args.notify:
        from . import schedule
        from .outlook import report as rep

        fr = st.get("fresh", {})
        if fr.get("sessions_missing"):
            msg = f"Data is {fr['sessions_missing']} session(s) old: log in to Kite (eqdesk login) and run again."
        else:
            first = rep.the_call(st)
            msg = re.sub(r"\*\*", "", first[0]) if first else "Outlook written."
        schedule.notify(f"eqdesk outlook for {st['session']}", msg)
    return 0


def cmd_schedule(cfg: Config, args) -> int:
    from . import schedule

    if args.action == "install":
        for p in schedule.install(cfg):
            print(f"installed {p}")
    elif args.action == "remove":
        for p in schedule.remove(cfg):
            print(f"removed {p}")
    print(schedule.show(cfg))
    return 0


def cmd_research(cfg: Config, args) -> int:
    """Recompute the outlook's studies from the store; write reports/research.md."""
    from .quant import studies

    conn = db.connect(cfg.db_path)
    res = studies.run(conn, cfg, setups=not args.quick)
    if "note" in res:
        print(res["note"])
        return 1
    span = conn.execute("SELECT MIN(sample_from), MAX(sample_to) FROM research_results").fetchone()
    md = studies.to_markdown(res, tuple(span))
    out = cfg.reports_dir / "research.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(md, encoding="utf-8")
    print(md)
    print(f"written to {out}")
    return 0


def cmd_study(cfg: Config, args) -> int:
    """Event study over every stored filing: measure new ones, then write reports/event_study.md."""
    from .quant import events as ev

    conn = db.connect(cfg.db_path)
    st = ev.compute(conn)
    print(f"event study: measured {st['filings']} filings across {st['stocks']} stocks")
    md = ev.to_markdown(ev.summary(conn, args.since), ev.results_by_growth(conn, args.since), args.since)
    out = cfg.reports_dir / "event_study.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(md, encoding="utf-8")
    print(md)
    print(f"written to {out}")
    return 0


def cmd_grades(cfg: Config, args) -> int:
    from .quant import backtest, grades

    conn = db.connect(cfg.db_path)
    if args.backtest:
        lists = args.list or list(cfg.get("grades.lists", ["liquid500", "nifty500", "watchlist", "holdings"]))
        syms = grades.universe_for(conn, lists)
        end = date.fromisoformat(args.end) if args.end else now_ist().date()
        start = date.fromisoformat(args.start) if args.start else end.replace(year=end.year - 3)
        print(f"backtesting {len(syms)} stocks, {start} to {end} ...")
        r = backtest.run(conn, syms, start, end, int(cfg.get("grades.min_peers", 8)), progress=print)
        md = backtest.to_markdown(r)
        out = cfg.reports_dir / "grades_backtest.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(md, encoding="utf-8")
        print(md)
        print(f"written to {out}")
        return 0
    gaps: dict[str, str] = {}
    data_run.step_grades(conn, cfg, gaps)
    as_of, table = grades.latest_table(conn)
    rows = sorted(table.items(), key=lambda kv: -(kv[1].get("composite")["score"] or -1) if kv[1].get("composite") else 1)
    print(f"{'stock':<14}" + "".join(f"{f[:6]:>8}" for f in grades.FACTOR_ORDER) + f"{'overall':>9}  peers")
    for sym, facs in rows[: args.top]:
        cells = "".join(f"{(facs[f]['grade'] or '-') if f in facs else '-':>8}" for f in grades.FACTOR_ORDER)
        c = facs.get("composite")
        print(f"{sym:<14}{cells}{(c['grade'] or '-') if c else '-':>9}  {c['peer_group'] if c else ''} ({c['n_peers'] if c else 0})")
    _print_gaps(gaps)
    return 0


def cmd_outcomes(cfg: Config, args) -> int:
    conn = db.connect(cfg.db_path)
    outc.compute(conn, cfg)
    rows = conn.execute("SELECT * FROM event_outcomes ORDER BY event_date DESC LIMIT ?", (args.limit,)).fetchall()
    if not rows:
        print("No outcomes yet: they need an implied-move snapshot before the event and prices after it.")
    for r in rows:
        imp = f"±{r['implied_pct']:.2f}%" if r["implied_pct"] is not None else "n/a"
        d1 = f"{r['move_1d_pct']:+.2f}%" if r["move_1d_pct"] is not None else "n/a"
        dx = f"{r['move_to_expiry_pct']:+.2f}%" if r["move_to_expiry_pct"] is not None else "n/a"
        print(f"{r['event_date']}  {r['event_kind']:<11} {r['underlying']:<10} implied {imp:<8} 1-day {d1:<8} to expiry {dx}")
    return 0


def step_pages(conn, cfg, gaps, symbols=None):
    from .pages import stock

    syms = symbols or universe.members(conn)
    for sym in syms:
        try:
            md, svg = stock.build(conn, cfg, sym)
            stock.write(cfg, sym, md, svg)
        except Exception as exc:
            gaps[f"page:{sym}"] = f"failed: {type(exc).__name__}: {exc}"
    if not symbols:
        stock.write_index(cfg, conn, syms)
    print(f"stock pages: {len(syms)} written to {cfg.reports_dir / 'stocks'}")


def cmd_pages(cfg: Config, args) -> int:
    conn = db.connect(cfg.db_path)
    gaps: dict[str, str] = {}
    syms = [s.upper() for s in args.symbols] if args.symbols else None
    step_pages(conn, cfg, gaps, syms)
    _print_gaps(gaps)
    return 0


def step_portfolio(conn, cfg, kite, gaps):
    from .pages import portfolio as page

    if kite is not None:
        on = snapshot.session_date(conn, benchmark=str(cfg.get("portfolio.benchmark", "NIFTY 50")))
        snapshot.capture_extras(conn, kite, on, gaps)
    try:
        md, charts = page.build(conn, cfg)
        path = page.write(cfg, md, charts)
        print(f"portfolio page: {path}")
    except Exception as exc:
        gaps["portfolio_page"] = f"failed: {type(exc).__name__}: {exc}"


def cmd_portfolio(cfg: Config, args) -> int:
    from .pages import portfolio as page

    conn = db.connect(cfg.db_path)
    gaps: dict[str, str] = {}
    kite = None
    if not args.no_sync:
        kite, why = _kite_or_reason(cfg)
        if why:
            gaps["kite"] = why + " (page built from the last snapshot)"
        else:
            step_universe(conn, cfg, kite, gaps)
    step_portfolio(conn, cfg, kite, gaps)
    g = page.gather(conn, cfg)
    if g["holdings"]:
        print(f"value {page.inr(g['value'])}, invested {page.inr(g['cost'])}, day {page.inr(g['day_change'])}")
    if g.get("xirr") is not None:
        m = g.get("mirror") or {}
        bench = f", {g['benchmark']} on the same flows {m['xirr'] * 100:+.1f}%" if m.get("xirr") is not None else ""
        print(f"XIRR {g['xirr'] * 100:+.1f}% a year (price only){bench}")
    if g.get("fy_now"):
        f = g["fy_now"]
        print(f"{f.label}: short-term {page.inr(f.stcg)}, long-term {page.inr(f.ltcg)}, "
              f"exemption left {page.inr(g['estimate']['exemption_left'])}")
    _print_gaps(gaps)
    return 0


def cmd_import_tradebook(cfg: Config, args) -> int:
    from .pages import portfolio as page
    from .portfolio import trades

    conn = db.connect(cfg.db_path)
    source = "manual" if args.manual else "console_tradebook"
    rc = 0
    for f in args.files:
        try:
            st = trades.import_file(conn, Path(f), source=source)
        except (OSError, ValueError) as exc:
            print(f"{f}: not imported: {exc}", file=sys.stderr)
            rc = 1
            continue
        span = f" from {st['first']} to {st['last']}" if st["first"] else ""
        print(f"{f}: {st['added']} trades added, {st['duplicates']} already stored{span}"
              + (f", {st['skipped_segment']} non-equity rows skipped" if st["skipped_segment"] else "")
              + (f", {st['bad']} unreadable rows" if st["bad"] else ""))
        for e in st["errors"]:
            print(f"  {e}")
    cov = trades.coverage(conn)
    if cov:
        print(f"stored: {cov['trades']} trades in {cov['symbols']} stocks, {cov['first']} to {cov['last']}")
        g = page.gather(conn, cfg)
        for r in g.get("reconcile", []):
            print(f"  differs from Kite: {r['symbol']} lots {r['lots']:g}, Kite {r['kite']:g}")
        for n in g["book"].notes[:10]:
            print(f"  note: {n}")
    return rc


def cmd_serve(cfg: Config, args) -> int:
    from . import web

    web.serve(cfg, port=args.port, open_browser=not args.no_browser)
    return 0


def cmd_doctor(cfg: Config, args) -> int:
    from . import doctor

    gaps: dict[str, str] = {}
    kite, _ = _kite_or_reason(cfg)
    bse = _bse_client(cfg, gaps)
    results = doctor.Doctor(cfg, kite=kite, bse=bse).run()
    for r in results:
        print(f"{r.status:<5} {r.name}: {r.detail}")
    text = doctor.report(results)
    cfg.reports_dir.mkdir(parents=True, exist_ok=True)
    path = cfg.reports_dir / "doctor.md"
    path.write_text(text, encoding="utf-8")
    print(f"\nreport written to {path} (no keys or tokens in it; safe to share)")
    fails = [r for r in results if r.status == "FAIL" and not r.name.startswith("kite:")]
    if getattr(args, "notify", False) and fails:
        from . import schedule

        schedule.notify("eqdesk: a data source is failing",
                        f"{len(fails)} check(s) failed, e.g. {fails[0].name}. See reports/doctor.md.")
    return 1 if any(r.status == "FAIL" for r in results) else 0


def cmd_remind(cfg: Config, args) -> int:
    """Notify if there is no Kite session today (the one daily step that needs you)."""
    from . import schedule, sessions

    if not sessions.is_session(now_ist().date(), sessions.holidays(db.connect(cfg.db_path), cfg)):
        print("market holiday or weekend; nothing to do")
        return 0
    if kite_src.load_session(cfg):
        print("Kite session valid; nothing to do")
        return 0
    msg = "Log in to Kite (eqdesk login) before 18:15 so tonight's run has today's prices."
    print(msg)
    schedule.notify("eqdesk: Kite login needed", msg)
    return 0


def cmd_backup(cfg: Config, args) -> int:
    """A consistent copy of the database (SQLite's online backup), keeping the newest `keep`; trims big logs."""
    import sqlite3 as _sq

    dest_dir = cfg.data_dir / "backups"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"eqdesk-{now_ist():%Y%m%d-%H%M%S}.db"
    src = _sq.connect(cfg.db_path)
    out = _sq.connect(dest)
    with out:
        src.backup(out)
    out.close()
    src.close()
    olds = sorted(dest_dir.glob("eqdesk-*.db"))
    for p in olds[:-args.keep]:
        p.unlink()
    for log in (cfg.data_dir / "logs").glob("*.log") if (cfg.data_dir / "logs").exists() else []:
        if log.stat().st_size > 5_000_000:           # keep the last ~1 MB of a log past 5 MB
            tail = log.read_bytes()[-1_000_000:]
            log.write_bytes(tail)
    print(f"backup written to {dest} ({dest.stat().st_size / 1e6:.0f} MB); keeping the newest {args.keep}")
    return 0


def _print_gaps(gaps: dict[str, str]) -> None:
    bad = {k: v for k, v in gaps.items() if v != "ok"}
    for k, v in sorted(bad.items()):
        print(f"  note  {k}: {v}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="eqdesk", description="Personal research desk for Indian markets.")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create local config files and the database")
    lp = sub.add_parser("login", help="log in to Kite Connect (once a day)")
    lp.add_argument("--no-browser", action="store_true")
    sub.add_parser("status", help="show what's configured and the last syncs")
    sp = sub.add_parser("sync", help="pull data from sources")
    sp.add_argument("what", nargs="?", default="all",
                    choices=["all", "universe", "instruments", "calendar", "filings", "news",
                             "prices", "actions", "fundamentals", "results", "announcements", "futures", "macro"])
    sp.add_argument("--since", help="announcements: backfill from this date (YYYY-MM-DD)")
    sp.add_argument("--full", action="store_true", help="prices: refetch from prices.history_start")
    sp.add_argument("--symbols", nargs="*", help="prices: only these symbols")
    sp.add_argument("--list", nargs="*", help="results: these universe lists (e.g. nifty500) instead of watchlist+holdings")
    tp = sub.add_parser("tag", help="triage filings (rules; --llm to add LLM tags)")
    tp.add_argument("--llm", action="store_true")
    sub.add_parser("implied-move", help="price upcoming events off ATM straddles (needs Kite login)")
    cp = sub.add_parser("calendar", help="list upcoming events")
    cp.add_argument("--days", type=int, default=14)
    cp.add_argument("--all", action="store_true", help="include results dates for every company")
    bp = sub.add_parser("brief", help="write today's brief from stored data")
    bp.add_argument("--no-llm", action="store_true")
    sub.add_parser("daily", help="sync everything and write the brief")
    sub.add_parser("usage", help="LLM tokens used, by month")
    up = sub.add_parser("universe", help="show lists, or import an index constituents CSV")
    up.add_argument("action", choices=["show", "import"])
    up.add_argument("list", nargs="?", help="list name, e.g. nifty500")
    up.add_argument("file", nargs="?", help="constituents CSV (import)")
    up.add_argument("--as-of", help="date the file describes, YYYY-MM-DD (default today)")
    ip = sub.add_parser("import-fundamentals", help="load a long-format fundamentals CSV")
    ip.add_argument("file")
    ip.add_argument("--source", default="manual_csv")
    fp = sub.add_parser("fundamentals", help="show stored fundamentals for a stock")
    fp.add_argument("symbol")
    fp.add_argument("--period", default="Q", choices=["Q", "FY", "TTM"])
    pp = sub.add_parser("pages", help="write stock pages (default: watchlist and holdings)")
    pp.add_argument("symbols", nargs="*")
    dp = sub.add_parser("doctor", help="check live data sources and write reports/doctor.md")
    dp.add_argument("--notify", action="store_true", help="macOS notification if a data source fails")
    sub.add_parser("remind", help="notify if you haven't logged in to Kite today")
    bk = sub.add_parser("backup", help="copy the database to data/backups (keeps the newest few)")
    bk.add_argument("--keep", type=int, default=4)
    sv = sub.add_parser("serve", help="open the desk in your browser (local only)")
    sv.add_argument("--port", type=int, default=8765)
    sv.add_argument("--no-browser", action="store_true")
    pf = sub.add_parser("portfolio", help="snapshot Kite holdings and write reports/portfolio/README.md")
    pf.add_argument("--no-sync", action="store_true", help="build from stored snapshots only")
    tb = sub.add_parser("import-tradebook", help="load Console tradebook CSVs (Reports > Tradebook)")
    tb.add_argument("files", nargs="+")
    tb.add_argument("--manual", action="store_true",
                    help="a hand-made CSV (symbol, trade_date, trade_type, quantity, price) for IPO allotments or transfers")
    bf = sub.add_parser("backfill", help="one-off: whole-market price history, results history for the liquid 500, grades")
    bf.add_argument("--prices-only", action="store_true")
    bf.add_argument("--skip-results", action="store_true", help="prices, actions and grades only")
    op = sub.add_parser("outlook", help="the top-down brief for the next session (writes reports/outlook/)")
    op.add_argument("--evening", action="store_true", help="write for the next session (default after 9:15)")
    op.add_argument("--premarket", action="store_true", help="write for today's session (default before 9:15)")
    op.add_argument("--gift", type=float, help="GIFT Nifty level, if you have it: replaces the model's expected open")
    op.add_argument("--no-sync", action="store_true", help="use stored data only")
    op.add_argument("--ai", action="store_true", help="add the AI write-up (needs llm.enabled; costs money)")
    op.add_argument("--notify", action="store_true", help="show a macOS notification with the call")
    scp = sub.add_parser("schedule", help="run the outlook and research on a schedule (macOS launchd)")
    scp.add_argument("action", choices=["show", "install", "remove"], nargs="?", default="show")
    rp = sub.add_parser("research", help="recompute the outlook's studies on our history (writes reports/research.md)")
    rp.add_argument("--quick", action="store_true", help="skip the stock-setup backtest (the slow part)")
    stp = sub.add_parser("study", help="event study: price reaction to every kind of filing (writes reports/event_study.md)")
    stp.add_argument("--since", help="only events from this date (YYYY-MM-DD)")
    gp = sub.add_parser("grades", help="factor grades for the universe (--backtest to test them on past months)")
    gp.add_argument("--backtest", action="store_true")
    gp.add_argument("--start", help="backtest start, YYYY-MM-DD (default 3 years ago)")
    gp.add_argument("--end", help="backtest end (default today)")
    gp.add_argument("--list", nargs="*", help="universe lists (default grades.lists in settings)")
    gp.add_argument("--top", type=int, default=60)
    op = sub.add_parser("outcomes", help="implied versus realised move for past events")
    op.add_argument("--limit", type=int, default=30)
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format="%(levelname)s %(message)s")
    cfg = load_config()
    handler = {
        "init": cmd_init, "login": cmd_login, "status": cmd_status, "sync": cmd_sync, "tag": cmd_tag,
        "implied-move": cmd_implied, "calendar": cmd_calendar, "brief": cmd_brief, "daily": cmd_daily,
        "usage": cmd_usage, "universe": cmd_universe, "import-fundamentals": cmd_import,
        "fundamentals": cmd_fundamentals, "outcomes": cmd_outcomes, "doctor": cmd_doctor, "backup": cmd_backup, "remind": cmd_remind, "pages": cmd_pages,
        "portfolio": cmd_portfolio, "serve": cmd_serve, "import-tradebook": cmd_import_tradebook,
        "grades": cmd_grades, "backfill": cmd_backfill, "study": cmd_study, "research": cmd_research, "outlook": cmd_outlook, "schedule": cmd_schedule,
    }[args.cmd]
    if args.cmd == "universe" and args.action == "import" and not (args.list and args.file):
        p.error("universe import needs a list name and a CSV file")
    return handler(cfg, args)


if __name__ == "__main__":
    sys.exit(main())
