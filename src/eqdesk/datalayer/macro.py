"""Sync the outlook's outside data: global daily series, NSDL FPI flows, the world economic calendar.

Each source runs inside db.sync_run, so the Status page and the brief's data gaps show what failed.
A source is re-read at most every `macro.refresh_hours` (default 6).
"""

from __future__ import annotations

import sqlite3
import urllib.request
from datetime import timedelta

from .. import db
from ..config import Config, now_ist
from ..sources import globaldata as gd

DEFAULT_CBOE = ["SPX", "VIX", "VIX9D", "VIX3M", "VVIX", "SKEW", "VXN", "VXEEM", "VXFXI", "OVX", "GVZ", "RUT"]
DEFAULT_FRED = ["DTWEXBGS", "DCOILBRENTEU", "NASDAQCOM", "NIKKEI225", "BAMLH0A0HYM2", "T10YIE", "DEXINUS"]


def _store_series(conn, series: str, rows, source: str) -> int:
    now = now_ist().isoformat()
    conn.executemany(
        "INSERT INTO macro_series (series, date, value, source, fetched_at) VALUES (?,?,?,?,?) "
        "ON CONFLICT(series, date) DO UPDATE SET value=excluded.value, source=excluded.source, fetched_at=excluded.fetched_at",
        [(series, d, v, source, now) for d, v in rows])
    return len(rows)


def _fresh(conn, source: str, key: str, hours: float) -> bool:
    return db.fetched_since(conn, source, key, (now_ist() - timedelta(hours=hours)).isoformat())


def sync_global(conn: sqlite3.Connection, cfg: Config, opener=urllib.request.urlopen, force: bool = False) -> dict:
    """Cboe index files, Treasury yields, and FRED series when a key is set. Returns source -> status."""
    hours = float(cfg.get("macro.refresh_hours", 6))
    status: dict[str, str] = {}
    # Cboe: each file holds the full history; small enough to re-read whole
    problems = []
    n = 0
    with db.sync_run(conn, "macro:cboe") as info:
        for name in cfg.get("macro.cboe", DEFAULT_CBOE) or []:
            if not force and _fresh(conn, "macro:cboe", name, hours):
                continue
            try:
                n += _store_series(conn, f"CBOE:{name}", gd.parse_cboe(gd.get_text(gd.CBOE_URL.format(name=name), opener)),
                                   "cboe")
                db.mark_fetched(conn, "macro:cboe", name)
            except Exception as exc:  # noqa: BLE001  (one file must not stop the rest)
                problems.append(f"{name}: {type(exc).__name__}")
                db.mark_fetched(conn, "macro:cboe", name, ok=False, note=str(exc)[:200])
            conn.commit()
        info["message"] = f"{n} values" + (f"; failed {', '.join(problems)}" if problems else "")
    status["cboe"] = "ok" if not problems else "failed: " + ", ".join(problems)

    # Treasury: one file per year; history once, then the current year
    with db.sync_run(conn, "macro:treasury") as info:
        this_year = now_ist().year
        have = conn.execute("SELECT MAX(date) FROM macro_series WHERE series='UST:10Y'").fetchone()[0]
        first = int(have[:4]) if have else int(cfg.get("macro.treasury_start_year", 2010))
        n = 0
        try:
            for y in range(first, this_year + 1):
                if not force and y == this_year and _fresh(conn, "macro:treasury", str(y), hours):
                    continue
                rows = gd.parse_treasury(gd.get_text(gd.TREASURY_URL.format(year=y), opener))
                by: dict[str, list] = {}
                for d, tenor, v in rows:
                    by.setdefault(f"UST:{tenor}", []).append((d, v))
                for series, rs in by.items():
                    n += _store_series(conn, series, rs, "treasury")
                db.mark_fetched(conn, "macro:treasury", str(y))
                conn.commit()
            status["treasury"] = "ok"
        except Exception as exc:  # noqa: BLE001
            status["treasury"] = f"failed: {type(exc).__name__}: {str(exc)[:120]}"
        info["message"] = f"{n} values"

    # FRED: only with a key (free sign-up at fred.stlouisfed.org; put FRED_API_KEY in .env)
    key = cfg.secrets.fred_api_key
    if not key:
        status["fred"] = "skipped: no FRED_API_KEY (dollar index, Brent, Nasdaq, Nikkei, credit spreads)"
    else:
        problems = []
        with db.sync_run(conn, "macro:fred") as info:
            n = 0
            for s in cfg.get("macro.fred", DEFAULT_FRED) or []:
                if not force and _fresh(conn, "macro:fred", s, hours):
                    continue
                last = conn.execute("SELECT MAX(date) FROM macro_series WHERE series=?", (f"FRED:{s}",)).fetchone()[0]
                start = str(cfg.get("macro.fred_start", "2010-01-01")) if not last else last
                try:
                    n += _store_series(conn, f"FRED:{s}", gd.fred_observations(s, key, start, opener), "fred")
                    db.mark_fetched(conn, "macro:fred", s)
                except Exception as exc:  # noqa: BLE001
                    problems.append(f"{s}: {type(exc).__name__}")
                conn.commit()
            info["message"] = f"{n} values" + (f"; failed {', '.join(problems)}" if problems else "")
        status["fred"] = "ok" if not problems else "failed: " + ", ".join(problems)
    return status


