"""Event calendar: results dates, ex-dates, index expiries and macro releases."""

from __future__ import annotations

import re
import sqlite3
from datetime import date, timedelta
from typing import Any

from ..config import Config, now_ist
from ..sources import bse as bse_src
from ..sources import macro
from ..universe import symbol_for_bse_code

KIND_LABEL = {
    "results": "Results",
    "ex_date": "Ex-date",
    "expiry": "Expiry",
    "rbi_policy": "RBI policy",
    "cpi_in": "India CPI",
    "cpi_us": "US CPI",
    "jobs_us": "US jobs",
    "fomc": "FOMC",
    "budget": "Budget",
    "other": "Event",
}


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60]


def upsert_events(conn: sqlite3.Connection, events: list[dict[str, Any]]) -> int:
    now = now_ist().isoformat()
    rows = []
    for e in events:
        d = e["event_date"]
        d = d.isoformat() if isinstance(d, date) else str(d)
        key = e.get("id") or f"{e['source']}:{e['kind']}:{e.get('symbol') or _slug(e['title'])}:{d}"
        rows.append((key, d, e.get("event_time"), e["kind"], e.get("symbol"), e.get("bse_code"),
                     e["title"], e.get("detail"), e["source"], int(e.get("estimated", 0)), now))
    conn.executemany(
        """INSERT INTO events (id, event_date, event_time, kind, symbol, bse_code, title, detail, source, estimated, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET event_time=excluded.event_time, title=excluded.title,
               detail=excluded.detail, symbol=excluded.symbol, estimated=excluded.estimated,
               updated_at=excluded.updated_at""",
        rows,
    )
    conn.commit()
    return len(rows)


def clear_future(conn: sqlite3.Connection, source: str, since: date) -> None:
    """Drop not-yet-happened events from a source before re-syncing it (dates get moved or cancelled)."""
    conn.execute("DELETE FROM events WHERE source=? AND event_date>=?", (source, since.isoformat()))


# ---------------------------------------------------------------- per source


