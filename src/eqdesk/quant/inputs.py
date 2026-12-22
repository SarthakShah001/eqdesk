"""Point-in-time inputs for the factor grades.

Panel loads every fundamentals row and price for a set of stocks once, so a
backtest over hundreds of stocks and month-ends needs no further queries.
Everything is read "as known on" a date: a quarter counts only from its
known_at, a price only from its trading day.

Each stock is measured on one basis (consolidated if it has enough
consolidated quarters, else standalone), so growth never compares a
consolidated quarter with a standalone one.

Market cap: price x shares, with shares = net profit / EPS of the latest
known quarter. A split between that quarter and the date skews it until the
next quarter; that is a known limit of free data.
"""

from __future__ import annotations

import bisect
import sqlite3
import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

from ..datalayer import adjust

BANK = "Banks"


@dataclass
class Period:
    end: str
    value: float | None
    known_at: str      # date part only, YYYY-MM-DD
    rank: int


@dataclass
class StockData:
    symbol: str
    # (metric, period_type, basis) -> period_end -> best-ranked Period
    fund: dict = field(default_factory=lambda: defaultdict(dict))
    adj_dates: list = field(default_factory=list)
    adj_close: list = field(default_factory=list)
    raw_dates: list = field(default_factory=list)
    raw_close: list = field(default_factory=list)
    sector: str | None = None
    profile: dict = field(default_factory=dict)


class Panel:
    def __init__(self, conn: sqlite3.Connection, symbols: list[str], price_start: date | None = None):
        self.symbols = list(symbols)
        self.data: dict[str, StockData] = {s: StockData(s) for s in self.symbols}
        if not self.symbols:
            return
        ranks = {r[0]: r[1] for r in conn.execute("SELECT source, rank FROM fundamentals_source_rank")}
        q = ",".join("?" * len(self.symbols))
        for r in conn.execute(f"SELECT symbol, period_end, period_type, basis, metric, value, source, known_at "
                              f"FROM fundamentals WHERE symbol IN ({q})", self.symbols):
            sd = self.data[r[0]]
            key = (r[4], r[2], r[3])
            p = Period(r[1], r[5], r[7][:10], ranks.get(r[6], 999))
            cur = sd.fund[key].get(r[1])
            if cur is None or p.rank < cur.rank:
                sd.fund[key][r[1]] = p
        for r in conn.execute(f"SELECT s.symbol, COALESCE(p.sector, s.sector), p.pb, p.roe_pct, p.pe, p.mcap_cr "
                              f"FROM securities s LEFT JOIN stock_profile p ON p.symbol=s.symbol "
                              f"WHERE s.symbol IN ({q})", self.symbols):
            sd = self.data[r[0]]
            sd.sector = r[1]
            sd.profile = {"pb": r[2], "roe_pct": r[3], "pe": r[4], "mcap_cr": r[5]}
        for s in self.symbols:
            sd = self.data[s]
            for d, c in adjust.clean_history(adjust.adjusted_closes(conn, s, price_start)):
                sd.adj_dates.append(d)
                sd.adj_close.append(c)
            params = [s] + ([price_start.isoformat()] if price_start else [])
            for d, c in conn.execute("SELECT date, close FROM prices_daily WHERE symbol=?"
                                     + (" AND date>=?" if price_start else "") + " ORDER BY date", params):
                sd.raw_dates.append(d)
                sd.raw_close.append(c)

    # ---------------------------------------------------------- reading as of a date

    def periods(self, sym: str, metric: str, ptype: str, basis: str, as_of: date) -> list[Period]:
        """Known periods, newest first."""
        cut = as_of.isoformat()
        rows = self.data[sym].fund.get((metric, ptype, basis), {})
        return sorted((p for p in rows.values() if p.known_at <= cut), key=lambda p: p.end, reverse=True)

    def basis(self, sym: str, as_of: date, need: int = 8) -> str | None:
        for b in ("consolidated", "standalone", "unknown"):
            if len(self.periods(sym, "revenue", "Q", b, as_of)) >= need:
                return b
        for b in ("consolidated", "standalone", "unknown"):
            if self.periods(sym, "revenue", "Q", b, as_of):
                return b
        return None

    def quarters(self, sym: str, metric: str, basis: str, as_of: date, n: int) -> list[float] | None:
        """Last n quarterly values, newest first, only if consecutive and all present."""
        ps = self.periods(sym, metric, "Q", basis, as_of)[:n]
        if len(ps) < n or any(p.value is None for p in ps):
            return None
        ends = [date.fromisoformat(p.end) for p in ps]
        if any(not 70 <= (ends[i] - ends[i + 1]).days <= 110 for i in range(len(ends) - 1)):
            return None
        return [p.value for p in ps]

    def ttm(self, sym: str, metric: str, basis: str, as_of: date, lag: int = 0) -> float | None:
        q = self.quarters(sym, metric, basis, as_of, 4 + lag)
        return sum(q[lag:lag + 4]) if q else None

    def latest_value(self, sym: str, metric: str, basis: str, as_of: date) -> float | None:
        ps = self.periods(sym, metric, "Q", basis, as_of)
        return ps[0].value if ps else None

    def balance(self, sym: str, metric: str, basis: str, as_of: date, max_age: int = 400) -> float | None:
        """Latest balance-sheet value known on as_of, on this basis or else the other, not older than max_age days."""
        for b in (basis, "consolidated", "standalone"):
            ps = self.periods(sym, metric, "BS", b, as_of)
            if ps and ps[0].value is not None and (as_of - date.fromisoformat(ps[0].end)).days <= max_age:
                return ps[0].value
        return None

    def flow_ttm(self, sym: str, metric: str, basis: str, as_of: date) -> float | None:
        """Trailing twelve months of a cash-flow line filed only as half-year and full-year totals:
        the last full year, rolled forward by the latest half (H + FY - same H a year earlier)."""
        for b in (basis, "consolidated", "standalone"):
            fy = self.periods(sym, metric, "FY", b, as_of)
            if not fy or fy[0].value is None:
                continue
            fy_end = date.fromisoformat(fy[0].end)
            val, end = fy[0].value, fy_end
            hs = {p.end: p.value for p in self.periods(sym, metric, "H", b, as_of)}
            if hs:
                h_end = max(hs)
                hd = date.fromisoformat(h_end)
                prev = hs.get(hd.replace(year=hd.year - 1).isoformat())
                if hd > fy_end and hs[h_end] is not None and prev is not None:
                    val, end = hs[h_end] + fy[0].value - prev, hd
            if (as_of - end).days <= 400:
                return val
        return None

    def _at(self, dates: list, closes: list, d: date) -> float | None:
        i = bisect.bisect_right(dates, d.isoformat()) - 1
        if i < 0 or (d - date.fromisoformat(dates[i])).days > 10:
            return None
        return closes[i]

    def price(self, sym: str, d: date, adjusted: bool = True) -> float | None:
        sd = self.data[sym]
        return self._at(sd.adj_dates, sd.adj_close, d) if adjusted else self._at(sd.raw_dates, sd.raw_close, d)

    def is_bank(self, sym: str, as_of: date) -> bool:
        return any(self.periods(sym, "interest_earned", "Q", b, as_of) for b in ("standalone", "consolidated"))

    def peer_group(self, sym: str, as_of: date) -> str:
        return BANK if self.is_bank(sym, as_of) else (self.data[sym].sector or "Unclassified")


