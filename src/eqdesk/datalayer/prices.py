"""Daily candles from Kite's historical API, stored incrementally.

Kite serves up to 2,000 days of daily candles per request, at 3 requests a
second. The first run backfills from prices.history_start; later runs fetch
only the days since the last stored candle.

Kite's historical data covers instruments listed today. Stocks that have
since delisted aren't available from it, which matters for stage 6 backtests
(see docs/ROADMAP.md).
"""

from __future__ import annotations

import logging
import sqlite3
import time
from datetime import date, datetime, timedelta
from typing import Callable, Iterable

from ..config import Config, now_ist

log = logging.getLogger(__name__)

MAX_DAYS_PER_REQUEST = 2000
MIN_SECONDS_BETWEEN_CALLS = 0.35   # under Kite's 3 requests a second


def index_price_symbols(cfg: Config) -> dict[str, str]:
    """Option underlying name -> the symbol its index prices are stored under."""
    return {name: key.split(":", 1)[1] for name, key in (cfg.get("implied_move.index_underlyings", {}) or {}).items()}


def token_for(conn: sqlite3.Connection, symbol: str) -> int | None:
    row = conn.execute(
        """SELECT instrument_token FROM instruments WHERE exchange='NSE' AND tradingsymbol=?
           AND instrument_type IN ('EQ', '') ORDER BY instrument_type DESC LIMIT 1""",
        (symbol,),
    ).fetchone()
    if row:
        return row[0]
    row = conn.execute(  # indices sit in the NSE segment 'INDICES'
        "SELECT instrument_token FROM instruments WHERE exchange='NSE' AND tradingsymbol=? LIMIT 1", (symbol,)
    ).fetchone()
    return row[0] if row else None


def _chunks(start: date, end: date, span: int = MAX_DAYS_PER_REQUEST) -> Iterable[tuple[date, date]]:
    cur = start
    while cur <= end:
        stop = min(cur + timedelta(days=span - 1), end)
        yield cur, stop
        cur = stop + timedelta(days=1)


class _Pacer:
    def __init__(self, gap: float, sleep: Callable[[float], None] = time.sleep):
        self.gap, self.sleep, self.last = gap, sleep, 0.0

    def wait(self) -> None:
        delta = time.monotonic() - self.last
        if delta < self.gap:
            self.sleep(self.gap - delta)
        self.last = time.monotonic()


def quote_candles(kite, symbols: list[str], now: datetime | None = None, batch: int = 500,
                  sleep: Callable[[float], None] = time.sleep) -> dict[str, dict]:
    """Today's candle for many stocks from Kite's quote API, 500 per call, once the session is over.

    A daily update for 2,800 stocks costs ~6 quote calls instead of 2,800 history
    requests. The close is the last traded price; the official close (NSE's
    30-minute average) can differ by a few paise, and a later history refetch
    overwrites it. Returns {} before 15:40 IST on a trading day.
    """
    now = now or now_ist()
    out: dict[str, dict] = {}
    pacer = _Pacer(1.05, sleep)          # quote API: 1 request a second
    for i in range(0, len(symbols), batch):
        keys = [f"NSE:{s}" for s in symbols[i:i + batch]]
        pacer.wait()
        data = kite.quote(keys) or {}
        for k, q in data.items():
            ts = q.get("last_trade_time") or q.get("timestamp")
            ohlc = q.get("ohlc") or {}
            if not ts or not q.get("last_price"):
                continue
            d = ts.date() if isinstance(ts, datetime) else date.fromisoformat(str(ts)[:10])
            if d == now.date() and (now.hour, now.minute) < (15, 40):
                continue                  # session still open: no final candle yet
            out[k.split(":", 1)[1]] = {"date": d.isoformat(), "open": ohlc.get("open"), "high": ohlc.get("high"),
                                      "low": ohlc.get("low"), "close": q["last_price"], "volume": q.get("volume")}
    return out


def _trading_days_between(conn: sqlite3.Connection, a: str, b: str, ref: str = "NIFTY 50") -> int:
    """Index trading days strictly between dates a and b."""
    return conn.execute("SELECT COUNT(*) FROM prices_daily WHERE symbol=? AND date>? AND date<?", (ref, a, b)).fetchone()[0]


def store_candles(conn: sqlite3.Connection, symbol: str, candles: list[dict], source: str = "kite") -> int:
    rows = []
    for c in candles:
        d = c["date"]
        d = d.date().isoformat() if isinstance(d, datetime) else str(d)[:10]
        if c.get("close") is None:
            continue
        rows.append((symbol, d, c.get("open"), c.get("high"), c.get("low"), c["close"], c.get("volume"), source))
    conn.executemany(
        """INSERT INTO prices_daily (symbol, date, open, high, low, close, volume, source) VALUES (?,?,?,?,?,?,?,?)
           ON CONFLICT(symbol, date) DO UPDATE SET open=excluded.open, high=excluded.high, low=excluded.low,
             close=excluded.close, volume=excluded.volume, source=excluded.source""",
        rows,
    )
    return len(rows)


