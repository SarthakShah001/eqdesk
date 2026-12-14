"""Command line: `eqdesk <command>`. Run `eqdesk --help` for the list."""

from __future__ import annotations

import argparse
import logging
import shutil
import sys
from datetime import timedelta

from . import db, universe
from .config import Config, load_config, now_ist
from .desk import brief as brief_mod
from .desk import calendar as cal
from .desk import filings as fil
from .desk import implied_move as im
from .desk import news
from .sources import bse as bse_src
from .sources import kite as kite_src

KITE_EXCHANGES = ("NSE", "BSE", "NFO", "BFO")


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
            hs = universe.sync_holdings(conn, kite_src.holdings(kite))
            print(f"holdings: {len(hs)} stocks")
            gaps["kite_holdings"] = "ok"
        except Exception as exc:
            gaps["kite_holdings"] = f"failed: {exc} (using last known holdings)"


def step_codes(conn, bse, gaps) -> dict:
    syms = universe.members(conn)
    lookup = (lambda s: bse.getScripCode(s)) if bse is not None else None
    codes = universe.resolve_codes(conn, syms, lookup)
    missing = sorted(s for s, c in codes.items() if not c)
    if missing:
        gaps["bse_codes"] = "no BSE scrip code for " + ", ".join(missing) + " (add bse_code in watchlist.yaml)"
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
    if what in ("all", "universe", "instruments", "filings", "calendar"):
        step_universe(conn, cfg, kite, gaps, force_instruments=(what == "instruments"))
    bse = _bse_client(cfg, gaps) if what in ("all", "filings", "calendar") else None
    codes = step_codes(conn, bse, gaps) if what in ("all", "filings", "calendar") else {}
    if what in ("all", "calendar"):
        gaps.update({f"calendar:{k}": v for k, v in cal.sync_calendar(conn, cfg, bse=bse).items()})
    if what in ("all", "filings"):
        step_filings(conn, cfg, bse, codes, gaps)
    if what in ("all", "news"):
        gaps.update({f"news:{k}": v for k, v in news.sync_news(conn, cfg, universe.members(conn)).items()})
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
    client = _llm_client(cfg, gaps)
    step_llm_tag(conn, cfg, gaps, client)
    gaps.update({f"news:{k}": v for k, v in news.sync_news(conn, cfg, universe.members(conn)).items()})
    step_implied(conn, cfg, kite, gaps)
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
                    choices=["all", "universe", "instruments", "calendar", "filings", "news"])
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
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format="%(levelname)s %(message)s")
    cfg = load_config()
    handler = {
        "init": cmd_init, "login": cmd_login, "status": cmd_status, "sync": cmd_sync, "tag": cmd_tag,
        "implied-move": cmd_implied, "calendar": cmd_calendar, "brief": cmd_brief, "daily": cmd_daily,
        "usage": cmd_usage,
    }[args.cmd]
    return handler(cfg, args)


if __name__ == "__main__":
    sys.exit(main())
