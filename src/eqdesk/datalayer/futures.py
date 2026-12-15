"""Daily continuous futures series from Kite: commodities (MCX), the rupee (CDS), index futures (NFO).

Kite stitches a continuous daily series across expiries when asked with
continuous=True on the current contract. Each series is stored in
prices_daily under "EXCHANGE:NAME" (e.g. "MCX:GOLD"), so it reads like any
other daily price series. Prices are as traded: no roll adjustment.
"""

from __future__ import annotations

import sqlite3
import time
from datetime import date, datetime, timedelta
from typing import Callable

from ..config import Config, now_ist
from .prices import MIN_SECONDS_BETWEEN_CALLS, _chunks, _Pacer, store_candles

SOURCE = "kite_cont"


def current_contract(conn: sqlite3.Connection, exchange: str, name: str, today: date) -> int | None:
    row = conn.execute(
        "SELECT instrument_token FROM instruments WHERE exchange=? AND name=? AND instrument_type='FUT' "
        "AND expiry >= ? ORDER BY expiry LIMIT 1", (exchange, name, today.isoformat())).fetchone()
    return row[0] if row else None


def sync_continuous(conn: sqlite3.Connection, cfg: Config, kite, sleep: Callable[[float], None] = time.sleep
                    ) -> dict:
    today = now_ist().date()
    start0 = date.fromisoformat(str(cfg.get("futures.history_start", "2012-01-01")))
    pacer = _Pacer(MIN_SECONDS_BETWEEN_CALLS, sleep)
    stats = {"series": 0, "candles": 0, "problems": {}}
    for spec in cfg.get("futures.continuous", []) or []:
        exch, name = spec["exchange"], spec["name"]
        key = f"{exch}:{name}"
        token = current_contract(conn, exch, name, today)
        if token is None:
            stats["problems"][key] = "no current contract in the instrument list"
            continue
        state = conn.execute("SELECT last_date FROM price_sync_state WHERE symbol=?", (key,)).fetchone()
        start = date.fromisoformat(state[0]) + timedelta(days=1) if state and state[0] else start0
        got = 0
        try:
            for a, b in _chunks(start, today):
                pacer.wait()
                candles = kite.historical_data(token, datetime.combine(a, datetime.min.time()),
                                               datetime.combine(b, datetime.max.time().replace(microsecond=0)),
                                               "day", continuous=True)
                got += store_candles(conn, key, candles, source=SOURCE)
        except Exception as exc:  # noqa: BLE001
            stats["problems"][key] = f"{type(exc).__name__}: {str(exc)[:120]}"
        span = conn.execute("SELECT MIN(date), MAX(date) FROM prices_daily WHERE symbol=?", (key,)).fetchone()
        if span[1]:
            conn.execute(
                """INSERT INTO price_sync_state (symbol, instrument_token, first_date, last_date, synced_at)
                   VALUES (?,?,?,?,?) ON CONFLICT(symbol) DO UPDATE SET instrument_token=excluded.instrument_token,
                   first_date=excluded.first_date, last_date=excluded.last_date, synced_at=excluded.synced_at""",
                (key, token, span[0], span[1], now_ist().isoformat()))
            stats["series"] += 1
        stats["candles"] += got
        conn.commit()
    return stats