def bse_results_events(conn: sqlite3.Connection, rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        d = bse_src.parse_day(r.get("meeting_date"))
        code = str(r.get("scrip_Code") or r.get("scrip_code") or "")
        if not d or not code:
            continue
        sym = symbol_for_bse_code(conn, code)
        name = (r.get("Long_Name") or r.get("short_name") or code).strip()
        out.append({
            "event_date": d, "kind": "results", "symbol": sym, "bse_code": code,
            "title": f"{sym or r.get('short_name') or code} results",
            "detail": f"{name}: board meeting to consider results", "source": "bse",
        })
    return out


def bse_action_events(conn: sqlite3.Connection, rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        d = bse_src.parse_day(r.get("exdate")) or bse_src.parse_day(r.get("Ex_date"))
        code = str(r.get("scrip_code") or "")
        if not d or not code:
            continue
        sym = symbol_for_bse_code(conn, code)
        purpose = re.sub(r"\s+", " ", (r.get("Purpose") or "").strip())
        out.append({
            "id": f"bse:ex_date:{code}:{d.isoformat()}:{_slug(purpose)}",
            "event_date": d, "kind": "ex_date", "symbol": sym, "bse_code": code,
            "title": f"{sym or r.get('short_name') or code} ex-date: {purpose}",
            "detail": f"Record date {r.get('RD_Date') or 'n/a'}", "source": "bse",
        })
    return out


def expiry_events(conn: sqlite3.Connection, underlyings: list[dict], since: date, until: date) -> list[dict]:
    out = []
    for u in underlyings:
        rows = conn.execute(
            """SELECT DISTINCT expiry FROM instruments
               WHERE exchange=? AND name=? AND instrument_type IN ('CE','PE') AND expiry BETWEEN ? AND ?
               ORDER BY expiry""",
            (u["exchange"], u["name"], since.isoformat(), until.isoformat()),
        ).fetchall()
        all_exp = [r[0] for r in rows]
        for exp in all_exp:
            out.append({
                "event_date": date.fromisoformat(exp), "event_time": "15:30", "kind": "expiry",
                "symbol": u["name"], "title": f"{u['name']} options expiry",
                "detail": u["exchange"], "source": "kite",
            })
    return out


# ---------------------------------------------------------------- orchestration


def sync_calendar(conn: sqlite3.Connection, cfg: Config, bse=None, fred_opener=None) -> dict[str, str]:
    """Refresh every calendar source it can. Returns {source: status} for the data-gaps list."""
    from ..db import sync_run

    today = now_ist().date()
    until = today + timedelta(days=int(cfg.get("calendar.lookahead_days", 30)))
    status: dict[str, str] = {}

    # macro_events.yaml + estimated CPI rule (no network)
    with sync_run(conn, "calendar:macro") as info:
        clear_future(conn, "macro_events.yaml", today)
        clear_future(conn, "rule", today)
        evs = macro.configured_events(cfg.macro_events)
        confirmed_cpi = {e["event_date"].strftime("%Y-%m") for e in evs if e["kind"] == "cpi_in"}
        if cfg.get("calendar.cpi_india.enabled", True):
            est = macro.estimated_cpi_india(
                today, until, int(cfg.get("calendar.cpi_india.release_day", 12)),
                str(cfg.get("calendar.cpi_india.release_time", "16:00")), cfg.market_holidays)
            evs += [e for e in est if e["event_date"].strftime("%Y-%m") not in confirmed_cpi]
        n = upsert_events(conn, [e for e in evs if today <= e["event_date"] <= until])
        info["message"] = f"{n} events"
        status["macro"] = "ok" if cfg.macro_events else "ok (macro_events.yaml is empty: no RBI/FOMC dates)"

    # FRED
    if cfg.secrets.fred_api_key:
        try:
            with sync_run(conn, "calendar:fred") as info:
                kwargs = {"opener": fred_opener} if fred_opener else {}
                evs = macro.fred_events(cfg.secrets.fred_api_key, cfg.get("calendar.fred_releases", []),
                                        today, until, **kwargs)
                clear_future(conn, "fred", today)
                info["message"] = f"{upsert_events(conn, evs)} events"
            status["fred"] = "ok"
        except Exception as exc:
            status["fred"] = f"failed: {exc}"
    else:
        status["fred"] = "skipped: FRED_API_KEY not set (no US CPI/jobs dates)"

    # Kite instrument list -> index expiries
    if conn.execute("SELECT 1 FROM instruments LIMIT 1").fetchone():
        with sync_run(conn, "calendar:expiries") as info:
            clear_future(conn, "kite", today)
            evs = expiry_events(conn, cfg.get("calendar.expiry_underlyings", []), today, until)
            info["message"] = f"{upsert_events(conn, evs)} events"
        status["expiries"] = "ok"
    else:
        status["expiries"] = "skipped: no Kite instrument list yet (log in, then sync)"

    # BSE results calendar + corporate actions
    if bse is not None:
        for name, fetch, build in (
            ("results", bse_src.fetch_result_calendar, bse_results_events),
            ("actions", bse_src.fetch_actions, bse_action_events),
        ):
            try:
                with sync_run(conn, f"calendar:bse_{name}") as info:
                    rows = fetch(bse, today, until)
                    evs = build(conn, rows)
                    kind = "results" if name == "results" else "ex_date"
                    conn.execute("DELETE FROM events WHERE source='bse' AND kind=? AND event_date>=?",
                                 (kind, today.isoformat()))
                    info["message"] = f"{upsert_events(conn, evs)} events"
                status[f"bse_{name}"] = "ok"
            except Exception as exc:
                status[f"bse_{name}"] = f"failed: {exc}"
    else:
        status["bse"] = "skipped"
    return status


def upcoming(conn: sqlite3.Connection, since: date, until: date, symbols: list[str] | None = None,
             include_all_results: bool = False) -> list[sqlite3.Row]:
    """Events in a window. Company events are limited to `symbols` unless include_all_results."""
    rows = conn.execute(
        "SELECT * FROM events WHERE event_date BETWEEN ? AND ? ORDER BY event_date, COALESCE(event_time,'99:99'), kind, title",
        (since.isoformat(), until.isoformat()),
    ).fetchall()
    if symbols is None or include_all_results:
        return rows
    keep = set(symbols)
    return [r for r in rows if r["kind"] not in ("results", "ex_date") or r["symbol"] in keep]
