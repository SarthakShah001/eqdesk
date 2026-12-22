"""Event study: what each kind of filing did to its stock's price.

For every filing matched to an NSE stock, the abnormal return is the stock's
split-adjusted return minus the Nifty 500's over the same sessions, measured
from the last close before the filing was public (the previous close for a
filing before 15:30, else that day's close). Windows: the event day, days 0
to +1, +5, +20, +60, and the 5 sessions before (a leak or run-up shows there).

Summaries de-duplicate a stock's same-kind filings on one day, clip each
window at its 1st and 99th percentiles (penny stocks swing hundreds of
percent), and give two t-statistics: the plain one over events, and one over
monthly averages. Filings cluster in results season, so the plain one
overstates confidence; trust the monthly one.

Results filings also carry the quarter's YoY profit growth, so reactions can
be split by how good the quarter was: does the price keep drifting after?
"""

from __future__ import annotations

import bisect
import math
import sqlite3
import statistics
from collections import defaultdict
from datetime import date, timedelta

from ..config import now_ist
from ..datalayer import adjust

BENCH = "NIFTY 500"
WINDOWS = {"ar_0": 0, "car_1": 1, "car_5": 5, "car_20": 20, "car_60": 60}
CLOSE = "15:30"


def _event_index(dates: list[str], published_at: str) -> int | None:
    """Index of the first session that could react to a filing published at this time."""
    d, t = published_at[:10], published_at[11:16]
    i = bisect.bisect_left(dates, d) if t < CLOSE else bisect.bisect_right(dates, d)
    return i if 0 < i < len(dates) else None


def _profit_series(conn, sym: str) -> dict[str, float]:
    """Quarter end -> net profit, consolidated where filed, best-ranked source."""
    rows = conn.execute(
        "SELECT f.period_end, f.basis, f.value, COALESCE(r.rank, 999) rk FROM fundamentals f "
        "LEFT JOIN fundamentals_source_rank r ON r.source=f.source "
        "WHERE f.symbol=? AND f.metric='net_profit' AND f.period_type='Q' AND f.value IS NOT NULL", (sym,)).fetchall()
    by: dict[str, dict[str, tuple[int, float]]] = defaultdict(dict)
    for r in rows:
        cur = by[r["basis"]].get(r["period_end"])
        if cur is None or r["rk"] < cur[0]:
            by[r["basis"]][r["period_end"]] = (r["rk"], r["value"])
    for b in ("consolidated", "standalone", "unknown"):
        if len(by.get(b, {})) >= 5:
            return {k: v for k, (_, v) in by[b].items()}
    return {}


def _growth_for(profits: dict[str, float], filed: str) -> float | None:
    """YoY growth of the latest quarter that ended within 90 days before the filing."""
    d = date.fromisoformat(filed[:10])
    ends = [e for e in profits if 0 < (d - date.fromisoformat(e)).days <= 90]
    if not ends:
        return None
    e = max(ends)
    ed = date.fromisoformat(e)
    try:
        prev = profits.get(ed.replace(year=ed.year - 1).isoformat())
    except ValueError:              # 29 Feb
        prev = None
    if prev is None or prev <= 0:
        return None
    return (profits[e] / prev - 1) * 100


