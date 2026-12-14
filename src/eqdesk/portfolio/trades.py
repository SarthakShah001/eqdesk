"""Import trades from the Zerodha Console tradebook (Reports > Tradebook > CSV).

Kite's API returns only today's trades, so history comes from the tradebook
you download yourself. Equity segment only; F&O, currency and commodity
rows are counted and skipped.

The same importer takes a hand-made CSV for shares that never went through
the exchange (IPO allotments, gifts, transfers in): columns symbol,
trade_date, trade_type (buy/sell), quantity, price, and optionally isin.
Rows without a trade_id get a stable synthetic one, so importing the same
file twice adds nothing.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import sqlite3
from datetime import date, datetime
from pathlib import Path

from ..config import now_ist
from ..universe import canonical_symbol

EQUITY_SEGMENTS = {"EQ", "EQUITY", "NSE", "BSE", ""}


def _norm(h: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (h or "").strip().lower()).strip("_")


ALIASES = {
    "symbol": "symbol", "tradingsymbol": "symbol", "scrip": "symbol", "isin": "isin",
    "trade_date": "trade_date", "date": "trade_date", "exchange": "exchange", "segment": "segment",
    "series": "series", "trade_type": "trade_type", "type": "trade_type", "buy_sell": "trade_type", "side": "trade_type",
    "quantity": "quantity", "qty": "quantity", "price": "price", "trade_price": "price", "rate": "price",
    "trade_id": "trade_id", "order_id": "order_id", "order_execution_time": "executed_at",
    "execution_time": "executed_at", "auction": "auction",
}


def _parse_date(s: str) -> date:
    s = (s or "").strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d-%b-%Y", "%d %b %Y"):
        try:
            return datetime.strptime(s[:11].strip(), fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(s).date()
    except ValueError:
        raise ValueError(f"unrecognised date {s!r}") from None


def _num(s) -> float:
    return float(str(s).replace(",", "").strip())


def read_rows(text: str) -> list[dict]:
    """Rows keyed by canonical column names. Skips any preamble before the header."""
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines[:50]):
        cells = {ALIASES.get(_norm(c)) for c in next(csv.reader([line]), [])}
        if {"symbol", "trade_type", "quantity", "price"} <= cells:
            start = i
            break
    if start is None:
        raise ValueError("no header row with symbol, trade_type, quantity and price found")
    reader = csv.DictReader(io.StringIO("\n".join(lines[start:])))
    out = []
    for raw in reader:
        row = {}
        for k, v in raw.items():
            key = ALIASES.get(_norm(k or ""))
            if key and key not in row:
                row[key] = (v or "").strip()
        if row.get("symbol"):
            out.append(row)
    return out


def _synthetic_id(r: dict) -> str:
    key = "|".join(str(r.get(k, "")) for k in ("symbol", "trade_date", "trade_type", "quantity", "price", "executed_at"))
    return "m-" + hashlib.sha1(key.encode()).hexdigest()[:16]


def import_rows(conn: sqlite3.Connection, rows: list[dict], source: str) -> dict:
    now = now_ist().isoformat()
    stats = {"added": 0, "duplicates": 0, "skipped_segment": 0, "bad": 0, "first": None, "last": None, "errors": []}
    seen_ids: dict[str, int] = {}
    for r in rows:
        seg = (r.get("segment") or "").upper()
        if seg not in EQUITY_SEGMENTS:
            stats["skipped_segment"] += 1
            continue
        try:
            side = r["trade_type"].strip().lower()
            side = {"b": "buy", "s": "sell", "purchase": "buy", "sale": "sell"}.get(side, side)
            if side not in ("buy", "sell"):
                raise ValueError(f"trade_type {r['trade_type']!r}")
            d = _parse_date(r["trade_date"])
            qty, px = _num(r["quantity"]), _num(r["price"])
            if qty <= 0 or px < 0:
                raise ValueError("quantity must be positive and price not negative")
        except (KeyError, ValueError) as exc:
            stats["bad"] += 1
            if len(stats["errors"]) < 5:
                stats["errors"].append(f"{r.get('symbol')} {r.get('trade_date')}: {exc}")
            continue
        exch = (r.get("exchange") or ("MANUAL" if source == "manual" else "")).upper()
        tid = (r.get("trade_id") or "").strip()
        if not tid:
            base = _synthetic_id(r)
            # identical rows in one file are separate fills, not duplicates
            seen_ids[base] = seen_ids.get(base, 0) + 1
            tid = base if seen_ids[base] == 1 else f"{base}-{seen_ids[base]}"
        isin = (r.get("isin") or "").strip() or None
        sym = canonical_symbol(conn, r["symbol"], isin)
        cur = conn.execute(
            """INSERT OR IGNORE INTO trades (exchange, trade_id, symbol, isin, trade_date, side, quantity, price,
               order_id, executed_at, source, imported_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (exch, tid, sym, isin, d.isoformat(), side, qty, px, r.get("order_id") or None,
             r.get("executed_at") or None, source, now),
        )
        if cur.rowcount:
            stats["added"] += 1
        else:
            stats["duplicates"] += 1
        iso = d.isoformat()
        stats["first"] = min(stats["first"] or iso, iso)
        stats["last"] = max(stats["last"] or iso, iso)
    conn.commit()
    return stats


def import_file(conn: sqlite3.Connection, path: Path, source: str = "console_tradebook") -> dict:
    text = path.read_text(encoding="utf-8-sig")
    return import_rows(conn, read_rows(text), source)


def coverage(conn: sqlite3.Connection) -> dict | None:
    row = conn.execute("SELECT MIN(trade_date), MAX(trade_date), COUNT(*), COUNT(DISTINCT symbol) FROM trades").fetchone()
    if not row or not row[2]:
        return None
    return {"first": row[0], "last": row[1], "trades": row[2], "symbols": row[3]}