# ------------------------------------------------------------------ measures


def _growth(now: float | None, before: float | None) -> float | None:
    if now is None or before is None or before <= 0:
        return None
    return (now / before - 1) * 100


def _ret(p: Panel, sym: str, d: date, days_back: int, skip: int = 0) -> float | None:
    end = p.price(sym, d - timedelta(days=skip))
    start = p.price(sym, d - timedelta(days=days_back))
    if end is None or start is None or start <= 0:
        return None
    return (end / start - 1) * 100


def measures(p: Panel, sym: str, as_of: date, live: bool = False) -> dict[str, float | None]:
    """Every input for every factor, as known on as_of. live=True adds BSE's current-only figures (P/B, ROE)."""
    out: dict[str, float | None] = {}
    b = p.basis(sym, as_of)
    bank = p.is_bank(sym, as_of)
    px_raw = p.price(sym, as_of, adjusted=False)
    if b:
        rev, rev_1y = p.ttm(sym, "revenue", b, as_of), p.ttm(sym, "revenue", b, as_of, lag=4)
        np_, np_1y = p.ttm(sym, "net_profit", b, as_of), p.ttm(sym, "net_profit", b, as_of, lag=4)
        eps, eps_1y = p.ttm(sym, "eps", b, as_of), p.ttm(sym, "eps", b, as_of, lag=4)
        if eps is None and b == "consolidated":      # consolidated EPS is often blank on BSE
            eps, eps_1y = p.ttm(sym, "eps", "standalone", as_of), p.ttm(sym, "eps", "standalone", as_of, lag=4)
        # shares from the latest quarter: net profit (crore) / EPS (rupees)
        shares = None
        for bb in (b, "standalone"):
            npq, epsq = p.latest_value(sym, "net_profit", bb, as_of), p.latest_value(sym, "eps", bb, as_of)
            if npq and epsq and abs(epsq) > 0.01 and npq / epsq > 0:
                shares = npq * 1e7 / epsq
                break
        mcap = px_raw * shares / 1e7 if px_raw and shares else None
        out["mcap_cr"] = mcap
        out["pe"] = px_raw / eps if px_raw and eps and eps > 0 else None
        # valuation: yields, so cheaper = higher and losses rank last rather than vanish
        out["earnings_yield"] = (np_ / mcap * 100) if np_ is not None and mcap else None
        out["sales_yield"] = (rev / mcap * 100) if rev and mcap else None
        # growth
        out["revenue_growth"] = _growth(rev, rev_1y)
        out["profit_growth"] = _growth(np_, np_1y)
        out["eps_growth"] = _growth(eps, eps_1y)
        q5 = p.quarters(sym, "revenue", b, as_of, 5)
        out["revenue_growth_q"] = _growth(q5[0], q5[4]) if q5 else None
        rev_3y = p.ttm(sym, "revenue", b, as_of, lag=12)
        out["revenue_cagr_3y"] = ((rev / rev_3y) ** (1 / 3) - 1) * 100 if rev and rev_3y and rev_3y > 0 else None
        # earnings trend (stand-in for analyst revisions, which need paid estimates)
        q6 = p.quarters(sym, "net_profit", b, as_of, 6)
        if q6:
            g0, g1 = _growth(q6[0], q6[4]), _growth(q6[1], q6[5])
            out["profit_growth_q"] = g0
            out["profit_accel"] = (g0 - g1) if g0 is not None and g1 is not None else None
        q8 = p.quarters(sym, "net_profit", b, as_of, 8)
        out["profit_up_quarters"] = sum(1 for i in range(4) if q8[i] > q8[i + 4]) if q8 else None
        if bank:
            nii, nii_1y = p.ttm(sym, "nii", b, as_of), p.ttm(sym, "nii", b, as_of, lag=4)
            if nii is None:
                nii, nii_1y = p.ttm(sym, "nii", "standalone", as_of), p.ttm(sym, "nii", "standalone", as_of, lag=4)
            out["nii_growth"] = _growth(nii, nii_1y)
            for m in ("gnpa_pct", "nnpa_pct", "roa_pct"):
                out[m] = p.latest_value(sym, m, "standalone", as_of)
            opex = p.ttm(sym, "expenses", "standalone", as_of)
            int_exp = p.ttm(sym, "interest_expended", "standalone", as_of)
            oi = p.ttm(sym, "other_income", "standalone", as_of)
            if opex is not None and int_exp is not None and nii:
                out["cost_income"] = (opex - int_exp) / (nii + (oi or 0)) * 100
        else:
            ebitda, ebitda_1y = p.ttm(sym, "ebitda", b, as_of), p.ttm(sym, "ebitda", b, as_of, lag=4)
            out["ebitda_growth"] = _growth(ebitda, ebitda_1y)
            out["ebitda_yield"] = (ebitda / mcap * 100) if ebitda is not None and mcap else None
            out["opm"] = ebitda / rev * 100 if ebitda is not None and rev else None
            opms = p.quarters(sym, "opm_pct", b, as_of, 8)
            out["opm_stability"] = -statistics.pstdev(opms) if opms else None
        out["npm"] = np_ / rev * 100 if np_ is not None and rev else None
        # balance sheet and cash flow (BSE XBRL filings, March 2025 on)
        equity = p.balance(sym, "total_equity", b, as_of)
        if equity is not None and equity > 0:
            out["roe_bs"] = np_ / equity * 100 if np_ is not None else None
            out["book_yield_bs"] = equity / mcap * 100 if mcap else None
            if not bank:
                debt = p.balance(sym, "total_debt", b, as_of)
                if debt is not None:
                    out["debt_equity"] = debt / equity
                    pbt, fin = p.ttm(sym, "pbt", b, as_of), p.ttm(sym, "interest", b, as_of)
                    if pbt is not None:
                        out["roce"] = (pbt + (fin or 0)) / (equity + debt) * 100
        if not bank:
            cfo, capex = p.flow_ttm(sym, "cfo", b, as_of), p.flow_ttm(sym, "capex", b, as_of)
            if cfo is not None and np_ is not None and np_ > 0:
                out["cash_conversion"] = min(cfo / np_ * 100, 100.0)   # profits fully backed by cash; more earns nothing
            if cfo is not None and capex is not None and mcap:
                out["fcf_yield"] = (cfo - capex) / mcap * 100
    # momentum, on split-adjusted prices
    out["ret_12_1"] = _ret(p, sym, as_of, 365, skip=30)
    out["ret_6m"] = _ret(p, sym, as_of, 182)
    out["ret_3m"] = _ret(p, sym, as_of, 91)
    sd = p.data[sym]
    i = bisect.bisect_right(sd.adj_dates, as_of.isoformat())
    window = sd.adj_close[max(0, i - 200):i]
    out["vs_200dma"] = (window[-1] / (sum(window) / len(window)) - 1) * 100 if len(window) >= 150 else None
    # P/B and ROE: BSE's current figures when grading today, else from the filed balance sheet
    prof = sd.profile if live else {}
    out["book_yield"] = 100 / prof["pb"] if prof.get("pb") else out.get("book_yield_bs")
    out["roe"] = prof.get("roe_pct") if prof.get("roe_pct") is not None else out.get("roe_bs")
    return out


