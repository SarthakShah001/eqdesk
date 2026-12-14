"""Portfolio performance: XIRR, the same cash flows in the benchmark, risk, exposure."""

from __future__ import annotations

import math
import sqlite3
from collections import defaultdict
from datetime import date, timedelta
from statistics import pstdev

from .. import metrics
from ..datalayer import prices


def xirr(flows: list[tuple[date, float]]) -> float | None:
    """Annualised internal rate of return of dated cash flows (out < 0, in > 0), as a fraction."""
    flows = [(d, a) for d, a in flows if a]
    if len(flows) < 2 or not any(a > 0 for _, a in flows) or not any(a < 0 for _, a in flows):
        return None
    t0 = min(d for d, _ in flows)
    ts = [((d - t0).days / 365.0, a) for d, a in flows]
    if max(t for t, _ in ts) < 1 / 365:
        return None

    def f(r: float) -> float:
        return sum(a / (1 + r) ** t for t, a in ts)

    lo, hi = -0.9999, 1.0
    while f(hi) > 0 and hi < 1e6:
        hi *= 2
    flo, fhi = f(lo), f(hi)
    if flo * fhi > 0:
        return None
    for _ in range(200):                # bisection: slow but never diverges
        mid = (lo + hi) / 2
        fm = f(mid)
        if abs(fm) < 1e-7 or hi - lo < 1e-10:
            return mid
        if (fm > 0) == (flo > 0):
            lo, flo = mid, fm
        else:
            hi = mid
    return (lo + hi) / 2


def mirror(conn: sqlite3.Connection, flows: list[tuple[date, float]], benchmark: str, on: date) -> dict | None:
    """Put each rupee bought or sold into the benchmark at its close that day instead.

    Returns the benchmark's terminal value and XIRR on the same flows, or None
    when the benchmark has no price for some flow date.
    """
    units = 0.0
    out_flows = []
    for d, amt in sorted(flows):
        px = prices.close_on_or_before(conn, benchmark, d)
        if not px or (d - date.fromisoformat(px[0])).days > 7:
            return None
        units += -amt / px[1]           # a buy (amt < 0) adds units
        out_flows.append((d, amt))
    last = prices.close_on_or_before(conn, benchmark, on)
    if not last:
        return None
    value = units * last[1]
    return {"value": value, "xirr": xirr(out_flows + [(on, value)]), "as_of": last[0]}


def daily_returns(series: list[tuple[str, float]]) -> dict[str, float]:
    return {series[i][0]: series[i][1] / series[i - 1][1] - 1 for i in range(1, len(series)) if series[i - 1][1]}


def risk(conn: sqlite3.Connection, weights: dict[str, float], benchmark: str, on: date, days: int = 365) -> dict | None:
    """Volatility, beta and drawdown of today's weights held over the last year (rebalanced daily)."""
    start = on - timedelta(days=days)
    bench = daily_returns(metrics.adjusted(conn, benchmark, start))
    if len(bench) < 60:
        return None
    rets = {s: daily_returns(metrics.adjusted(conn, s, start)) for s in weights}
    port, bm, covered = [], [], 0.0
    for d in sorted(bench):
        num = den = 0.0
        for s, w in weights.items():
            r = rets[s].get(d)
            if r is not None:
                num += w * r
                den += w
        if den >= 0.5 * sum(weights.values()):    # skip days most of the book has no price for
            port.append(num / den)
            bm.append(bench[d])
    if len(port) < 60:
        return None
    covered = sum(w for s, w in weights.items() if len(rets[s]) >= 0.8 * len(bench)) / (sum(weights.values()) or 1)
    mp, mb = sum(port) / len(port), sum(bm) / len(bm)
    cov = sum((p - mp) * (b - mb) for p, b in zip(port, bm)) / len(port)
    var_b = sum((b - mb) ** 2 for b in bm) / len(bm)
    level, peak, mdd = 1.0, 1.0, 0.0
    for r in port:
        level *= 1 + r
        peak = max(peak, level)
        mdd = min(mdd, level / peak - 1)
    return {"vol_pct": pstdev(port) * math.sqrt(252) * 100, "bench_vol_pct": pstdev(bm) * math.sqrt(252) * 100,
            "beta": cov / var_b if var_b else None, "max_drawdown_pct": mdd * 100,
            "return_pct": (level - 1) * 100, "days": len(port), "coverage": covered}


def exposure(conn: sqlite3.Connection, values: dict[str, float]) -> dict:
    total = sum(values.values()) or 1.0
    sectors: dict[str, float] = defaultdict(float)
    for s, v in values.items():
        row = conn.execute("SELECT sector FROM securities WHERE symbol=?", (s,)).fetchone()
        sectors[(row["sector"] if row and row["sector"] else "Unclassified")] += v
    weights = sorted(((s, v / total) for s, v in values.items()), key=lambda x: -x[1])
    hhi = sum(w * w for _, w in weights)
    return {
        "sectors": sorted(((k, v / total) for k, v in sectors.items()), key=lambda x: -x[1]),
        "weights": weights,
        "top5": sum(w for _, w in weights[:5]),
        "effective_n": 1 / hhi if hhi else 0,
    }