def sync_fpi(conn: sqlite3.Connection, opener=urllib.request.urlopen) -> str:
    """NSDL's daily FPI report: the latest reporting date's flows and derivative positions."""
    try:
        with db.sync_run(conn, "macro:nsdl") as info:
            rep = gd.parse_nsdl(gd.get_text(gd.NSDL_URL, opener))
            if not rep["date"] or not rep["flows"]:
                raise ValueError("no FPI rows found: the NSDL page layout may have changed")
            now = now_ist().isoformat()
            conn.executemany(
                "INSERT OR REPLACE INTO fpi_daily VALUES (?,?,?,?,?,?,?,?)",
                [(rep["date"], s, r, b, se, ni, nu, now) for s, r, b, se, ni, nu in rep["flows"]])
            conn.executemany(
                "INSERT OR REPLACE INTO fpi_derivatives VALUES (?,?,?,?,?,?,?,?,?)",
                [(rep["date"], p, *vals, now) for p, *vals in rep["derivatives"]])
            conn.commit()
            info["message"] = f"{rep['date']}: {len(rep['flows'])} flow rows"
        return "ok"
    except Exception as exc:  # noqa: BLE001
        return f"failed: {type(exc).__name__}: {str(exc)[:120]}"


def sync_world_calendar(conn: sqlite3.Connection, opener=urllib.request.urlopen) -> str:
    try:
        with db.sync_run(conn, "macro:calendar") as info:
            evs = gd.parse_calendar(gd.get_text(gd.CALENDAR_URL, opener))
            now = now_ist().isoformat()
            conn.executemany(
                "INSERT INTO econ_calendar (id, at, country, title, impact, forecast, previous, source, fetched_at) "
                "VALUES (:id,:at,:country,:title,:impact,:forecast,:previous,:source,:now) ON CONFLICT(id) DO UPDATE SET "
                "impact=excluded.impact, forecast=excluded.forecast, previous=excluded.previous, fetched_at=excluded.fetched_at",
                [{**e, "now": now} for e in evs])
            conn.commit()
            info["message"] = f"{len(evs)} events"
        return "ok"
    except Exception as exc:  # noqa: BLE001
        return f"failed: {type(exc).__name__}: {str(exc)[:120]}"


def sync_all(conn: sqlite3.Connection, cfg: Config, opener=urllib.request.urlopen, force: bool = False) -> dict:
    out = {f"macro:{k}": v for k, v in sync_global(conn, cfg, opener, force).items()}
    out["macro:nsdl"] = sync_fpi(conn, opener)
    out["macro:calendar"] = sync_world_calendar(conn, opener)
    return out


# ---------------------------------------------------------------- reading


def series(conn: sqlite3.Connection, name: str, start: str | None = None) -> list[tuple[str, float]]:
    q = "SELECT date, value FROM macro_series WHERE series=?" + (" AND date>=?" if start else "") + " ORDER BY date"
    return [(d, v) for d, v in conn.execute(q, (name, start) if start else (name,))]
