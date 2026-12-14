"""Index membership from a constituents CSV you download yourself.

The Nifty index constituent files (e.g. ind_nifty500list.csv from NSE
Indices) have the columns: Company Name, Industry, Symbol, Series, ISIN Code.
This module never downloads them: you fetch the file, it imports it.

Each import is a dated snapshot. Symbols that appear get a membership row
from that date; symbols that drop out get their row closed. Keeping the old
rows is what lets a backtest avoid survivorship bias.
"""

from __future__ import annotations

import csv
import sqlite3
from datetime import date
from pathlib import Path

from ..universe import set_members, upsert_security

REQUIRED = {"symbol"}
ALIASES = {
    "symbol": "symbol", "company name": "name", "company": "name", "industry": "industry",
    "sector": "industry", "isin code": "isin", "isin": "isin", "series": "series",
}


def read_constituents(path: Path) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        cols = {c: ALIASES.get(c.strip().lower()) for c in (reader.fieldnames or [])}
        if not REQUIRED <= set(cols.values()):
            raise ValueError(f"{path.name}: needs a Symbol column; found {reader.fieldnames}")
        rows = []
        for raw in reader:
            row = {cols[k]: (v or "").strip() for k, v in raw.items() if cols.get(k)}
            if row.get("series") and row["series"].upper() not in ("EQ", "BE", "BZ"):
                continue
            if row.get("symbol"):
                row["symbol"] = row["symbol"].upper()
                rows.append(row)
    return rows


def import_constituents(conn: sqlite3.Connection, list_name: str, path: Path, as_of: date,
                        source: str | None = None) -> dict[str, int]:
    rows = read_constituents(path)
    if not rows:
        raise ValueError(f"{path.name}: no constituents found")
    src = source or path.name
    new_syms = {r["symbol"] for r in rows}
    open_rows = {r[0]: r[1] for r in conn.execute(
        "SELECT symbol, from_date FROM universe_history WHERE list=? AND to_date IS NULL", (list_name,))}
    added = removed = 0
    for sym in sorted(new_syms - set(open_rows)):
        conn.execute("INSERT OR IGNORE INTO universe_history (list, symbol, from_date, source) VALUES (?,?,?,?)",
                     (list_name, sym, as_of.isoformat(), src))
        added += 1
    for sym in sorted(set(open_rows) - new_syms):
        conn.execute("UPDATE universe_history SET to_date=? WHERE list=? AND symbol=? AND to_date IS NULL",
                     (as_of.isoformat(), list_name, sym))
        removed += 1
    conn.commit()
    for r in rows:
        upsert_security(conn, r["symbol"], name=r.get("name"), isin=r.get("isin"), sector=r.get("industry"))
    set_members(conn, list_name, sorted(new_syms))
    return {"members": len(new_syms), "added": added, "removed": removed}


def members_on(conn: sqlite3.Connection, list_name: str, on: date) -> list[str]:
    """The list as it stood on a date (as far as your imported snapshots know)."""
    d = on.isoformat()
    return [r[0] for r in conn.execute(
        """SELECT DISTINCT symbol FROM universe_history
           WHERE list=? AND from_date<=? AND (to_date IS NULL OR to_date>?) ORDER BY symbol""",
        (list_name, d, d))]
