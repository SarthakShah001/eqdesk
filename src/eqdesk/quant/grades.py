"""Sector-relative factor grades.

For each measure, a stock's percentile among its peer group (same BSE sector;
banks together on bank measures). A factor's score is the mean percentile of
its measures, if the stock has at least half of the measures its peer group
has at all (balance-sheet measures exist only from 2025, so a backtest month
before then is graded on the rest); the letter grade comes from the
score. The overall score is the mean of the factor scores, if at least three
are available.

A peer group with fewer than `min_peers` graded stocks is too small to rank
within, so those stocks are ranked against every non-bank stock instead, and
the group says so. With only a watchlist in the store, every grade is relative
to a handful of stocks: the page shows how many peers each grade rests on.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import date

from ..config import now_ist
from .inputs import BANK, FACTORS, Panel, measures

GRADE_SCALE = [(95, "A+"), (85, "A"), (75, "A-"), (65, "B+"), (55, "B"), (45, "B-"), (35, "C+"), (25, "C"),
               (15, "C-"), (8, "D+"), (3, "D"), (0, "F")]
FACTOR_ORDER = ["valuation", "growth", "profitability", "momentum", "earnings"]


def letter(score: float | None) -> str | None:
    if score is None:
        return None
    return next(g for cut, g in GRADE_SCALE if score >= cut)


def percentiles(values: dict[str, float], higher_better: bool = True) -> dict[str, float]:
    """Mid-rank percentile (0-100) of each value; ties share a rank."""
    items = sorted(values.items(), key=lambda kv: kv[1], reverse=not higher_better)
    n = len(items)
    out: dict[str, float] = {}
    i = 0
    while i < n:
        j = i
        while j + 1 < n and items[j + 1][1] == items[i][1]:
            j += 1
        pct = ((i + j) / 2 + 0.5) / n * 100
        for k in range(i, j + 1):
            out[items[k][0]] = pct
        i = j + 1
    return out


def compute(p: Panel, as_of: date, live: bool = False, min_peers: int = 8,
            weights: dict[str, float] | None = None) -> dict[str, dict]:
    """symbol -> {factor: {score, grade, peer_group, n_peers, coverage, detail}} plus 'composite'."""
    weights = weights or {f: 1.0 for f in FACTOR_ORDER}
    meas = {s: measures(p, s, as_of, live=live) for s in p.symbols}
    group = {s: p.peer_group(s, as_of) for s in p.symbols}
    # groups too small to rank within fall back to all non-bank stocks
    members = defaultdict(list)
    for s, g in group.items():
        members[g].append(s)
    eff = {}
    for s, g in group.items():
        if len(members[g]) >= min_peers or (g == BANK and len(members[g]) >= 3):
            eff[s] = g
        else:
            eff[s] = "All stocks" if g != BANK else BANK
    pools = defaultdict(list)
    for s, g in eff.items():
        pools[g].append(s)
    pools["All stocks"] = [s for s in p.symbols if group[s] != BANK]

    result: dict[str, dict] = {s: {} for s in p.symbols}
    for factor in FACTOR_ORDER:
        for gname, syms in pools.items():
            graded = [s for s in syms if eff[s] == gname]
            if not graded:
                continue
            kind = "bank" if gname == BANK else "general"
            specs = FACTORS[factor][kind]
            pct_by_measure = {}
            for m, hib in specs:
                vals = {s: meas[s].get(m) for s in syms}
                vals = {s: v for s, v in vals.items() if v is not None}
                if len(vals) >= 2:
                    pct_by_measure[m] = percentiles(vals, hib)
            for s in graded:
                detail = {}
                got = []
                for m, _ in specs:
                    v = meas[s].get(m)
                    pc = pct_by_measure.get(m, {}).get(s)
                    detail[m] = {"value": v, "pct": pc}
                    if pc is not None:
                        got.append(pc)
                cov = len(got) / len(specs)
                score = sum(got) / len(got) if got and len(got) >= len(pct_by_measure) / 2 else None
                result[s][factor] = {"score": score, "grade": letter(score), "peer_group": gname,
                                     "n_peers": len(syms), "coverage": cov, "detail": detail}
    for s in p.symbols:
        fs = [(result[s][f]["score"], weights.get(f, 1.0)) for f in FACTOR_ORDER
              if f in result[s] and result[s][f]["score"] is not None]
        score = sum(v * w for v, w in fs) / sum(w for _, w in fs) if len(fs) >= 3 and sum(w for _, w in fs) else None
        first = next(iter(result[s].values()), {})
        result[s]["composite"] = {"score": score, "grade": letter(score), "peer_group": first.get("peer_group"),
                                  "n_peers": first.get("n_peers"), "coverage": len(fs) / len(FACTOR_ORDER),
                                  "detail": {"pe": meas[s].get("pe"), "mcap_cr": meas[s].get("mcap_cr")}}
    return result


def store(conn: sqlite3.Connection, as_of: date, res: dict[str, dict]) -> int:
    now = now_ist().isoformat()
    conn.execute("DELETE FROM grades WHERE as_of=?", (as_of.isoformat(),))
    n = 0
    for s, facs in res.items():
        for f, r in facs.items():
            conn.execute("INSERT INTO grades VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (as_of.isoformat(), s, f, r["score"], r["grade"], r["peer_group"], r["n_peers"],
                          r["coverage"], json.dumps(r["detail"], default=float), now))
            n += 1
    conn.commit()
    return n


def universe_for(conn: sqlite3.Connection, lists: list[str]) -> list[str]:
    q = ",".join("?" * len(lists))
    return [r[0] for r in conn.execute(
        f"SELECT DISTINCT symbol FROM universe_members WHERE list IN ({q}) ORDER BY symbol", lists)]


def run(conn: sqlite3.Connection, cfg, as_of: date | None = None) -> dict:
    as_of = as_of or now_ist().date()
    lists = list(cfg.get("grades.lists", ["liquid500", "nifty500", "watchlist", "holdings"]) or [])
    syms = universe_for(conn, lists)
    from datetime import timedelta

    p = Panel(conn, syms, price_start=as_of - timedelta(days=420))
    res = compute(p, as_of, live=True, min_peers=int(cfg.get("grades.min_peers", 8)),
                  weights=cfg.get("grades.weights"))
    n = store(conn, as_of, res)
    graded = sum(1 for s in res.values() if s["composite"]["score"] is not None)
    return {"symbols": len(syms), "graded": graded, "rows": n, "as_of": as_of.isoformat()}


def latest_for(conn: sqlite3.Connection, symbol: str) -> dict[str, sqlite3.Row]:
    row = conn.execute("SELECT MAX(as_of) FROM grades WHERE symbol=?", (symbol,)).fetchone()
    if not row or not row[0]:
        return {}
    return {r["factor"]: r for r in conn.execute("SELECT * FROM grades WHERE symbol=? AND as_of=?", (symbol, row[0]))}


def latest_table(conn: sqlite3.Connection) -> tuple[str | None, dict[str, dict[str, sqlite3.Row]]]:
    row = conn.execute("SELECT MAX(as_of) FROM grades").fetchone()
    if not row or not row[0]:
        return None, {}
    out: dict[str, dict] = defaultdict(dict)
    for r in conn.execute("SELECT * FROM grades WHERE as_of=?", (row[0],)):
        out[r["symbol"]][r["factor"]] = r
    return row[0], dict(out)
