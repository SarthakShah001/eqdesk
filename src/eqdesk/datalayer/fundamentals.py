"""Fundamentals: one store, many sources.

Every source turns its data into FundamentalRow values with the canonical
metric names below and writes through store_rows. Sources are ranked
(fundamentals_source_rank); readers take the best-ranked value for each
number. To add a paid source later, write one class with a `name` and a
`fetch(symbol, bse_code)` method (or export a CSV in the long format that
import_csv reads), and give it a rank above the free ones.

Point in time: known_at is the date a number became public. When a source
doesn't say, it's the first time we saw the number, which is later than the
true filing date; backtests then use it late, never early.
"""

from __future__ import annotations

import csv
import re
import sqlite3
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable, Protocol

from ..config import now_ist

# canonical metric -> unit. Extend freely; long form needs no migration.
METRICS: dict[str, str] = {
    "revenue": "inr_cr", "other_income": "inr_cr", "total_income": "inr_cr", "expenses": "inr_cr",
    "ebitda": "inr_cr", "operating_profit": "inr_cr", "depreciation": "inr_cr", "interest": "inr_cr",
    "pbt": "inr_cr", "tax": "inr_cr", "net_profit": "inr_cr", "eps": "inr", "cash_eps": "inr",
    "opm_pct": "pct", "npm_pct": "pct",
    "total_assets": "inr_cr", "total_equity": "inr_cr", "total_debt": "inr_cr", "cash": "inr_cr",
    "cfo": "inr_cr", "capex": "inr_cr", "shares_outstanding": "count", "dividend_per_share": "inr",
    # banks and NBFCs
    "nii": "inr_cr", "nim_pct": "pct", "gnpa_pct": "pct", "nnpa_pct": "pct", "deposits": "inr_cr",
    "advances": "inr_cr", "casa_pct": "pct", "car_pct": "pct",
    # stage 6: full results lines from BSE
    "interest_earned": "inr_cr", "interest_expended": "inr_cr", "employee_cost": "inr_cr", "exceptional": "inr_cr",
    "provisions": "inr_cr", "equity_capital": "inr_cr", "reserves": "inr_cr", "face_value": "inr",
    "gnpa_amt": "inr_cr", "nnpa_amt": "inr_cr", "cet1_pct": "pct", "roa_pct": "pct",
    # stage 2b: balance sheet and cash flow from BSE's integrated XBRL filings
    "equity_parent": "inr_cr", "borrowings_lt": "inr_cr", "borrowings_st": "inr_cr", "bank_balances": "inr_cr",
    "current_investments": "inr_cr", "noncurrent_investments": "inr_cr", "receivables": "inr_cr",
    "inventories": "inr_cr", "payables": "inr_cr", "current_assets": "inr_cr", "current_liabilities": "inr_cr",
    "ppe": "inr_cr", "cwip": "inr_cr", "goodwill": "inr_cr", "total_liabilities": "inr_cr",
    "investments": "inr_cr", "borrowings": "inr_cr", "bank_capital": "inr_cr", "bank_reserves": "inr_cr",
    "cash_rbi": "inr_cr", "cfi": "inr_cr", "cff": "inr_cr", "dividends_paid": "inr_cr",
    # ownership
    "promoter_pct": "pct", "public_pct": "pct", "fii_pct": "pct", "dii_pct": "pct", "pledged_pct": "pct",
}


@dataclass
class FundamentalRow:
    symbol: str
    period_end: str
    period_type: str      # Q | FY | TTM
    basis: str            # consolidated | standalone | unknown
    metric: str
    value: float | None
    unit: str
    source: str
    known_at: str


class FundamentalsSource(Protocol):
    name: str

    def fetch(self, symbol: str, bse_code: str | None) -> list[FundamentalRow]: ...


DEFAULT_RANKS = {"manual_csv": 10, "xbrl": 20, "bse_xbrl": 20, "bse_results": 30, "bse_snapshot": 50}


def ensure_ranks(conn: sqlite3.Connection, ranks: dict[str, int] | None = None) -> None:
    for src, rank in {**DEFAULT_RANKS, **(ranks or {})}.items():
        conn.execute("INSERT INTO fundamentals_source_rank (source, rank) VALUES (?,?) "
                     "ON CONFLICT(source) DO UPDATE SET rank=excluded.rank", (src, int(rank)))
    conn.commit()