def compute(conn: sqlite3.Connection, refresh_days: int = 100, progress=print) -> dict:
    """Reactions for filings not yet measured, and re-measure recent ones whose later windows were still open."""
    now = now_ist()
    recent = (now - timedelta(days=refresh_days)).isoformat()
    bench = adjust.adjusted_closes(conn, BENCH)
    if not bench:
        return {"filings": 0, "stocks": 0, "note": f"no {BENCH} prices"}
    bd = {d: c for d, c in bench}
    todo = conn.execute(
        """SELECT f.id, f.symbol, f.published_at, t.tag, t.importance FROM filings f
           JOIN filing_tags t ON t.filing_id=f.id LEFT JOIN filing_reactions r ON r.filing_id=f.id
           WHERE f.symbol IS NOT NULL AND f.symbol NOT LIKE '%:%'
             AND (r.filing_id IS NULL OR (r.car_60 IS NULL AND f.published_at > ?))
           ORDER BY f.symbol""", (recent,)).fetchall()
    by_sym: dict[str, list] = defaultdict(list)
    for r in todo:
        by_sym[r["symbol"]].append(r)
    stamp = now.isoformat()
    n = 0
    for k, (sym, rows) in enumerate(sorted(by_sym.items()), 1):
        ser = adjust.clean_history(adjust.adjusted_closes(conn, sym))
        if len(ser) < 30:
            continue
        dates = [d for d, _ in ser]
        px = [c for _, c in ser]
        vol = dict(conn.execute("SELECT date, volume FROM prices_daily WHERE symbol=?", (sym,)).fetchall())
        profits = _profit_series(conn, sym) if any(r["tag"] == "results" for r in rows) else {}
        out = []
        for r in rows:
            i0 = _event_index(dates, r["published_at"])
            if i0 is None:
                continue
            ref = i0 - 1
            b_ref = bd.get(dates[ref])
            if not b_ref or px[ref] <= 0:
                continue

            def car(j):
                if j >= len(dates) or j < 0:
                    return None
                b = bd.get(dates[j])
                if b is None:
                    return None
                return ((px[j] / px[ref] - 1) - (b / b_ref - 1)) * 100

            vals = {w: car(i0 + k_) for w, k_ in WINDOWS.items()}
            pre = None
            if ref - 5 >= 0 and bd.get(dates[ref - 5]) and px[ref - 5] > 0:
                pre = ((px[ref] / px[ref - 5] - 1) - (b_ref / bd[dates[ref - 5]] - 1)) * 100
            base = [vol.get(dates[j]) for j in range(max(0, i0 - 21), i0 - 1)]
            base = [v for v in base if v]
            v0 = vol.get(dates[i0])
            vr = v0 / (sum(base) / len(base)) if v0 and len(base) >= 10 else None
            g = _growth_for(profits, r["published_at"]) if r["tag"] == "results" else None
            out.append((r["id"], sym, r["tag"], r["importance"], r["published_at"], dates[i0], dates[ref],
                        vals["ar_0"], vals["car_1"], vals["car_5"], vals["car_20"], vals["car_60"], pre, vr, g, stamp))
        conn.executemany(
            "INSERT OR REPLACE INTO filing_reactions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", out)
        n += len(out)
        if k % 200 == 0:
            conn.commit()
            progress(f"event study: {k}/{len(by_sym)} stocks, {n} filings")
    conn.commit()
    return {"filings": n, "stocks": len(by_sym)}


# ------------------------------------------------------------------ statistics


def _clip(vals: list[float]) -> list[float]:
    if len(vals) < 50:
        return vals
    s = sorted(vals)
    lo, hi = s[int(len(s) * 0.01)], s[int(len(s) * 0.99) - 1]
    return [min(max(v, lo), hi) for v in vals]


def _t(vals: list[float]) -> float | None:
    if len(vals) < 3:
        return None
    sd = statistics.stdev(vals)
    return statistics.mean(vals) / (sd / math.sqrt(len(vals))) if sd > 0 else None


def _stats(rows: list[sqlite3.Row], col: str) -> dict:
    pairs = [(r["event_date"][:7], r[col]) for r in rows if r[col] is not None]
    if not pairs:
        return {"n": 0}
    clipped = _clip([v for _, v in pairs])
    months: dict[str, list[float]] = defaultdict(list)
    for (m, _), v in zip(pairs, clipped):
        months[m].append(v)
    monthly = [statistics.mean(v) for v in months.values()]
    return {"n": len(clipped), "mean": statistics.mean(clipped), "median": statistics.median(clipped),
            "pos": sum(1 for v in clipped if v > 0) / len(clipped) * 100, "t": _t(clipped),
            "t_month": _t(monthly), "months": len(monthly)}


def _rows(conn, since: str | None, tag: str | None = None) -> list[sqlite3.Row]:
    """One row per stock, kind and day (several filings of one kind on one day are one event)."""
    cond, params = [], []
    if since:
        cond.append("event_date >= ?")
        params.append(since)
    if tag:
        cond.append("tag = ?")
        params.append(tag)
    where = ("WHERE " + " AND ".join(cond)) if cond else ""
    return conn.execute(
        f"""SELECT * FROM filing_reactions WHERE filing_id IN (
              SELECT MIN(filing_id) FROM filing_reactions {where} GROUP BY symbol, tag, event_date)""",
        params).fetchall()


