"""Tax lots: replay every trade first-in first-out, with splits, bonuses and dividends.

Indian rules for listed equity, as this module applies them:
- Buys and sells of one stock on one day net off first; the matched part is
  intraday (speculative) and never becomes a lot.
- What's left of a sell matches the oldest lots first (FIFO).
- A lot held more than 12 months is long-term.
- Lots bought on or before 31 Jan 2018 are grandfathered: cost is the higher
  of actual cost and the lower of that day's high and the sale price.
- A split rescales lots (more shares, lower cost each, same date). A bonus
  creates a new lot at zero cost, dated the ex-date (the allotment date,
  which starts the holding period, is a day or two later).

Dividends are estimated as shares held at the ex-date times the declared
amount, dated the ex-date (payment usually follows within 30 days).
"""

from __future__ import annotations

import math
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

from ..config import Config
from ..datalayer import prices


@dataclass
class Lot:
    symbol: str
    acquired: date
    quantity: float
    cost: float                 # per share, after any split rescaling
    origin: str = "buy"         # buy | bonus


@dataclass
class Realised:
    symbol: str
    sold: date
    quantity: float
    proceeds: float             # per share
    acquired: date | None
    cost: float | None          # per share, actual
    tax_cost: float | None      # per share, after grandfathering
    kind: str                   # STCG | LTCG | intraday | unmatched
    note: str = ""

    @property
    def gain(self) -> float | None:
        if self.tax_cost is None:
            return None
        return (self.proceeds - self.tax_cost) * self.quantity


@dataclass
class Book:
    lots: dict[str, list[Lot]] = field(default_factory=lambda: defaultdict(list))
    realised: list[Realised] = field(default_factory=list)
    dividends: list[tuple[date, str, float, float]] = field(default_factory=list)   # (ex_date, symbol, qty, per share)
    flows: list[tuple[date, float]] = field(default_factory=list)                   # trades only: buys < 0, sells > 0
    notes: list[str] = field(default_factory=list)

    def held(self, symbol: str) -> float:
        return sum(l.quantity for l in self.lots.get(symbol, []))

    def open_lots(self) -> list[Lot]:
        return [l for ls in self.lots.values() for l in ls if l.quantity > 1e-9]


def add_years(d: date, n: int) -> date:
    try:
        return d.replace(year=d.year + n)
    except ValueError:              # 29 Feb
        return d.replace(year=d.year + n, day=28)


def is_long_term(acquired: date, sold: date) -> bool:
    return sold > add_years(acquired, 1)


def long_term_from(acquired: date) -> date:
    """First day a sale counts as long-term."""
    from datetime import timedelta

    return add_years(acquired, 1) + timedelta(days=1)


def _actions(conn: sqlite3.Connection, symbol: str, after: str, upto: str) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT * FROM corporate_actions WHERE symbol=? AND kind IN ('split','bonus','dividend')
           AND ex_date > ? AND ex_date <= ? ORDER BY ex_date,
           CASE kind WHEN 'split' THEN 0 WHEN 'bonus' THEN 1 ELSE 2 END""",
        (symbol, after, upto),
    ).fetchall()


def _gf_value(conn: sqlite3.Connection, symbol: str, gf_date: date, sold: date) -> tuple[float | None, str]:
    """Grandfathering price per share in today's share terms, or (None, why)."""
    row = conn.execute("SELECT high, close FROM prices_daily WHERE symbol=? AND date=?",
                       (symbol, gf_date.isoformat())).fetchone()
    if not row:
        return None, f"no {gf_date} price for {symbol}"
    px = row["high"] or row["close"]
    # stored candles may or may not carry later splits; price_adjustments says which
    for a in conn.execute(
        """SELECT a.kind, a.ratio_from, a.ratio_to, p.status FROM corporate_actions a
           LEFT JOIN price_adjustments p ON p.action_id=a.id
           WHERE a.symbol=? AND a.kind='split' AND a.ex_date > ? AND a.ex_date <= ?""",
        (symbol, gf_date.isoformat(), sold.isoformat()),
    ):
        if not a["ratio_from"] or not a["ratio_to"]:
            return None, f"{symbol} split after {gf_date} has no ratio"
        if a["status"] == "applied":          # raw candles hold the pre-split price
            px *= a["ratio_to"] / a["ratio_from"]
        elif a["status"] != "already_adjusted":
            return None, f"{symbol}: can't tell if the {gf_date} price is split-adjusted"
    return px, ""


