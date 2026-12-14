"""Per-stock numbers computed from the store: returns, trailing EPS, P/E, yield.

Everything takes an `as_of` date and only uses data known by then, so the same
functions serve today's stock page and stage 6's point-in-time backtests.
"""

from __future__ import annotations

import sqlite3
from bisect import bisect_right
from datetime import date, timedelta
from statistics import median

from .datalayer import adjust, fundamentals as fund

PERIODS = {"1M": 30, "3M": 91, "6M": 182, "1Y": 365, "3Y": 365 * 3, "5Y": 365 * 5}


def _at_or_before(series: list[tuple[str, float]], d: date) -> tuple[str, float] | None:
    dates = [x[0] for x in series]
    i = bisect_right(dates, d.isoformat())
    return series[i - 1] if i else None


def returns(series: list[tuple[str, float]], as_of: date | None = None) -> dict[str, float | None]:
    """Price returns in % (annualised for 3Y and 5Y) from an adjusted close series."""
    if not series:
        return {k: None for k in PERIODS}
    end = _at_or_before(series, as_of) if as_of else series[-1]
    if not end:
        return {k: None for k in PERIODS}
    end_d = date.fromisoformat(end[0])
    first_d = date.fromisoformat(series[0][0])
    out: dict[str, float | None] = {}
    for k, days in PERIODS.items():
        start_d = end_d - timedelta(days=days)
        if start_d < first_d - timedelta(days=5):
            out[k] = None
            continue
        start = _at_or_before(series, start_d) or series[0]
        r = end[1] / start[1]
        years = days / 365
        out[k] = (r ** (1 / years) - 1) * 100 if years > 1.5 else (r - 1) * 100
    return out


def range_52w(series: list[tuple[str, float]]) -> dict[str, float] | None:
    if not series:
        return None
    end_d = date.fromisoformat(series[-1][0])
    window = [c for d, c in series if date.fromisoformat(d) > end_d - timedelta(days=365)]
    hi, lo = max(window), min(window)
    last = series[-1][1]
    return {"high": hi, "low": lo, "from_high_pct": (last / hi - 1) * 100, "from_low_pct": (last / lo - 1) * 100}


def moving_average(series: list[tuple[str, float]], n: int) -> list[tuple[str, float]]:
    out, acc = [], 0.0
    for i, (d, c) in enumerate(series):
        acc += c
        if i >= n:
            acc -= series[i - n][1]
        if i >= n - 1:
            out.append((d, acc / n))
    return out


def eps_ttm(conn: sqlite3.Connection, symbol: str, as_of: date | None = None) -> tuple[float, str] | None:
    """Trailing EPS known on `as_of`: the last four quarters if they are consecutive, else the last FY.

    Returns (eps, how) where how is 'ttm' or 'fy <period_end>'. Quarterly EPS is
    not adjusted for later splits/bonuses here; P/E is computed from prices on
    the same basis (see pe_now).
    """
    qs = fund.latest(conn, symbol, "eps", "Q", as_of=as_of, limit=4)
    if len(qs) == 4 and all(r["value"] is not None for r in qs):
        ends = [date.fromisoformat(r["period_end"]) for r in qs]
        if all(70 <= (ends[i] - ends[i + 1]).days <= 110 for i in range(3)):
            return sum(r["value"] for r in qs), "ttm"
    fy = fund.latest(conn, symbol, "eps", "FY", as_of=as_of, limit=1)
    if fy and fy[0]["value"] is not None:
        return fy[0]["value"], f"fy {fy[0]['period_end'][:7]}"
    return None


def _unadjusted_close(conn: sqlite3.Connection, symbol: str, d: date) -> tuple[str, float] | None:
    from .datalayer import prices

    return prices.close_on_or_before(conn, symbol, d)