def sync_prices(conn: sqlite3.Connection, cfg: Config, kite, symbols: list[str], full: bool = False,
                sleep: Callable[[float], None] = time.sleep, progress: Callable[[str], None] | None = None,
                quotes: dict[str, dict] | None = None, max_requests: int | None = None) -> dict:
    """Fetch missing daily candles for each symbol. Returns counts and per-symbol problems.

    quotes: today's candles from quote_candles(); a stock whose stored history
    reaches the trading day before the quote's date takes the quote and needs no
    history request. max_requests: stop history requests after this many (the
    daily run uses it to spread a whole-market backfill over several days);
    stocks left over are counted in stats['deferred'].
    """
    today = now_ist().date()
    history_start = date.fromisoformat(str(cfg.get("prices.history_start", "2010-01-01")))
    pacer = _Pacer(MIN_SECONDS_BETWEEN_CALLS, sleep)
    stats = {"symbols": 0, "candles": 0, "requests": 0, "problems": {}, "from_quotes": 0, "deferred": 0}
    quotes = quotes or {}
    for i, sym in enumerate(symbols, 1):
        token = token_for(conn, sym)
        if token is None:
            stats["problems"][sym] = "not in the Kite instrument list"
            continue
        state = conn.execute("SELECT last_date FROM price_sync_state WHERE symbol=?", (sym,)).fetchone()
        start = history_start if full or not state or not state[0] else date.fromisoformat(state[0]) + timedelta(days=1)
        if start > today:
            continue
        q = quotes.get(sym)
        if (q and not full and state and state[0] and q["date"] > state[0]
                and _trading_days_between(conn, state[0], q["date"]) == 0):
            stats["candles"] += store_candles(conn, sym, [q], source="kite_quote")
            conn.execute("UPDATE price_sync_state SET last_date=?, synced_at=? WHERE symbol=?",
                         (q["date"], now_ist().isoformat(), sym))
            stats["from_quotes"] += 1
            stats["symbols"] += 1
            if stats["from_quotes"] % 200 == 0:
                conn.commit()
            continue
        if max_requests is not None and stats["requests"] >= max_requests:
            stats["deferred"] += 1
            continue
        got = 0
        try:
            for a, b in _chunks(start, today):
                pacer.wait()
                candles = kite.historical_data(token, datetime.combine(a, datetime.min.time()),
                                               datetime.combine(b, datetime.max.time().replace(microsecond=0)), "day")
                stats["requests"] += 1
                got += store_candles(conn, sym, candles)
        except Exception as exc:
            stats["problems"][sym] = f"{type(exc).__name__}: {exc}"
            conn.commit()
            continue
        conn.commit()
        span = conn.execute("SELECT MIN(date), MAX(date) FROM prices_daily WHERE symbol=?", (sym,)).fetchone()
        conn.execute(
            """INSERT INTO price_sync_state (symbol, instrument_token, first_date, last_date, synced_at)
               VALUES (?,?,?,?,?) ON CONFLICT(symbol) DO UPDATE SET instrument_token=excluded.instrument_token,
               first_date=excluded.first_date, last_date=excluded.last_date, synced_at=excluded.synced_at""",
            (sym, token, span[0], span[1], now_ist().isoformat()),
        )
        conn.commit()
        stats["symbols"] += 1
        stats["candles"] += got
        if progress and (i % 100 == 0 or i == len(symbols)):
            progress(f"prices: {i}/{len(symbols)} symbols, {stats['candles']} candles")
    conn.commit()
    return stats


# ---------------------------------------------------------------- reading


def closes(conn: sqlite3.Connection, symbol: str, start: date | None = None, end: date | None = None) -> list[tuple[str, float]]:
    q, params = "SELECT date, close FROM prices_daily WHERE symbol=?", [symbol]
    if start:
        q += " AND date>=?"
        params.append(start.isoformat())
    if end:
        q += " AND date<=?"
        params.append(end.isoformat())
    return [(r[0], r[1]) for r in conn.execute(q + " ORDER BY date", params)]


def close_on_or_before(conn: sqlite3.Connection, symbol: str, d: date, strict: bool = False) -> tuple[str, float] | None:
    op = "<" if strict else "<="
    row = conn.execute(f"SELECT date, close FROM prices_daily WHERE symbol=? AND date {op} ? ORDER BY date DESC LIMIT 1",
                       (symbol, d.isoformat())).fetchone()
    return (row[0], row[1]) if row else None


def close_on_or_after(conn: sqlite3.Connection, symbol: str, d: date, strict: bool = False) -> tuple[str, float] | None:
    op = ">" if strict else ">="
    row = conn.execute(f"SELECT date, close FROM prices_daily WHERE symbol=? AND date {op} ? ORDER BY date LIMIT 1",
                       (symbol, d.isoformat())).fetchone()
    return (row[0], row[1]) if row else None
