"""Stock setups, defined once: the research backtests them and the outlook screens today's stocks with them.

Each stock's history becomes a `Series` of split-adjusted arrays with the rolling values the rules need.
A rule looks only at data up to and including session i.
"""

from __future__ import annotations

import sqlite3
from collections import deque
from dataclasses import dataclass, field

from ..datalayer import adjust


@dataclass
class Series:
    symbol: str
    dates: list[str]
    close: list[float]
    open: list[float]
    volume: list[float]
    raw: list[float] = field(default_factory=list)                   # unadjusted close, for rupee floors
    _ps: list[float] = field(default_factory=list, repr=False)      # prefix sums of close
    _pv: list[float] = field(default_factory=list, repr=False)      # prefix sums of volume
    hi252: list[float | None] = field(default_factory=list, repr=False)  # max close of the 252 sessions before i

    def __post_init__(self):
        s = v = 0.0
        self._ps, self._pv = [0.0], [0.0]
        for c, vol in zip(self.close, self.volume):
            s += c
            v += vol or 0
            self._ps.append(s)
            self._pv.append(v)
        # rolling max of the previous 252 closes (monotonic deque)
        dq: deque[int] = deque()
        self.hi252 = []
        for i, c in enumerate(self.close):
            while dq and dq[0] < i - 252:
                dq.popleft()
            self.hi252.append(self.close[dq[0]] if dq and i >= 252 else None)
            while dq and self.close[dq[-1]] <= c:
                dq.pop()
            dq.append(i)

    def sma(self, i: int, n: int) -> float | None:
        return (self._ps[i + 1] - self._ps[i + 1 - n]) / n if i + 1 >= n else None

    def vavg(self, i: int, n: int) -> float | None:
        return (self._pv[i + 1] - self._pv[i + 1 - n]) / n if i + 1 >= n else None

    def ret(self, i: int, n: int) -> float | None:
        return (self.close[i] / self.close[i - n] - 1) * 100 if i >= n and self.close[i - n] > 0 else None

    def rsi(self, i: int, n: int = 14) -> float | None:
        if i < n:
            return None
        g = l_ = 0.0
        for k in range(i - n + 1, i + 1):
            ch = self.close[k] - self.close[k - 1]
            g += max(ch, 0)
            l_ += max(-ch, 0)
        return 100.0 if l_ == 0 else 100 - 100 / (1 + g / l_)


def load(conn: sqlite3.Connection, symbol: str, start: str | None = None) -> Series | None:
    """Split-adjusted closes and opens (the open scaled by the same factor as that day's close), raw volume."""
    adj = dict(adjust.clean_history(adjust.adjusted_closes(conn, symbol)))
    q = "SELECT date, open, close, volume FROM prices_daily WHERE symbol=?" + (" AND date>=?" if start else "") + " ORDER BY date"
    rows = conn.execute(q, (symbol, start) if start else (symbol,)).fetchall()
    d, c, o, v, raw = [], [], [], [], []
    for r in rows:
        if r[0] not in adj or not r[2]:
            continue
        f = adj[r[0]] / r[2]
        d.append(r[0])
        c.append(adj[r[0]])
        o.append((r[1] or r[2]) * f)
        v.append(r[3] or 0)
        raw.append(r[2])
    return Series(symbol, d, c, o, v, raw) if len(d) >= 30 else None


def tradable(s: Series, i: int, min_price: float, min_traded_cr: float) -> bool:
    """Point in time: price and 20-session average traded value (₹ crore) as they were on session i."""
    if i < 20 or not s.raw:
        return False
    if s.raw[i] < min_price:
        return False
    tv = sum(s.raw[k] * (s.volume[k] or 0) for k in range(i - 19, i + 1)) / 20 / 1e7
    return tv >= min_traded_cr


# ------------------------------------------------------------------ rules


def dip_in_uptrend(s: Series, i: int, ctx=None) -> bool:
    r5, s200 = s.ret(i, 5), s.sma(i, 200)
    return r5 is not None and s200 is not None and r5 < -8 and s.close[i] > s200


def high_on_volume(s: Series, i: int, ctx=None) -> bool:
    hi, v5, v50 = s.hi252[i], s.vavg(i, 5), s.vavg(i, 50)
    return hi is not None and bool(v50) and s.close[i] >= hi and v5 > 1.5 * v50


def near_high(s: Series, i: int, ctx=None) -> bool:
    hi = s.hi252[i]
    return hi is not None and s.close[i] >= hi * 0.97


def _pullback(s: Series, i: int, min_r126: float, above50: bool) -> bool:
    s20, s50, s200, r126 = s.sma(i, 20), s.sma(i, 50), s.sma(i, 200), s.ret(i, 126)
    if None in (s20, s50, s200, r126):
        return False
    if not (s.close[i] > s200 and s50 > s200 and -5 <= (s.close[i] / s20 - 1) * 100 <= 0 and r126 > min_r126):
        return False
    if above50 and s.close[i] <= s50:
        return False
    rsi = s.rsi(i)
    return rsi is not None and rsi < 45


def strong_pullback(s: Series, i: int, ctx=None) -> bool:
    return _pullback(s, i, 25, True)


def plain_pullback(s: Series, i: int, ctx=None) -> bool:
    return _pullback(s, i, 10, False)


def falling_knife(s: Series, i: int, ctx=None) -> bool:
    r5, s200 = s.ret(i, 5), s.sma(i, 200)
    return r5 is not None and s200 is not None and r5 < -8 and s.close[i] < s200


def held_up(s: Series, i: int, ctx=None) -> bool:
    """Up over 5 sessions while the market fell over 2%, above its 50-day. ctx: date -> market 5-day return."""
    m = (ctx or {}).get(s.dates[i])
    r5, s50 = s.ret(i, 5), s.sma(i, 50)
    return m is not None and m < -2 and r5 is not None and r5 > 0 and s50 is not None and s.close[i] > s50


def weak_downtrend(s: Series, i: int, ctx=None) -> bool:
    """For the avoid list: below the 50- and 200-day, 50-day under the 200-day, down over a month."""
    s50, s200, r21 = s.sma(i, 50), s.sma(i, 200), s.ret(i, 21)
    return None not in (s50, s200, r21) and s.close[i] < s50 < s200 and r21 < 0


SETUPS = {
    "dip_in_uptrend": ("Dip in an uptrend", "fell over 8% in 5 sessions while above its 200-day average", dip_in_uptrend),
    "high_on_volume": ("52-week high on volume", "closed at a 52-week high with 5-day volume over 1.5× the 50-day", high_on_volume),
    "near_high": ("Near the 52-week high", "within 3% of the 52-week closing high", near_high),
    "strong_pullback": ("Pullback in a strong uptrend", "6-month return over 25%, above the 50-day, 0–5% under the 20-day, RSI under 45", strong_pullback),
    "plain_pullback": ("Pullback in an uptrend", "above the 200-day, 50-day above the 200-day, 0–5% under the 20-day, RSI under 45", plain_pullback),
    "falling_knife": ("Falling knife", "fell over 8% in 5 sessions while below its 200-day average", falling_knife),
    "held_up": ("Held up in a falling market", "up over 5 sessions while the Nifty 500 fell over 2%, above its 50-day", held_up),
}
