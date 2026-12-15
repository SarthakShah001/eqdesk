"""Do the grades mean anything? Test them on past month-ends.

At each month-end, grade every stock using only what was known then (no
current-only inputs such as BSE's P/B and ROE), split the graded stocks into
quintiles by score, and record each quintile's equal-weighted return over the
next month on split-adjusted prices. Also the rank correlation (IC) between
score and next-month return.

Caveats printed with the result: the universe is today's list (survivorship:
stocks that left the index or delisted are missing unless the universe
history holds them), dividends are not in the returns, and known_at for old
quarters is the SEBI deadline, not the true filing time.
"""

from __future__ import annotations

import sqlite3
import statistics
from datetime import date, timedelta

from .grades import FACTOR_ORDER, compute
from .inputs import Panel


def month_ends(start: date, end: date) -> list[date]:
    out = []
    y, m = start.year, start.month
    while True:
        nxt = date(y + (m == 12), m % 12 + 1, 1)
        me = nxt - timedelta(days=1)
        if me > end:
            break
        if me >= start:
            out.append(me)
        y, m = nxt.year, nxt.month
    return out


def _spearman(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 5:
        return None

    def ranks(v):
        order = sorted(range(n), key=lambda i: v[i])
        r = [0.0] * n
        for k, i in enumerate(order):
            r[i] = k
        return r

    rx, ry = ranks(xs), ranks(ys)
    mx, my = sum(rx) / n, sum(ry) / n
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    vx = sum((a - mx) ** 2 for a in rx)
    vy = sum((b - my) ** 2 for b in ry)
    return cov / (vx * vy) ** 0.5 if vx and vy else None


def run(conn: sqlite3.Connection, symbols: list[str], start: date, end: date, min_peers: int = 8,
        progress=None) -> dict:
    p = Panel(conn, symbols, price_start=start - timedelta(days=420))
    dates = month_ends(start, end)
    factors = FACTOR_ORDER + ["composite"]
    quint = {f: [[] for _ in range(5)] for f in factors}
    ics = {f: [] for f in factors}
    counts = []
    for i, d in enumerate(dates[:-1]):
        nxt = dates[i + 1]
        res = compute(p, d, live=False, min_peers=min_peers)
        fwd = {}
        for s in symbols:
            a, b = p.price(s, d), p.price(s, nxt)
            if a and b:
                fwd[s] = (b / a - 1) * 100
        n_graded = 0
        for f in factors:
            scored = [(res[s][f]["score"], fwd[s]) for s in symbols
                      if s in fwd and f in res[s] and res[s][f]["score"] is not None]
            if f == "composite":
                n_graded = len(scored)
            if len(scored) < 10:
                continue
            scored.sort(key=lambda t: t[0])
            k = len(scored)
            for q in range(5):
                chunk = scored[q * k // 5:(q + 1) * k // 5]
                if chunk:
                    quint[f][q].append(sum(r for _, r in chunk) / len(chunk))
            ic = _spearman([s for s, _ in scored], [r for _, r in scored])
            if ic is not None:
                ics[f].append(ic)
        counts.append((d.isoformat(), n_graded))
        if progress:
            progress(f"  backtest {d.isoformat()}: {n_graded} stocks graded")
    summary = {}
    for f in factors:
        months = min((len(x) for x in quint[f]), default=0)
        if not months:
            summary[f] = None
            continue
        avg = [statistics.mean(x) for x in quint[f]]
        spread = [hi - lo for hi, lo in zip(quint[f][4], quint[f][0])]
        summary[f] = {
            "months": months, "quintile_avg": avg, "spread_avg": statistics.mean(spread),
            "spread_hit": sum(1 for s in spread if s > 0) / len(spread),
            "ic_avg": statistics.mean(ics[f]) if ics[f] else None,
            "ic_t": (statistics.mean(ics[f]) / (statistics.pstdev(ics[f]) / len(ics[f]) ** 0.5)
                     if len(ics[f]) > 2 and statistics.pstdev(ics[f]) > 0 else None),
        }
    return {"start": start.isoformat(), "end": end.isoformat(), "symbols": len(symbols), "counts": counts,
            "summary": summary}


def to_markdown(r: dict) -> str:
    L = ["# Grades backtest", "",
         f"{r['start']} to {r['end']}, {r['symbols']} stocks in the universe, monthly rebalance, equal weight.", ""]
    graded = [n for _, n in r["counts"]]
    if graded:
        L.append(f"Stocks graded per month: {min(graded)} to {max(graded)}.")
        L.append("")
    L += ["| Factor | Months | Q1 (worst) | Q2 | Q3 | Q4 | Q5 (best) | Q5-Q1 / month | Q5 beat Q1 | IC | IC t |",
          "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for f, s in r["summary"].items():
        if not s:
            L.append(f"| {f} | 0 | | | | | | | | | |")
            continue
        q = " | ".join(f"{v:+.2f}%" for v in s["quintile_avg"])
        ic = f"{s['ic_avg']:+.3f}" if s["ic_avg"] is not None else "-"
        t = f"{s['ic_t']:+.1f}" if s["ic_t"] is not None else "-"
        L.append(f"| {f} | {s['months']} | {q} | {s['spread_avg']:+.2f}% | {s['spread_hit'] * 100:.0f}% | {ic} | {t} |")
    L += ["", "Returns are next-month price returns on split-adjusted closes, without dividends.",
          "The universe is today's list, so stocks that dropped out are missing (survivorship bias flatters the "
          "bottom quintile least and the top most).",
          "Results for old quarters count from the SEBI filing deadline; P/B and ROE are not used, as BSE gives only "
          "today's.", "An IC t-stat under 2 means the factor's edge is not distinguishable from noise over this sample."]
    return "\n".join(L) + "\n"
