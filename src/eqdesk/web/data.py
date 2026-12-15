"""Queries the app pages share: quotes, returns for many stocks at once, financial tables."""

from __future__ import annotations

import json
import sqlite3
import statistics
from collections import defaultdict
from datetime import date, timedelta

from ..datalayer import prices as px_mod


def last_date(conn: sqlite3.Connection) -> str | None:
    return conn.execute("SELECT MAX(date) FROM prices_daily").fetchone()[0]


def quote(conn: sqlite3.Connection, sym: str) -> dict | None:
    rows = conn.execute("SELECT date, close, high, low, volume FROM prices_daily WHERE symbol=? ORDER BY date DESC LIMIT 2",
                        (sym,)).fetchall()
    if not rows:
        return None
    last, prev = rows[0], (rows[1] if len(rows) > 1 else None)
    q = {"date": last["date"], "price": last["close"], "volume": last["volume"], "prev": prev["close"] if prev else None}
    q["day_pct"] = (q["price"] / q["prev"] - 1) * 100 if q["prev"] else None
    q["day_abs"] = q["price"] - q["prev"] if q["prev"] else None
    return q


def _factors(conn) -> dict[str, list[tuple[str, float]]]:
    out = defaultdict(list)
    for r in conn.execute("SELECT symbol, ex_date, factor FROM price_adjustments WHERE status='applied'"):
        out[r[0]].append((r[1], r[2]))
    return out


def bulk_returns(conn: sqlite3.Connection, symbols: list[str]) -> dict[str, dict]:
    """price, 1D, 1M, 6M, 1Y returns for many stocks in one pass, adjusted for applied splits/bonuses."""
    end = last_date(conn)
    if not end or not symbols:
        return {}
    e = date.fromisoformat(end)
    marks = {"1M": e - timedelta(days=30), "6M": e - timedelta(days=182), "1Y": e - timedelta(days=365)}
    facs = _factors(conn)
    out = {}
    for s in symbols:
        last2 = conn.execute("SELECT date, close FROM prices_daily WHERE symbol=? ORDER BY date DESC LIMIT 2", (s,)).fetchall()
        if not last2:
            continue
        d0, c0 = last2[0]
        if (e - date.fromisoformat(d0)).days > 10:
            continue

        def adj(d: str, c: float) -> float:
            f = 1.0
            for ex, fac in facs.get(s, []):
                if d < ex <= d0:
                    f *= fac
            return c * f

        r = {"price": c0, "date": d0}
        r["1D"] = (c0 / adj(*last2[1]) - 1) * 100 if len(last2) > 1 else None
        for k, d in marks.items():
            row = px_mod.close_on_or_before(conn, s, d)
            r[k] = (c0 / adj(*row) - 1) * 100 if row and (d - date.fromisoformat(row[0])).days < 10 else None
        out[s] = r
    return out


def series(conn: sqlite3.Connection, sym: str, start: date | None = None) -> list[tuple[str, float]]:
    from ..datalayer import adjust

    return adjust.adjusted_closes(conn, sym, start)


def fund_table(conn: sqlite3.Connection, sym: str, ptype: str, basis: str, metrics: list[str],
               n: int) -> tuple[list[str], dict[str, dict[str, float | None]]]:
    """Periods (newest first) and metric -> period -> value, best-ranked source per number."""
    q = ",".join("?" * len(metrics))
    rows = conn.execute(
        f"""SELECT f.metric, f.period_end, f.value, COALESCE(r.rank, 999) AS rk FROM fundamentals f
            LEFT JOIN fundamentals_source_rank r ON r.source=f.source
            WHERE f.symbol=? AND f.period_type=? AND f.basis=? AND f.metric IN ({q})""",
        (sym, ptype, basis, *metrics)).fetchall()
    best: dict[tuple[str, str], tuple[int, float | None]] = {}
    for r in rows:
        k = (r["metric"], r["period_end"])
        if k not in best or r["rk"] < best[k][0]:
            best[k] = (r["rk"], r["value"])
    periods = sorted({p for _, p in best}, reverse=True)[:n]
    data: dict[str, dict] = defaultdict(dict)
    for (m, p), (_, v) in best.items():
        if p in periods:
            data[m][p] = v
    return periods, data


def bases(conn: sqlite3.Connection, sym: str) -> list[str]:
    have = {r[0] for r in conn.execute("SELECT DISTINCT basis FROM fundamentals WHERE symbol=? AND metric='revenue'", (sym,))}
    return [b for b in ("consolidated", "standalone", "unknown") if b in have]


def latest_fund(conn: sqlite3.Connection, sym: str, metric: str, n: int = 12) -> list[tuple[str, float]]:
    rows = conn.execute("SELECT period_end, value FROM fundamentals WHERE symbol=? AND metric=? AND period_type='Q' "
                        "AND value IS NOT NULL ORDER BY period_end DESC", (sym, metric)).fetchall()
    seen, out = set(), []
    for r in rows:
        if r[0] not in seen:
            seen.add(r[0])
            out.append((r[0], r[1]))
    return out[:n]


def grade_rows(conn: sqlite3.Connection) -> tuple[str | None, dict[str, dict]]:
    row = conn.execute("SELECT MAX(as_of) FROM grades").fetchone()
    if not row or not row[0]:
        return None, {}
    out: dict[str, dict] = defaultdict(dict)
    for r in conn.execute("SELECT * FROM grades WHERE as_of=?", (row[0],)):
        d = dict(r)
        d["detail"] = json.loads(r["detail"] or "{}")
        out[r["symbol"]][r["factor"]] = d
    return row[0], dict(out)


def peer_medians(table: dict[str, dict], group: str, factor: str) -> dict[str, float]:
    vals = defaultdict(list)
    for facs in table.values():
        f = facs.get(factor)
        if not f or f["peer_group"] != group:
            continue
        for m, d in f["detail"].items():
            if isinstance(d, dict) and d.get("value") is not None:
                vals[m].append(d["value"])
    return {m: statistics.median(v) for m, v in vals.items() if v}


def measure_values(facs: dict) -> dict[str, float | None]:
    """Flatten a stock's grade details into measure -> value."""
    out = {}
    for f in facs.values():
        for m, d in (f.get("detail") or {}).items():
            out[m] = d.get("value") if isinstance(d, dict) else d
    return out
