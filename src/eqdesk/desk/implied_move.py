"""Implied move into each event from the at-the-money straddle.

For an event on day D, take the first option expiry that settles after the
event is known: the same day if the event lands before market close, else a
later expiry. Implied move = (ATM call + ATM put) / spot. This is the move
priced to expiry, so it includes the ordinary days between now and then;
days_to_expiry is stored alongside so like can be compared with like.

Every snapshot is kept in implied_moves, which becomes the history.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from datetime import date, datetime

from ..config import IST, Config, now_ist
from ..sources import kite as kite_src


@dataclass
class Target:
    event: sqlite3.Row
    underlying: str      # option underlying name, e.g. NIFTY or RELIANCE
    exchange: str        # NFO
    spot_key: str        # Kite quote key for the spot, e.g. "NSE:NIFTY 50"


def _before_close(event_time: str | None, close: str) -> bool:
    return bool(event_time) and event_time < close


def pick_expiry(conn: sqlite3.Connection, exchange: str, name: str, event_date: str,
                event_time: str | None, close: str = "15:30") -> str | None:
    op = ">=" if _before_close(event_time, close) else ">"
    row = conn.execute(
        f"""SELECT MIN(expiry) FROM instruments WHERE exchange=? AND name=? AND instrument_type='CE'
            AND expiry {op} ?""",
        (exchange, name, event_date),
    ).fetchone()
    return row[0] if row and row[0] else None


def atm_pair(conn: sqlite3.Connection, exchange: str, name: str, expiry: str, spot: float):
    """The strike nearest spot that has both a call and a put. Returns (strike, ce_symbol, pe_symbol)."""
    rows = conn.execute(
        """SELECT c.strike, c.tradingsymbol AS ce, p.tradingsymbol AS pe
           FROM instruments c JOIN instruments p
             ON p.exchange=c.exchange AND p.name=c.name AND p.expiry=c.expiry AND p.strike=c.strike
            AND p.instrument_type='PE'
           WHERE c.exchange=? AND c.name=? AND c.expiry=? AND c.instrument_type='CE'""",
        (exchange, name, expiry),
    ).fetchall()
    if not rows:
        return None
    best = min(rows, key=lambda r: (abs(r["strike"] - spot), r["strike"]))
    return best["strike"], best["ce"], best["pe"]


def option_price(q: dict) -> tuple[float | None, str]:
    """Mid of best bid/ask when both sides are quoted, else last traded price."""
    depth = q.get("depth") or {}
    buy = (depth.get("buy") or [{}])[0].get("price") or 0
    sell = (depth.get("sell") or [{}])[0].get("price") or 0
    if buy > 0 and sell > 0 and sell >= buy:
        return (buy + sell) / 2, "mid"
    ltp = q.get("last_price")
    return (float(ltp), "ltp") if ltp else (None, "none")


def days_to_expiry(expiry: str, now: datetime, close: str = "15:30") -> float:
    h, m = (int(x) for x in close.split(":"))
    exp = datetime.fromisoformat(expiry).replace(hour=h, minute=m, tzinfo=IST)
    return max((exp - now).total_seconds() / 86400, 0.0)


def targets_for(conn: sqlite3.Connection, cfg: Config, events: list[sqlite3.Row]) -> list[Target]:
    macro_kinds = set(cfg.get("implied_move.macro_kinds", []))
    indices: dict[str, str] = cfg.get("implied_move.index_underlyings", {}) or {}
    out: list[Target] = []
    for ev in events:
        if ev["kind"] in macro_kinds:
            for name, spot_key in indices.items():
                out.append(Target(ev, name, "NFO", spot_key))
        elif ev["kind"] == "results" and ev["symbol"]:
            has_opts = conn.execute(
                "SELECT 1 FROM instruments WHERE exchange='NFO' AND name=? AND instrument_type='CE' LIMIT 1",
                (ev["symbol"],),
            ).fetchone()
            if has_opts:
                out.append(Target(ev, ev["symbol"], "NFO", f"NSE:{ev['symbol']}"))
    return out


def capture(conn: sqlite3.Connection, cfg: Config, kite, events: list[sqlite3.Row]) -> list[dict]:
    """Quote spots and ATM straddles for every target, store and return the snapshots."""
    close = str(cfg.get("implied_move.market_close", "15:30"))
    targets = targets_for(conn, cfg, events)
    if not targets:
        return []
    spots = kite_src.quotes(kite, sorted({t.spot_key for t in targets}))

    plans = []
    for t in targets:
        spot = (spots.get(t.spot_key) or {}).get("last_price")
        if not spot:
            continue
        expiry = pick_expiry(conn, t.exchange, t.underlying, t.event["event_date"], t.event["event_time"], close)
        if not expiry:
            continue
        pair = atm_pair(conn, t.exchange, t.underlying, expiry, float(spot))
        if not pair:
            continue
        plans.append((t, float(spot), expiry, *pair))
    if not plans:
        return []

    time.sleep(1.0)  # Kite quote endpoint allows one request a second
    keys = sorted({f"{t.exchange}:{s}" for t, _, _, _, ce, pe in plans for s in (ce, pe)})
    opt = kite_src.quotes(kite, keys)

    now = now_ist()
    out = []
    for t, spot, expiry, strike, ce, pe in plans:
        ce_px, ce_b = option_price(opt.get(f"{t.exchange}:{ce}") or {})
        pe_px, pe_b = option_price(opt.get(f"{t.exchange}:{pe}") or {})
        if ce_px is None or pe_px is None:
            continue
        straddle = ce_px + pe_px
        snap = {
            "captured_at": now.isoformat(), "underlying": t.underlying, "event_id": t.event["id"],
            "event_kind": t.event["kind"], "event_date": t.event["event_date"], "expiry": expiry,
            "spot": spot, "strike": strike, "ce_symbol": ce, "pe_symbol": pe,
            "ce_price": ce_px, "pe_price": pe_px, "straddle": straddle,
            "move_pct": straddle / spot * 100, "days_to_expiry": days_to_expiry(expiry, now, close),
            "price_basis": "mid" if ce_b == pe_b == "mid" else "ltp",
        }
        conn.execute(
            f"INSERT INTO implied_moves ({','.join(snap)}) VALUES ({','.join('?' * len(snap))})",
            tuple(snap.values()),
        )
        out.append(snap)
    conn.commit()
    return out


def latest_for_event(conn: sqlite3.Connection, event_id: str) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT * FROM implied_moves m WHERE event_id=? AND captured_at = (
             SELECT MAX(captured_at) FROM implied_moves WHERE event_id=m.event_id AND underlying=m.underlying)
           ORDER BY underlying""",
        (event_id,),
    ).fetchall()


def history(conn: sqlite3.Connection, underlying: str, kind: str, before: date, limit: int = 6) -> list[sqlite3.Row]:
    """The last snapshot taken for each past event of this kind on this underlying."""
    return conn.execute(
        """SELECT * FROM implied_moves m WHERE underlying=? AND event_kind=? AND event_date < ?
             AND captured_at = (SELECT MAX(captured_at) FROM implied_moves
                                WHERE event_id=m.event_id AND underlying=m.underlying)
           ORDER BY event_date DESC LIMIT ?""",
        (underlying, kind, before.isoformat(), limit),
    ).fetchall()
