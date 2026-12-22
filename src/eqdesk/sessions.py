"""NSE trading sessions: configured holidays plus holidays inferred from the stored price history."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from .config import Config


def inferred_holidays(conn: sqlite3.Connection, symbol: str = "NIFTY 50", since: str = "2010-01-01") -> set[str]:
    """Weekdays inside the stored Nifty history with no bar: past exchange holidays."""
    rows = [r[0] for r in conn.execute("SELECT date FROM prices_daily WHERE symbol=? AND date>=? ORDER BY date",
                                       (symbol, since))]
    if len(rows) < 2:
        return set()
    have, out = set(rows), set()
    d, end = date.fromisoformat(rows[0]), date.fromisoformat(rows[-1])
    while d < end:
        if d.weekday() < 5 and d.isoformat() not in have:
            out.add(d.isoformat())
        d += timedelta(days=1)
    return out


def holidays(conn: sqlite3.Connection | None, cfg: Config) -> set[str]:
    out = {str(h) for h in (cfg.market_holidays or [])}
    if conn is not None:
        out |= inferred_holidays(conn)
    return out


def is_session(d: date, hol: set[str]) -> bool:
    return d.weekday() < 5 and d.isoformat() not in hol


def next_session(d: date, hol: set[str]) -> date:
    d += timedelta(days=1)
    while not is_session(d, hol):
        d += timedelta(days=1)
    return d


def prev_session(d: date, hol: set[str]) -> date:
    d -= timedelta(days=1)
    while not is_session(d, hol):
        d -= timedelta(days=1)
    return d


def coverage_warning(cfg: Config, today: date) -> str | None:
    """A warning when no holiday is configured for the next 60 days' year (the list needs a yearly update)."""
    yr = (today + timedelta(days=60)).year
    if not any(str(h).startswith(str(yr)) for h in (cfg.market_holidays or [])):
        return (f"no NSE holidays configured for {yr}: add them under market.holidays in config/settings.yaml "
                "(NSE publishes the list in December)")
    return None
