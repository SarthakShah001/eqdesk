"""What each past event did: realised move against the implied move priced before it.

Reference close: the last close before the event was known (the previous
trading day's close for an event before 15:30, else that day's close).
The 1-day move is to the first close after the event; the to-expiry move is
to the close on the expiry the straddle was priced to, which is the
like-for-like comparison with the implied move.
"""

from __future__ import annotations

import sqlite3
from datetime import date

from ..config import Config, now_ist
from . import prices


def _price_symbol(cfg: Config, underlying: str) -> str:
    return prices.index_price_symbols(cfg).get(underlying, underlying)


def compute(conn: sqlite3.Connection, cfg: Config, until: date | None = None) -> int:
    """Fill event_outcomes for past events that have an implied-move snapshot. Returns rows written."""
    until = until or now_ist().date()
    close = str(cfg.get("implied_move.market_close", "15:30"))
    pairs = conn.execute(
        """SELECT DISTINCT e.id, e.kind, e.event_date, e.event_time, m.underlying
           FROM events e JOIN implied_moves m ON m.event_id=e.id
           WHERE e.event_date < ?""",
        (until.isoformat(),),
    ).fetchall()
    n = 0
    for p in pairs:
        d = date.fromisoformat(p["event_date"])
        sym = _price_symbol(cfg, p["underlying"])
        before_close = bool(p["event_time"]) and p["event_time"] < close
        ref = prices.close_on_or_before(conn, sym, d, strict=before_close)
        nxt = (prices.close_on_or_after(conn, sym, d, strict=False) if before_close
               else prices.close_on_or_after(conn, sym, d, strict=True))
        if not ref:
            continue
        snap = conn.execute(
            """SELECT * FROM implied_moves WHERE event_id=? AND underlying=? AND captured_at < ?
               ORDER BY captured_at DESC LIMIT 1""",
            (p["id"], p["underlying"], f"{p['event_date']}T{p['event_time'] or close}:00+05:30"),
        ).fetchone()
        exp_close = None
        if snap:
            row = conn.execute("SELECT close FROM prices_daily WHERE symbol=? AND date=?",
                               (sym, snap["expiry"])).fetchone()
            exp_close = row[0] if row else None
        conn.execute(
            """INSERT INTO event_outcomes (event_id, underlying, event_kind, event_date, ref_date, ref_close,
                 next_date, next_close, move_1d_pct, expiry, expiry_close, move_to_expiry_pct, implied_pct,
                 implied_captured_at, computed_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(event_id, underlying) DO UPDATE SET ref_date=excluded.ref_date, ref_close=excluded.ref_close,
                 next_date=excluded.next_date, next_close=excluded.next_close, move_1d_pct=excluded.move_1d_pct,
                 expiry=excluded.expiry, expiry_close=excluded.expiry_close,
                 move_to_expiry_pct=excluded.move_to_expiry_pct, implied_pct=excluded.implied_pct,
                 implied_captured_at=excluded.implied_captured_at, computed_at=excluded.computed_at""",
            (p["id"], p["underlying"], p["kind"], p["event_date"], ref[0], ref[1],
             nxt[0] if nxt else None, nxt[1] if nxt else None,
             (nxt[1] / ref[1] - 1) * 100 if nxt else None,
             snap["expiry"] if snap else None, exp_close,
             (exp_close / ref[1] - 1) * 100 if exp_close else None,
             snap["move_pct"] if snap else None, snap["captured_at"] if snap else None,
             now_ist().isoformat()),
        )
        n += 1
    conn.commit()
    return n


def recent(conn: sqlite3.Connection, underlying: str, kind: str, limit: int = 6) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT * FROM event_outcomes WHERE underlying=? AND event_kind=? AND move_1d_pct IS NOT NULL
           ORDER BY event_date DESC LIMIT ?""",
        (underlying, kind, limit),
    ).fetchall()
