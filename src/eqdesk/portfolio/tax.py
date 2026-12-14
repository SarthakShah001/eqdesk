"""Capital gains by financial year from the replayed lots. A rough guide, not a tax computation.

Rates and the long-term exemption come from settings (portfolio.tax). The
estimate sets short-term losses off against long-term gains, ignores
carried-forward losses, surcharge, cess, STT and charges, and treats
intraday results as business income it doesn't estimate tax on.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from ..config import Config
from ..metrics import fy_label
from .lots import Book, is_long_term, long_term_from


@dataclass
class FYGains:
    label: str
    stcg: float = 0.0
    ltcg: float = 0.0
    intraday: float = 0.0
    unmatched_qty: float = 0.0
    sales: int = 0


def by_fy(book: Book) -> dict[str, FYGains]:
    out: dict[str, FYGains] = {}
    for r in book.realised:
        g = out.setdefault(fy_label(r.sold), FYGains(fy_label(r.sold)))
        g.sales += 1
        if r.kind == "unmatched":
            g.unmatched_qty += r.quantity
        elif r.kind == "intraday":
            g.intraday += r.gain or 0.0
        elif r.kind == "LTCG":
            g.ltcg += r.gain or 0.0
        else:
            g.stcg += r.gain or 0.0
    return out


def estimate(g: FYGains, cfg: Config) -> dict:
    st_rate = float(cfg.get("portfolio.tax.stcg_rate", 20.0)) / 100
    lt_rate = float(cfg.get("portfolio.tax.ltcg_rate", 12.5)) / 100
    exemption = float(cfg.get("portfolio.tax.ltcg_exemption", 125000))
    st, lt = g.stcg, g.ltcg
    if st < 0 < lt:                    # short-term loss can absorb long-term gain; not the other way
        absorbed = min(-st, lt)
        lt -= absorbed
        st += absorbed
    taxable_lt = max(0.0, lt - exemption)
    return {
        "tax": max(0.0, st) * st_rate + taxable_lt * lt_rate,
        "exemption_left": max(0.0, exemption - max(0.0, lt)),
        "st_rate": st_rate * 100, "lt_rate": lt_rate * 100, "exemption": exemption,
    }


def unrealised_by_lot(book: Book, prices_now: dict[str, float], on: date) -> list[dict]:
    out = []
    for l in book.open_lots():
        px = prices_now.get(l.symbol)
        if px is None:
            continue
        out.append({"lot": l, "price": px, "gain": (px - l.cost) * l.quantity,
                    "long_term": is_long_term(l.acquired, on), "lt_from": long_term_from(l.acquired)})
    return out


def harvest_room(rows: list[dict], exemption_left: float, min_gain: float = 1000.0) -> list[dict]:
    """Shares that could be sold (and bought back) this year with their long-term gain inside
    the exemption.

    Demat sales go first-in first-out, so a stock qualifies only through its
    oldest lots: the run of long-term, in-profit lots at the front of its
    queue. Stocks with the biggest such gain come first. `rows` must keep each
    stock's lots in acquisition order, as unrealised_by_lot returns them.
    """
    fronts: dict[str, list[dict]] = {}
    blocked: set[str] = set()
    for r in rows:
        sym = r["lot"].symbol
        if sym in blocked:
            continue
        if r["long_term"] and r["gain"] > 0:
            fronts.setdefault(sym, []).append(r)
        else:
            blocked.add(sym)
    left, out = exemption_left, []
    for sym in sorted(fronts, key=lambda s: -sum(r["gain"] for r in fronts[s])):
        for r in fronts[sym]:
            if left <= 0:
                return out
            per_share = r["price"] - r["lot"].cost
            qty = min(r["lot"].quantity, int(left // per_share))
            if qty > 0 and qty * per_share >= min_gain:
                out.append({**r, "qty": qty, "gain_used": qty * per_share})
                left -= qty * per_share
            if qty < r["lot"].quantity:
                break          # later lots of this stock can't be sold before this one is used up
    return out


def turning_long_term(rows: list[dict], on: date, within_days: int) -> list[dict]:
    out = [r for r in rows if not r["long_term"] and 0 <= (r["lt_from"] - on).days <= within_days]
    return sorted(out, key=lambda r: r["lt_from"])


def current_fy(on: date) -> str:
    return fy_label(on)