def pe_now(conn: sqlite3.Connection, symbol: str, as_of: date | None = None) -> dict | None:
    as_of = as_of or date.today()
    e = eps_ttm(conn, symbol, as_of)
    px = _unadjusted_close(conn, symbol, as_of)
    if not e or not px or e[0] <= 0:
        return {"pe": None, "eps": e[0] if e else None, "basis": e[1] if e else None,
                "price": px[1] if px else None} if (e or px) else None
    return {"pe": px[1] / e[0], "eps": e[0], "basis": e[1], "price": px[1]}


def pe_history(conn: sqlite3.Connection, symbol: str, months: int = 60, as_of: date | None = None) -> list[tuple[str, float]]:
    """Month-end P/E using only EPS known at each month end (point in time)."""
    as_of = as_of or date.today()
    out = []
    y, m = as_of.year, as_of.month
    for _ in range(months):
        me = date(y, m, 1) - timedelta(days=1)
        v = pe_now(conn, symbol, me)
        if v and v.get("pe"):
            out.append((me.isoformat(), v["pe"]))
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return sorted(out)


def percentile_rank(values: list[float], x: float) -> float | None:
    if not values:
        return None
    return sum(1 for v in values if v <= x) / len(values) * 100


def sector_pe(conn: sqlite3.Connection, symbol: str, as_of: date | None = None) -> dict | None:
    """Median P/E of the stock's sector peers (same `securities.sector`, excluding itself) with a positive P/E."""
    row = conn.execute("SELECT sector FROM securities WHERE symbol=?", (symbol,)).fetchone()
    if not row or not row[0]:
        return None
    peers = [r[0] for r in conn.execute("SELECT symbol FROM securities WHERE sector=? AND symbol<>?", (row[0], symbol))]
    pes = []
    for p in peers:
        v = pe_now(conn, p, as_of)
        if v and v.get("pe") and v["pe"] > 0:
            pes.append(v["pe"])
    if len(pes) < 3:
        return {"sector": row[0], "median": None, "n": len(pes)}
    return {"sector": row[0], "median": median(pes), "n": len(pes)}


def dividend_yield(conn: sqlite3.Connection, symbol: str, as_of: date | None = None) -> dict | None:
    as_of = as_of or date.today()
    rows = conn.execute(
        "SELECT ex_date, amount FROM corporate_actions WHERE symbol=? AND kind='dividend' AND amount IS NOT NULL "
        "AND ex_date > ? AND ex_date <= ?",
        (symbol, (as_of - timedelta(days=365)).isoformat(), as_of.isoformat()),
    ).fetchall()
    px = _unadjusted_close(conn, symbol, as_of)
    if not px:
        return None
    total = sum(r["amount"] for r in rows)
    return {"dps_12m": total, "yield_pct": total / px[1] * 100 if total else 0.0, "count": len(rows)}


def fy_label(d: date) -> str:
    """Indian financial year (April to March) containing d, e.g. FY25-26."""
    fy_end = d.year + 1 if d.month >= 4 else d.year
    return f"FY{str(fy_end - 1)[2:]}-{str(fy_end)[2:]}"


def fy_start(d: date) -> date:
    return date(d.year if d.month >= 4 else d.year - 1, 4, 1)


def dividends_by_fy(conn: sqlite3.Connection, symbol: str, years: int = 6) -> list[tuple[str, float]]:
    """Dividend per share by Indian financial year (April to March), by ex-date."""
    totals: dict[str, float] = {}
    for r in conn.execute("SELECT ex_date, amount FROM corporate_actions WHERE symbol=? AND kind='dividend' "
                          "AND amount IS NOT NULL", (symbol,)):
        key = fy_label(date.fromisoformat(r["ex_date"]))
        totals[key] = totals.get(key, 0.0) + r["amount"]
    return sorted(totals.items())[-years:]


def adjusted(conn: sqlite3.Connection, symbol: str, start: date | None = None) -> list[tuple[str, float]]:
    return adjust.adjusted_closes(conn, symbol, start)