def store_rows(conn: sqlite3.Connection, rows: Iterable[FundamentalRow], keep_existing: bool = False) -> int:
    """Upsert rows. An existing number keeps its earlier known_at (first sighting wins).

    keep_existing=True only fills gaps: a number already stored is left alone
    (for comparatives, whose restated value must not take the original's date).
    """
    now = now_ist().isoformat()
    on_conflict = ("DO NOTHING" if keep_existing else
                   """DO UPDATE SET value=excluded.value, fetched_at=excluded.fetched_at,
                 known_at=MIN(fundamentals.known_at, excluded.known_at)""")
    n = 0
    for r in rows:
        if r.metric not in METRICS:
            raise ValueError(f"unknown metric {r.metric!r}; add it to METRICS")
        conn.execute(
            f"""INSERT INTO fundamentals (symbol, period_end, period_type, basis, metric, value, unit, source, known_at, fetched_at)
               VALUES (:symbol,:period_end,:period_type,:basis,:metric,:value,:unit,:source,:known_at,:now)
               ON CONFLICT(symbol, period_end, period_type, basis, metric, source) {on_conflict}""",
            {**asdict(r), "now": now},
        )
        n += 1
    conn.commit()
    return n


def latest(conn: sqlite3.Connection, symbol: str, metric: str, period_type: str = "Q",
           as_of: date | None = None, limit: int = 8) -> list[sqlite3.Row]:
    """Best-ranked value per period, newest first, optionally as known on a date."""
    params: list = [symbol, metric, period_type]
    cond = ""
    if as_of:
        cond = " AND f.known_at <= ?"
        params.append(as_of.isoformat() + "T23:59:59+05:30")
    params.append(limit)
    return conn.execute(
        f"""SELECT * FROM (
              SELECT f.*, COALESCE(r.rank, 999) AS rank,
                     ROW_NUMBER() OVER (PARTITION BY f.period_end ORDER BY COALESCE(r.rank, 999),
                        CASE f.basis WHEN 'consolidated' THEN 0 WHEN 'standalone' THEN 1 ELSE 2 END) AS rn
              FROM fundamentals f LEFT JOIN fundamentals_source_rank r ON r.source=f.source
              WHERE f.symbol=? AND f.metric=? AND f.period_type=?{cond})
            WHERE rn=1 ORDER BY period_end DESC LIMIT ?""",
        params,
    ).fetchall()


# ---------------------------------------------------------------- period labels


_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _month_end(y: int, m: int) -> date:
    nxt = date(y + (m == 12), m % 12 + 1, 1)
    return nxt - timedelta(days=1)


def parse_period(label: str) -> tuple[str, str] | None:
    """'Dec-25' -> ('2025-12-31', 'Q'); 'FY24-25' -> ('2025-03-31', 'FY')."""
    s = label.strip()
    m = re.fullmatch(r"FY\s*(\d{2,4})\s*-\s*(\d{2,4})", s, re.I)
    if m:
        end = int(m.group(2))
        end = end + 2000 if end < 100 else end
        return date(end, 3, 31).isoformat(), "FY"
    m = re.fullmatch(r"([A-Za-z]{3})[- ]?(\d{2,4})", s)
    if m and m.group(1).lower() in _MONTHS:
        y = int(m.group(2))
        y = y + 2000 if y < 100 else y
        return _month_end(y, _MONTHS[m.group(1).lower()]).isoformat(), "Q"
    return None


def _num(v) -> float | None:
    if v is None:
        return None
    s = str(v).replace(",", "").strip()
    if s in ("", "--", "-", "NA", "N.A."):
        return None
    try:
        return float(s)
    except ValueError:
        return None


# ---------------------------------------------------------------- source: BSE results snapshot (free)


class BseSnapshotSource:
    """BSE's results tab via the `bse` library: latest two quarters and the last FY.

    Shallow by design of the endpoint, but free; daily or weekly snapshots
    accumulate history from here on. BSE doesn't say whether the figures are
    standalone or consolidated, so basis is 'unknown'.
    """

    name = "bse_snapshot"
    TITLES = {"revenue": "revenue", "net profit": "net_profit", "eps": "eps", "cash eps": "cash_eps",
              "opm %": "opm_pct", "npm %": "npm_pct"}

    def __init__(self, bse):
        self.bse = bse

    def fetch(self, symbol: str, bse_code: str | None) -> list[FundamentalRow]:
        if not bse_code:
            return []
        return self.parse(symbol, self.bse.resultsSnapshot(bse_code))

    def parse(self, symbol: str, snap: dict, known_at: str | None = None) -> list[FundamentalRow]:
        block = snap.get("results_in_crores") or {}
        fields = block.get("fields") or []
        if "cr" not in str(snap.get("currency_unit", "")).lower():
            return []  # only take the crore table; refuse to guess units
        periods = [parse_period(f) for f in fields[1:]]
        known = known_at or now_ist().isoformat()
        out = []
        for row in block.get("data") or []:
            metric = self.TITLES.get(str(row[0]).strip().lower())
            if not metric:
                continue
            for per, raw in zip(periods, row[1:]):
                if per is None:
                    continue
                out.append(FundamentalRow(symbol, per[0], per[1], "unknown", metric, _num(raw),
                                          METRICS[metric], self.name, known))
        return out


