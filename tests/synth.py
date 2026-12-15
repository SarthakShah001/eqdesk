"""A synthetic universe for grades and UI tests: known growth, margins, trends and prices."""

from __future__ import annotations

import math
from datetime import date, timedelta

from eqdesk import universe
from eqdesk.datalayer import fundamentals as fund
from eqdesk.datalayer import prices


def quarter_ends(last: date, n: int) -> list[date]:
    out = []
    y, m = last.year, last.month
    for _ in range(n):
        out.append(date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1))
        m -= 3
        if m <= 0:
            m += 12
            y -= 1
    return out          # newest first


def add_stock(conn, sym: str, sector: str, today: date, growth: float, margin: float, trend: float,
              pe: float, bank: bool = False, quarters: int = 16, base_rev: float = 1000.0, shares_cr: float = 10.0):
    """growth: yearly revenue growth (0.2 = 20%); margin: EBITDA margin; trend: yearly price drift."""
    universe.upsert_security(conn, sym, name=f"{sym} Ltd", sector=sector)
    conn.execute("INSERT OR IGNORE INTO universe_members (list, symbol, added_at) VALUES ('nifty500', ?, ?)",
                 (sym, today.isoformat()))
    rows = []
    ends = quarter_ends(date(2026, 9, 30), quarters)
    for k, pe_end in enumerate(ends):
        rev = base_rev * (1 + growth) ** (-k / 4)
        np_ = rev * margin * 0.6
        eps = np_ / shares_cr
        known = (pe_end + timedelta(days=46)).isoformat() + "T00:00:00+05:30"
        vals = {"revenue": rev, "net_profit": np_, "eps": eps, "pbt": np_ / 0.75}
        if bank:
            vals.update({"interest_earned": rev, "interest_expended": rev * 0.55, "nii": rev * 0.45,
                         "expenses": rev * 0.75, "other_income": rev * 0.1, "gnpa_pct": 3 - margin * 5,
                         "nnpa_pct": 1 - margin, "roa_pct": margin})
        else:
            vals.update({"ebitda": rev * margin, "opm_pct": margin * 100})
        for m, v in vals.items():
            rows.append(fund.FundamentalRow(sym, pe_end.isoformat(), "Q", "standalone", m, v, fund.METRICS[m],
                                            "bse_results", known))
    fund.store_rows(conn, rows)
    # price: today's level set by P/E on TTM EPS, history by the trend
    ttm_eps = sum(base_rev * (1 + growth) ** (-k / 4) * margin * 0.6 / shares_cr for k in range(4))
    p_now = pe * ttm_eps
    candles = []
    d = today - timedelta(days=500)
    while d <= today:
        if d.weekday() < 5:
            t = (today - d).days / 365
            wobble = 1 + 0.01 * math.sin((today - d).days / 7)
            candles.append({"date": d.isoformat(), "close": p_now * (1 + trend) ** (-t) * wobble})
        d += timedelta(days=1)
    prices.store_candles(conn, sym, candles)
    conn.commit()


def build(conn, today: date):
    """12 IT stocks (one clear leader per factor), 2 in a tiny sector, 4 banks."""
    it = [
        # sym, growth, margin, trend, pe
        ("FASTGROW", 0.45, 0.20, 0.10, 45),
        ("CHEAPCO", 0.05, 0.18, 0.00, 6),
        ("RICHMARG", 0.08, 0.45, 0.05, 30),
        ("ROCKET", 0.10, 0.20, 0.90, 35),
        ("LAGGARD", -0.10, 0.05, -0.40, 60),
    ] + [(f"ITCO{i}", 0.05 + i * 0.02, 0.15 + i * 0.01, 0.05 * i, 20 + i) for i in range(7)]
    for sym, g, m, t, pe in it:
        add_stock(conn, sym, "Information Technology", today, g, m, t, pe)
    add_stock(conn, "TINYA", "Tiny Sector", today, 0.2, 0.2, 0.2, 20)
    add_stock(conn, "TINYB", "Tiny Sector", today, 0.0, 0.1, 0.0, 20)
    for i, (sym, roa) in enumerate((("GOODBANK", 0.5), ("OKBANK", 0.3), ("MEHBANK", 0.2), ("BADBANK", 0.05))):
        add_stock(conn, sym, "Financial Services", today, 0.15 - i * 0.04, roa, 0.2 - i * 0.1, 12 + i, bank=True)
