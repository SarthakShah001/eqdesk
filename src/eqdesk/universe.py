"""Which stocks the desk follows, and how NSE symbols map to BSE scrip codes.

Canonical key: the NSE trading symbol. BSE scrip codes come from (in order)
the watchlist entry, the Kite BSE instrument list (Kite's exchange_token for a
BSE equity is its scrip code), or BSE's own search.
"""

from __future__ import annotations

import logging
import sqlite3
from typing import Callable

from .config import Config, now_ist

log = logging.getLogger(__name__)


def set_members(conn: sqlite3.Connection, list_name: str, symbols: list[str]) -> None:
    now = now_ist().isoformat()
    conn.execute("DELETE FROM universe_members WHERE list = ?", (list_name,))
    conn.executemany(
        "INSERT OR IGNORE INTO universe_members (list, symbol, added_at) VALUES (?,?,?)",
        [(list_name, s, now) for s in sorted(set(symbols))],
    )
    conn.commit()


def members(conn: sqlite3.Connection, lists: tuple[str, ...] = ("watchlist", "holdings")) -> list[str]:
    q = "SELECT DISTINCT symbol FROM universe_members WHERE list IN (%s) ORDER BY symbol" % ",".join("?" * len(lists))
    return [r[0] for r in conn.execute(q, lists)]


def lists_for(conn: sqlite3.Connection, symbol: str) -> list[str]:
    return [r[0] for r in conn.execute("SELECT list FROM universe_members WHERE symbol=? ORDER BY list", (symbol,))]


def sync_watchlist(conn: sqlite3.Connection, cfg: Config) -> list[str]:
    syms = [w["symbol"] for w in cfg.watchlist]
    set_members(conn, "watchlist", syms)
    for w in cfg.watchlist:
        if w.get("bse_code"):
            upsert_security(conn, w["symbol"], bse_code=w["bse_code"])
    return syms


def canonical_symbol(conn: sqlite3.Connection, symbol: str, isin: str | None = None) -> str:
    """NSE symbol for a holding or trade. BSE symbols usually match NSE's; where they
    don't, the ISIN finds the NSE row (one with an NSE instrument token wins)."""
    symbol = (symbol or "").upper().strip()
    if isin:
        row = conn.execute("SELECT symbol FROM securities WHERE isin=? ORDER BY nse_token IS NULL, symbol LIMIT 1",
                           (isin,)).fetchone()
        if row:
            return row[0]
    return symbol


def sync_holdings(conn: sqlite3.Connection, holdings: list[dict]) -> list[str]:
    syms = []
    for h in holdings:
        sym = canonical_symbol(conn, h.get("tradingsymbol") or "", h.get("isin"))
        if not sym:
            continue
        syms.append(sym)
        upsert_security(conn, sym, isin=h.get("isin"))
    set_members(conn, "holdings", syms)
    return syms


def upsert_security(conn: sqlite3.Connection, symbol: str, **fields) -> None:
    fields = {k: v for k, v in fields.items() if v not in (None, "")}
    now = now_ist().isoformat()
    conn.execute("INSERT OR IGNORE INTO securities (symbol, updated_at) VALUES (?, ?)", (symbol, now))
    if fields:
        if "bse_code" in fields:
            # a scrip code belongs to one symbol; clear it elsewhere if it moved
            conn.execute("UPDATE securities SET bse_code=NULL WHERE bse_code=? AND symbol<>?",
                         (fields["bse_code"], symbol))
        sets = ", ".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE securities SET {sets}, updated_at=? WHERE symbol=?",
                     (*fields.values(), now, symbol))
    conn.commit()


def resolve_codes(conn: sqlite3.Connection, symbols: list[str],
                  bse_lookup: Callable[[str], str] | None = None) -> dict[str, str | None]:
    """Fill securities rows for `symbols` from the instrument snapshot, then BSE search. Returns symbol -> bse_code."""
    out: dict[str, str | None] = {}
    for sym in symbols:
        upsert_security(conn, sym)
        row = conn.execute("SELECT bse_code, name FROM securities WHERE symbol=?", (sym,)).fetchone()
        code, name = row["bse_code"], row["name"]

        nse = conn.execute(
            "SELECT instrument_token, name FROM instruments WHERE exchange='NSE' AND tradingsymbol=? AND instrument_type='EQ'",
            (sym,),
        ).fetchone()
        bse = conn.execute(
            "SELECT instrument_token, exchange_token, name FROM instruments WHERE exchange='BSE' AND tradingsymbol=?",
            (sym,),
        ).fetchone()
        updates = {}
        if nse:
            updates["nse_token"] = nse["instrument_token"]
            if not name and nse["name"]:
                updates["name"] = nse["name"]
        if bse:
            updates["bse_token"] = bse["instrument_token"]
            if not code and bse["exchange_token"]:
                code = bse["exchange_token"]
                updates["bse_code"] = code
        if not code and bse_lookup is not None:
            try:
                code = str(bse_lookup(sym))
                updates["bse_code"] = code
            except Exception as exc:  # not listed on BSE, or lookup failed
                log.warning("BSE code lookup failed for %s: %s", sym, exc)
        if updates:
            upsert_security(conn, sym, **updates)
        out[sym] = code
    return out


def symbol_for_bse_code(conn: sqlite3.Connection, code: str) -> str | None:
    row = conn.execute("SELECT symbol FROM securities WHERE bse_code=?", (str(code),)).fetchone()
    return row[0] if row else None