def summary(conn: sqlite3.Connection, since: str | None = None, min_n: int = 30) -> list[dict]:
    """Per filing kind: reaction statistics, largest average day-0 move first."""
    by: dict[str, list] = defaultdict(list)
    for r in _rows(conn, since):
        by[r["tag"]].append(r)
    out = []
    for tag, rows in by.items():
        if len(rows) < min_n:
            continue
        absr = [abs(r["ar_0"]) for r in rows if r["ar_0"] is not None]
        vr = [r["vol_ratio"] for r in rows if r["vol_ratio"] is not None]
        out.append({"tag": tag, "events": len(rows), "stocks": len({r["symbol"] for r in rows}),
                    "abs_ar0": statistics.median(absr) if absr else None,
                    "vol_ratio": statistics.median(vr) if vr else None,
                    **{w: _stats(rows, w) for w in ("pre_5", "ar_0", "car_1", "car_5", "car_20", "car_60")}})
    out.sort(key=lambda d: -(d["abs_ar0"] or 0))
    return out


def results_by_growth(conn: sqlite3.Connection, since: str | None = None, buckets: int = 5) -> list[dict]:
    """Results filings split by the quarter's YoY profit growth: reaction, then the drift after day +1."""
    rows = [r for r in _rows(conn, since, "results") if r["profit_growth"] is not None]
    if len(rows) < buckets * 20:
        return []
    rows.sort(key=lambda r: r["profit_growth"])
    out = []
    for b in range(buckets):
        part = rows[len(rows) * b // buckets: len(rows) * (b + 1) // buckets]
        drift20 = [{"event_date": r["event_date"], "d": r["car_20"] - r["car_1"]} for r in part
                   if r["car_20"] is not None and r["car_1"] is not None]
        drift60 = [{"event_date": r["event_date"], "d": r["car_60"] - r["car_1"]} for r in part
                   if r["car_60"] is not None and r["car_1"] is not None]
        out.append({"bucket": b + 1, "events": len(part),
                    "growth_lo": part[0]["profit_growth"], "growth_hi": part[-1]["profit_growth"],
                    "car_1": _stats(part, "car_1"), "drift_20": _stats(drift20, "d"),
                    "drift_60": _stats(drift60, "d")})
    return out


def _f(x, d=2, sign=True):
    if x is None:
        return "–"
    return f"{x:+.{d}f}" if sign else f"{x:.{d}f}"


def to_markdown(summ: list[dict], growth: list[dict], since: str | None) -> str:
    lines = ["# Event study: price reaction to filings", "",
             f"Filings {'since ' + since if since else 'all stored'}, abnormal returns against the Nifty 500, %. "
             "One event per stock, kind and day; each window clipped at its 1st/99th percentile.", "",
             "| Kind | Events | Stocks | Median abs day-0 move | Median volume × | Pre 5d | Day 0 | Days 0-1 | t (monthly) "
             "| Days 0-20 | t (monthly) | Days 0-60 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for s in summ:
        lines.append(f"| {s['tag'].replace('_', ' ')} | {s['events']:,} | {s['stocks']:,} | {_f(s['abs_ar0'], 2, False)} "
                     f"| {_f(s['vol_ratio'], 1, False)} | {_f(s['pre_5'].get('mean'))} | {_f(s['ar_0'].get('mean'))} "
                     f"| {_f(s['car_1'].get('mean'))} | {_f(s['car_1'].get('t_month'), 1)} "
                     f"| {_f(s['car_20'].get('mean'))} | {_f(s['car_20'].get('t_month'), 1)} "
                     f"| {_f(s['car_60'].get('mean'))} |")
    if growth:
        lines += ["", "## Results: reaction by profit growth", "",
                  "Quarters split into fifths by YoY net profit growth. Drift is the abnormal return after day +1: "
                  "if it keeps the direction of the surprise, the market under-reacted.", "",
                  "| Fifth | Events | Profit growth | Days 0-1 | Drift to day 20 | t (monthly) | Drift to day 60 | t (monthly) |",
                  "|---|---:|---|---:|---:|---:|---:|---:|"]
        for g in growth:
            lines.append(f"| {g['bucket']} | {g['events']:,} | {g['growth_lo']:+.0f}% to {g['growth_hi']:+.0f}% "
                         f"| {_f(g['car_1'].get('mean'))} | {_f(g['drift_20'].get('mean'))} "
                         f"| {_f(g['drift_20'].get('t_month'), 1)} | {_f(g['drift_60'].get('mean'))} "
                         f"| {_f(g['drift_60'].get('t_month'), 1)} |")
    lines += ["", "Notes: market-adjusted returns (stock minus Nifty 500), no risk model; split-adjusted prices "
              "without dividends; today's listed stocks only (delisted ones are missing). A monthly t under 2 "
              "is not distinguishable from noise. Routine compliance filings are the control: they should show "
              "almost nothing."]
    return "\n".join(lines) + "\n"