def replay(conn: sqlite3.Connection, cfg: Config, upto: date) -> Book:
    gf_date = date.fromisoformat(str(cfg.get("portfolio.tax.grandfather_date", "2018-01-31")))
    book = Book()
    by_symbol: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for t in conn.execute("SELECT * FROM trades WHERE trade_date <= ? ORDER BY trade_date, executed_at, side",
                          (upto.isoformat(),)):
        by_symbol[t["symbol"]].append(t)

    for sym, trades in by_symbol.items():
        days: dict[str, list[sqlite3.Row]] = defaultdict(list)
        for t in trades:
            days[t["trade_date"]].append(t)
            book.flows.append((date.fromisoformat(t["trade_date"]),
                               (-1 if t["side"] == "buy" else 1) * t["quantity"] * t["price"]))
        acts = _actions(conn, sym, trades[0]["trade_date"], upto.isoformat())
        # merge actions and trade days in date order; an ex-date acts before that day's trades
        timeline = sorted([(a["ex_date"], 0, a) for a in acts] + [(d, 1, rows) for d, rows in days.items()],
                          key=lambda x: (x[0], x[1]))
        lots = book.lots[sym]
        for d_iso, typ, item in timeline:
            d = date.fromisoformat(d_iso)
            if typ == 0:
                _apply_action(book, sym, lots, item, d)
            else:
                _apply_day(conn, book, sym, lots, item, d, gf_date)
        book.lots[sym] = [l for l in lots if l.quantity > 1e-9]
    return book


def _apply_action(book: Book, sym: str, lots: list[Lot], a: sqlite3.Row, d: date) -> None:
    held = sum(l.quantity for l in lots)
    if held <= 1e-9:
        return
    if a["kind"] == "dividend":
        if a["amount"]:
            book.dividends.append((d, sym, held, float(a["amount"])))
        return
    rf, rt = a["ratio_from"], a["ratio_to"]
    if not rf or not rt:
        book.notes.append(f"{sym} {a['kind']} on {d} has no ratio; lots not adjusted")
        return
    if a["kind"] == "split":
        mult = rf / rt                       # face value rf -> rt: shares x rf/rt
        for l in lots:
            l.quantity *= mult
            l.cost /= mult
    elif a["kind"] == "bonus":
        new = math.floor(held * rf / rt + 1e-6)   # rf new shares for every rt held
        if new > 0:
            lots.append(Lot(sym, d, float(new), 0.0, "bonus"))


def _apply_day(conn, book: Book, sym: str, lots: list[Lot], rows: list[sqlite3.Row], d: date, gf_date: date) -> None:
    bq = sum(r["quantity"] for r in rows if r["side"] == "buy")
    bv = sum(r["quantity"] * r["price"] for r in rows if r["side"] == "buy")
    sq = sum(r["quantity"] for r in rows if r["side"] == "sell")
    sv = sum(r["quantity"] * r["price"] for r in rows if r["side"] == "sell")
    b_avg = bv / bq if bq else 0.0
    s_avg = sv / sq if sq else 0.0
    intraday = min(bq, sq)
    if intraday > 0:
        book.realised.append(Realised(sym, d, intraday, s_avg, d, b_avg, b_avg, "intraday"))
    if bq - intraday > 1e-9:
        lots.append(Lot(sym, d, bq - intraday, b_avg, "buy"))
    remaining = sq - intraday
    while remaining > 1e-9 and lots:
        lot = lots[0]
        m = min(lot.quantity, remaining)
        lt = is_long_term(lot.acquired, d)
        tax_cost, note = lot.cost, ""
        if lt and lot.acquired <= gf_date:
            fmv, why = _gf_value(conn, sym, gf_date, d)
            if fmv is None:
                note = f"grandfathering not applied: {why}"
            else:
                tax_cost = max(lot.cost, min(fmv, s_avg))
                note = f"grandfathered at ₹{fmv:,.2f}"
        book.realised.append(Realised(sym, d, m, s_avg, lot.acquired, lot.cost, tax_cost, "LTCG" if lt else "STCG", note))
        lot.quantity -= m
        remaining -= m
        if lot.quantity <= 1e-9:
            lots.pop(0)
    if remaining > 1e-9:
        book.realised.append(Realised(sym, d, remaining, s_avg, None, None, None, "unmatched",
                                      "sold more than the tradebook shows bought"))
        book.notes.append(f"{sym}: sold {remaining:g} more shares on {d} than the imported trades bought "
                          "(trades before the tradebook's start, a transfer in, or a missing corporate action)")


def reconcile(book: Book, kite_holdings: dict[str, float]) -> list[dict]:
    """Differences between the replayed lots and Kite's holdings, by symbol."""
    out = []
    for sym in sorted(set(kite_holdings) | {s for s, ls in book.lots.items() if ls}):
        mine, kite = book.held(sym), kite_holdings.get(sym, 0.0)
        if abs(mine - kite) > 1e-6:
            out.append({"symbol": sym, "lots": mine, "kite": kite, "diff": kite - mine})
    return out


def price_now(conn: sqlite3.Connection, symbol: str, on: date) -> float | None:
    row = conn.execute("SELECT last_price, close_price FROM holdings_snapshots WHERE symbol=? AND date<=? "
                       "ORDER BY date DESC LIMIT 1", (symbol, on.isoformat())).fetchone()
    snap_px = (row["last_price"] or row["close_price"]) if row else None
    px = prices.close_on_or_before(conn, symbol, on)
    snap_d = conn.execute("SELECT MAX(date) FROM holdings_snapshots WHERE symbol=? AND date<=?",
                          (symbol, on.isoformat())).fetchone()[0]
    if snap_px and (not px or (snap_d and snap_d >= px[0])):
        return float(snap_px)
    return px[1] if px else None
