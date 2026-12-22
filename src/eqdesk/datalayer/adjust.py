"""Split and bonus adjustment of daily prices.

A 10-to-2 split or a 1:1 bonus makes the raw price drop on the ex-date
without anyone losing money. Returns and charts need prices adjusted for it.

It isn't documented clearly whether Kite's daily candles come adjusted, and
it may differ by stock or period, so this module checks each event: if the
close on the ex-date sits near previous close x factor, the raw jump is in
the data and gets adjusted out; if it sits near the previous close, the
source already adjusted it. Anything else is marked 'unclear' and left alone.
"""

from __future__ import annotations

import math
import sqlite3
from datetime import date

from ..config import now_ist
from . import prices


def factor_for(action: sqlite3.Row | dict) -> float | None:
    """Price multiplier for days before the ex-date (e.g. 0.2 for a 10->2 split, 0.5 for a 1:1 bonus)."""
    a, b = action["ratio_from"], action["ratio_to"]
    if not a or not b:
        return None
    if action["kind"] == "split":
        return b / a                       # face value from a to b: shares x a/b
    if action["kind"] == "bonus":
        return b / (a + b)                 # a new shares for every b held
    return None


def classify(observed: float | None, factor: float) -> str:
    if observed is None or observed <= 0:
        return "no_data"
    d_raw = abs(math.log(observed) - math.log(factor))    # distance from "jump present"
    d_adj = abs(math.log(observed))                       # distance from "already adjusted"
    # a stock can move ~20% on its own on any day; demand a clear winner
    if d_raw < 0.2 and d_raw < d_adj:
        return "applied"
    if d_adj < 0.2 and d_adj < d_raw:
        return "already_adjusted"
    return "unclear"


def check_symbol(conn: sqlite3.Connection, symbol: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM corporate_actions WHERE symbol=? AND kind IN ('split','bonus') ORDER BY ex_date", (symbol,)
    ).fetchall()
    out = []
    now = now_ist().isoformat()
    for a in rows:
        f = factor_for(a)
        if not f or f >= 1:
            continue
        ex = date.fromisoformat(a["ex_date"])
        before = prices.close_on_or_before(conn, symbol, ex, strict=True)
        on = prices.close_on_or_after(conn, symbol, ex)
        observed = on[1] / before[1] if before and on and (ex - date.fromisoformat(before[0])).days <= 7 else None
        status = classify(observed, f)
        conn.execute(
            """INSERT INTO price_adjustments (action_id, symbol, ex_date, factor, observed_ratio, status, checked_at)
               VALUES (?,?,?,?,?,?,?) ON CONFLICT(action_id) DO UPDATE SET factor=excluded.factor,
               observed_ratio=excluded.observed_ratio, status=excluded.status, checked_at=excluded.checked_at""",
            (a["id"], symbol, a["ex_date"], f, observed, status, now),
        )
        out.append({"ex_date": a["ex_date"], "kind": a["kind"], "factor": f, "observed": observed, "status": status})
    conn.commit()
    return out


def check_all(conn: sqlite3.Connection) -> dict[str, int]:
    syms = [r[0] for r in conn.execute(
        "SELECT DISTINCT symbol FROM corporate_actions WHERE kind IN ('split','bonus') AND symbol IS NOT NULL")]
    counts: dict[str, int] = {}
    for s in syms:
        for r in check_symbol(conn, s):
            counts[r["status"]] = counts.get(r["status"], 0) + 1
    return counts


def adjusted_closes(conn: sqlite3.Connection, symbol: str, start: date | None = None,
                    end: date | None = None) -> list[tuple[str, float]]:
    """Closes with every 'applied' split/bonus adjusted out (latest prices unchanged)."""
    raw = prices.closes(conn, symbol, start, end)
    adj = conn.execute(
        "SELECT ex_date, factor FROM price_adjustments WHERE symbol=? AND status='applied' ORDER BY ex_date", (symbol,)
    ).fetchall()
    if not adj:
        return raw
    out = []
    for d, c in raw:
        mult = 1.0
        for a in adj:
            if d < a["ex_date"]:
                mult *= a["factor"]
        out.append((d, c * mult))
    return out


def clean_history(series: list[tuple[str, float]], max_up: float = 0.8, max_down: float = 0.5
                  ) -> list[tuple[str, float]]:
    """Drop everything up to the last impossible one-day move in a split-adjusted series.

    Most Indian stocks have daily price bands of 20% or less, so a one-day rise over 80% or fall over 50%
    is practically always a data artifact rather than a trade.

    Such jumps are data artifacts (a listing-day or demerger price, a reused symbol, a missed corporate
    action): 31 of the liquid 500 had one in Dec 2026, e.g. +198,900% in one day. Keeping only the
    history after the last one loses a little real data in rare cases and removes garbage everywhere else."""
    cut = 0
    for i in range(1, len(series)):
        a, b = series[i - 1][1], series[i][1]
        if a and b and (b / a - 1 > max_up or 1 - b / a > max_down):
            cut = i
    return series[cut:]