def sync_source(conn: sqlite3.Connection, source: FundamentalsSource, codes: dict[str, str | None],
                stale_days: int = 7) -> dict:
    """Run a source over symbols not fetched from it in `stale_days`."""
    from ..db import fetched_since, mark_fetched

    stats = {"symbols": 0, "rows": 0, "skipped": 0, "problems": {}}
    cutoff = (now_ist() - timedelta(days=stale_days)).isoformat()
    key_source = f"fundamentals:{source.name}"
    for sym, code in sorted(codes.items()):
        if fetched_since(conn, key_source, sym, cutoff):
            stats["skipped"] += 1
            continue
        try:
            rows = source.fetch(sym, code)
        except Exception as exc:
            stats["problems"][sym] = f"{type(exc).__name__}: {exc}"
            mark_fetched(conn, key_source, sym, ok=False, note=str(exc)[:200])
            conn.commit()
            continue
        stats["rows"] += store_rows(conn, rows)
        mark_fetched(conn, key_source, sym, note=f"{len(rows)} rows")
        conn.commit()
        stats["symbols"] += 1
    return stats


def tighten_known_at(conn: sqlite3.Connection, max_lag_days: int = 120) -> int:
    """Move known_at back to the results filing when we hold it.

    For each (symbol, quarter) whose known_at is a fetch time, find the first
    filing tagged 'results' published after the quarter end (and within
    max_lag_days of it, as SEBI requires results within 45 days, 60 for Q4).
    If that filing is earlier than known_at, use its time instead.
    """
    rows = conn.execute(
        """SELECT DISTINCT symbol, period_end, known_at FROM fundamentals WHERE period_type IN ('Q','FY')"""
    ).fetchall()
    n = 0
    for r in rows:
        pe = date.fromisoformat(r["period_end"])
        hit = conn.execute(
            """SELECT MIN(f.published_at) FROM filings f JOIN filing_tags t ON t.filing_id=f.id
               WHERE f.symbol=? AND t.tag='results' AND f.published_at > ? AND f.published_at <= ?""",
            (r["symbol"], pe.isoformat() + "T23:59:59", (pe + timedelta(days=max_lag_days)).isoformat() + "T23:59:59"),
        ).fetchone()[0]
        if hit and hit < r["known_at"]:
            cur = conn.execute("UPDATE fundamentals SET known_at=? WHERE symbol=? AND period_end=? AND known_at>?",
                               (hit, r["symbol"], r["period_end"], hit))
            n += cur.rowcount
    conn.commit()
    return n


# ---------------------------------------------------------------- source: long-format CSV (any provider)


CSV_COLUMNS = ["symbol", "period_end", "period_type", "basis", "metric", "value", "known_at"]


def import_csv(conn: sqlite3.Connection, path: Path, source: str = "manual_csv") -> int:
    """Load a long-format CSV: symbol, period_end, period_type, basis, metric, value[, known_at].

    This is the adapter for any source without an API, including exports from
    a paid provider: convert to this shape, then import.
    """
    rows = []
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        missing = set(CSV_COLUMNS[:-1]) - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"{path.name}: missing columns {sorted(missing)}")
        for i, r in enumerate(reader, 2):
            metric = r["metric"].strip()
            if metric not in METRICS:
                raise ValueError(f"{path.name} line {i}: unknown metric {metric!r}")
            pe = date.fromisoformat(r["period_end"].strip()).isoformat()
            pt = r["period_type"].strip().upper()
            if pt not in ("Q", "FY", "TTM"):
                raise ValueError(f"{path.name} line {i}: period_type must be Q, FY or TTM")
            known = (r.get("known_at") or "").strip()
            known = datetime.fromisoformat(known).isoformat() if known else now_ist().isoformat()
            rows.append(FundamentalRow(r["symbol"].strip().upper(), pe, pt, (r["basis"] or "unknown").strip(),
                                       metric, _num(r["value"]), METRICS[metric], source, known))
    return store_rows(conn, rows)