# factor -> [(measure, higher_is_better)] for each kind of company
FACTORS: dict[str, dict[str, list[tuple[str, bool]]]] = {
    "valuation": {
        "general": [("earnings_yield", True), ("sales_yield", True), ("ebitda_yield", True), ("book_yield", True),
                    ("fcf_yield", True)],
        "bank": [("earnings_yield", True), ("book_yield", True), ("sales_yield", True)],
    },
    "growth": {
        "general": [("revenue_growth", True), ("ebitda_growth", True), ("eps_growth", True), ("revenue_growth_q", True),
                    ("revenue_cagr_3y", True)],
        "bank": [("nii_growth", True), ("profit_growth", True), ("eps_growth", True), ("revenue_growth", True)],
    },
    "profitability": {
        "general": [("opm", True), ("npm", True), ("roe", True), ("opm_stability", True), ("roce", True),
                    ("cash_conversion", True), ("debt_equity", False)],
        "bank": [("roa_pct", True), ("roe", True), ("gnpa_pct", False), ("nnpa_pct", False), ("cost_income", False)],
    },
    "momentum": {
        "general": [("ret_12_1", True), ("ret_6m", True), ("ret_3m", True), ("vs_200dma", True)],
        "bank": [("ret_12_1", True), ("ret_6m", True), ("ret_3m", True), ("vs_200dma", True)],
    },
    "earnings": {
        "general": [("profit_growth_q", True), ("profit_accel", True), ("profit_up_quarters", True)],
        "bank": [("profit_growth_q", True), ("profit_accel", True), ("profit_up_quarters", True)],
    },
}

