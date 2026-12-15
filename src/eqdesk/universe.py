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


# ---------------------------------------------------------------- whole-market lists from Kite

FUND_WORDS = ("ETF", " NAV", "INAV", "BEES", "LIQUID", "MUTUAL FUND", "AMC -", "AMC-", " FOF", "GILT", "SDL ", "BHARATBOND")


def nse_equities(conn: sqlite3.Connection) -> list[tuple[str, str | None, int]]:
    """Listed NSE equities from Kite's instrument list: EQ series only (no -BE/-SM/bond suffixes), no ETFs or fund NAVs."""
    rows = conn.execute(
        """SELECT tradingsymbol, name, instrument_token FROM instruments
           WHERE exchange='NSE' AND segment='NSE' AND instrument_type='EQ' AND instr(tradingsymbol, '-')=0
           ORDER BY tradingsymbol""").fetchall()
    out = []
    for sym, name, tok in rows:
        up_name, up_sym = (name or "").upper(), sym.upper()
        if any(w in up_name for w in FUND_WORDS) or up_sym.endswith(("INAV", "NAV", "BEES", "ETF", "IETF")):
            continue
        out.append((sym, name, tok))
    return out


def sync_nse_list(conn: sqlite3.Connection, list_name: str = "nse_all") -> int:
    """Refresh the whole-market list from the instrument snapshot (needs `eqdesk sync instruments` first)."""
    eq = nse_equities(conn)
    if not eq:
        return 0
    now = now_ist().isoformat()
    conn.executemany("INSERT OR IGNORE INTO securities (symbol, updated_at) VALUES (?, ?)", [(s, now) for s, _, _ in eq])
    conn.executemany("UPDATE securities SET name=COALESCE(name, ?), nse_token=? WHERE symbol=?",
                     [(n, t, s) for s, n, t in eq])
    set_members(conn, list_name, [s for s, _, _ in eq])
    return len(eq)


def build_liquid_list(conn: sqlite3.Connection, top: int = 500, sessions: int = 63, list_name: str = "liquid500",
                      source_list: str = "nse_all", min_sessions: int = 40) -> list[str]:
    """Top stocks by median daily traded value (close x volume) over the last `sessions` trading days.

    Built from Kite candles alone, so it needs no index file from NSE. It is a
    liquidity list, not an index: it changes as trading does, and its history is
    kept in universe_history so backtests can use it as it stood.
    """
    end = conn.execute("SELECT MAX(date) FROM prices_daily WHERE symbol='NIFTY 50'").fetchone()[0] \
        or conn.execute("SELECT MAX(date) FROM prices_daily").fetchone()[0]
    if not end:
        return []
    days = [r[0] for r in conn.execute(
        "SELECT DISTINCT date FROM prices_daily WHERE date<=? ORDER BY date DESC LIMIT ?", (end, sessions))]
    if not days:
        return []
    start = days[-1]
    members = {r[0] for r in conn.execute("SELECT symbol FROM universe_members WHERE list=?", (source_list,))}
    tv: dict[str, list[float]] = {}
    for sym, close, vol in conn.execute(
            "SELECT symbol, close, volume FROM prices_daily WHERE date BETWEEN ? AND ? AND volume IS NOT NULL",
            (start, end)):
        if sym in members:
            tv.setdefault(sym, []).append(close * vol)
    med = {}
    for s, v in tv.items():
        if len(v) >= min_sessions:
            v.sort()
            med[s] = v[len(v) // 2]
    chosen = sorted(med, key=lambda s: -med[s])[:top]
    old = {r[0] for r in conn.execute("SELECT symbol FROM universe_members WHERE list=?", (list_name,))}
    set_members(conn, list_name, chosen)
    # membership history for point-in-time backtests
    for s in set(chosen) - old:
        conn.execute("INSERT OR IGNORE INTO universe_history (list, symbol, from_date, source) VALUES (?,?,?,?)",
                     (list_name, s, end, "kite_liquidity"))
    for s in old - set(chosen):
        conn.execute("UPDATE universe_history SET to_date=? WHERE list=? AND symbol=? AND to_date IS NULL",
                     (end, list_name, s))
    conn.commit()
    return chosen
