"""Daily snapshots of Kite holdings, positions and cash.

Kite's API gives only the current state; history comes from storing it every
day. One snapshot per trading session: a later run the same session
overwrites the earlier one, so the stored figures are the latest seen.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, time, timedelta

from ..config import now_ist
from ..universe import canonical_symbol

MARKET_OPEN = time(9, 15)


def session_date(conn: sqlite3.Connection, now: datetime | None = None, benchmark: str = "NIFTY 50") -> date:
    """The session whose prices a snapshot taken `now` shows.

    Before 09:15 IST, Kite's last price is the previous session's close.
    """
    now = now or now_ist()
    today = now.date()
    if now.time() >= MARKET_OPEN and today.weekday() < 5:
        return today
    row = conn.execute("SELECT MAX(date) FROM prices_daily WHERE symbol=? AND date<?",
                       (benchmark, today.isoformat())).fetchone()
    prev = today - timedelta(days=1)
    while prev.weekday() >= 5:
        prev -= timedelta(days=1)
    if row and row[0]:
        stored = date.fromisoformat(row[0])
        # trust the stored session unless it's stale (prices not synced lately)
        if (prev - stored).days <= 4:
            return stored
    return prev


def held_quantity(h: dict) -> float:
    """Shares owned. Kite's `quantity` leaves out shares bought yesterday (T1) that
    haven't reached the demat account yet; those are owned too."""
    return float(h.get("quantity") or 0) + float(h.get("t1_quantity") or 0)


def store_holdings(conn: sqlite3.Connection, holdings: list[dict], on: date) -> dict:
    now = now_ist().isoformat()
    conn.execute("DELETE FROM holdings_snapshots WHERE date=?", (on.isoformat(),))
    invested = value = day = 0.0
    n = 0
    for h in holdings:
        qty = held_quantity(h)
        if qty <= 0:
            continue
        sym = canonical_symbol(conn, h.get("tradingsymbol") or "", h.get("isin"))
        avg = float(h.get("average_price") or 0)
        last = float(h.get("last_price") or 0) or None
        close = float(h.get("close_price") or 0) or None
        conn.execute(
            """INSERT INTO holdings_snapshots (date, symbol, exchange, isin, quantity, kite_quantity, t1_quantity,
               collateral_quantity, average_price, last_price, close_price, pnl, day_change_pct, captured_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(date, symbol) DO UPDATE SET quantity=quantity+excluded.quantity,
               kite_quantity=kite_quantity+excluded.kite_quantity, t1_quantity=t1_quantity+excluded.t1_quantity""",
            (on.isoformat(), sym, h.get("exchange"), h.get("isin"), qty, h.get("quantity"), h.get("t1_quantity"),
             h.get("collateral_quantity"), avg, last, close, h.get("pnl"), h.get("day_change_percentage"), now),
        )
        n += 1
        invested += avg * qty
        px = last or close or avg
        value += px * qty
        if last and close:
            day += (last - close) * qty
    conn.execute(
        """INSERT INTO portfolio_daily (date, invested, market_value, day_change, n_holdings, captured_at)
           VALUES (?,?,?,?,?,?) ON CONFLICT(date) DO UPDATE SET invested=excluded.invested,
           market_value=excluded.market_value, day_change=excluded.day_change, n_holdings=excluded.n_holdings,
           captured_at=excluded.captured_at""",
        (on.isoformat(), invested, value, day, n, now),
    )
    conn.commit()
    return {"holdings": n, "invested": invested, "market_value": value, "day_change": day}


def store_positions(conn: sqlite3.Connection, positions: dict, on: date) -> int:
    """`positions` is Kite's {"net": [...], "day": [...]}; the net book is what's open."""
    now = now_ist().isoformat()
    conn.execute("DELETE FROM positions_snapshots WHERE date=?", (on.isoformat(),))
    n = 0
    for p in (positions or {}).get("net", []) or []:
        if not p.get("quantity") and not p.get("pnl"):
            continue
        conn.execute(
            """INSERT OR REPLACE INTO positions_snapshots (date, exchange, symbol, product, quantity, average_price,
               last_price, pnl, realised, unrealised, m2m, captured_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (on.isoformat(), p.get("exchange") or "", p.get("tradingsymbol") or "", p.get("product") or "",
             float(p.get("quantity") or 0), p.get("average_price"), p.get("last_price"), p.get("pnl"),
             p.get("realised"), p.get("unrealised"), p.get("m2m"), now),
        )
        n += 1
    conn.commit()
    return n


def store_cash(conn: sqlite3.Connection, margins: dict, on: date) -> float | None:
    """Kite margins('equity') -> {'net': ..., 'available': {...}}. Stores the net figure."""
    net = (margins or {}).get("net")
    if net is None:
        return None
    conn.execute("UPDATE portfolio_daily SET cash=? WHERE date=?", (float(net), on.isoformat()))
    conn.commit()
    return float(net)


def latest_date(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT MAX(date) FROM holdings_snapshots").fetchone()
    return row[0] if row else None


def latest(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    d = latest_date(conn)
    if not d:
        return []
    return conn.execute("SELECT * FROM holdings_snapshots WHERE date=? ORDER BY symbol", (d,)).fetchall()


def capture_extras(conn: sqlite3.Connection, kite, on: date, gaps: dict) -> None:
    """Positions and cash: nice to have, so failures only note a gap."""
    try:
        n = store_positions(conn, kite.positions(), on)
        gaps["kite_positions"] = "ok"
        if n:
            print(f"positions: {n} open or closed today")
    except Exception as exc:
        gaps["kite_positions"] = f"failed: {exc}"
    try:
        store_cash(conn, kite.margins("equity"), on)
        gaps["kite_margins"] = "ok"
    except Exception as exc:
        gaps["kite_margins"] = f"failed: {exc}"