FACTOR_LABELS = {"valuation": "Valuation", "growth": "Growth", "profitability": "Profitability",
                 "momentum": "Momentum", "earnings": "Earnings trend", "composite": "Overall"}

MEASURE_LABELS = {
    "earnings_yield": "Earnings yield %", "sales_yield": "Sales / market cap %", "ebitda_yield": "EBITDA / market cap %",
    "book_yield": "Book / price %", "revenue_growth": "Revenue growth TTM %", "ebitda_growth": "EBITDA growth TTM %",
    "eps_growth": "EPS growth TTM %", "revenue_growth_q": "Revenue growth, latest quarter YoY %",
    "revenue_cagr_3y": "Revenue CAGR 3y %", "nii_growth": "NII growth TTM %", "profit_growth": "Profit growth TTM %",
    "opm": "EBITDA margin TTM %", "npm": "Net margin TTM %", "roe": "ROE %", "opm_stability": "Margin stability",
    "roa_pct": "ROA % (quarter)", "gnpa_pct": "Gross NPA %", "nnpa_pct": "Net NPA %", "cost_income": "Cost / income %",
    "ret_12_1": "Return 12m ex last month %", "ret_6m": "Return 6m %", "ret_3m": "Return 3m %",
    "vs_200dma": "Price vs 200-day average %", "profit_growth_q": "Profit growth, latest quarter YoY %",
    "profit_accel": "Change in profit growth, pts", "profit_up_quarters": "Quarters of YoY profit growth (of 4)",
    "pe": "P/E", "mcap_cr": "Market cap ₹ cr",
    "roce": "ROCE % (TTM, latest balance sheet)", "debt_equity": "Debt / equity", "cash_conversion":
    "Operating cash flow / net profit % (capped at 100)", "fcf_yield": "Free cash flow / market cap %",
    "roe_bs": "ROE % (TTM, latest balance sheet)", "book_yield_bs": "Book / market cap %",
}
