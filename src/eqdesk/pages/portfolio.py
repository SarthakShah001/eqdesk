"""Stage 4: the portfolio page, reports/portfolio/README.md (+ value.svg, sectors.svg).

Holdings and day change come from the latest Kite snapshot; XIRR, tax lots,
realised gains and dividends need the Console tradebook imported. Built from
the local store only.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

from ..config import Config, now_ist
from ..desk import calendar as cal
from ..desk import implied_move as im
from ..metrics import fy_label
from ..portfolio import lots as lots_mod
from ..portfolio import perf, snapshot, tax, trades
from .chart import hbar_chart, lakhs, price_chart


def inr(v: float | None, dp: int = 0) -> str:
    """Indian digit grouping: 12,34,567."""
    if v is None:
        return "n/a"
    neg = v < 0
    s = f"{abs(v):.{dp}f}"
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return ("-" if neg else "") + "₹" + whole + (f".{frac}" if frac else "")


def _pct(v: float | None, signed: bool = True, dp: int = 1) -> str:
    if v is None:
        return "n/a"
    return f"{v:+.{dp}f}%" if signed else f"{v:.{dp}f}%"


def _qty(q: float) -> str:
    return f"{q:,.0f}" if abs(q - round(q)) < 1e-6 else f"{q:,.2f}"


def gather(conn: sqlite3.Connection, cfg: Config, today: date | None = None) -> dict:
    """Everything the page, the brief and the CLI summary show, computed once."""
    today = today or now_ist().date()
    bench = str(cfg.get("portfolio.benchmark", "NIFTY 50"))
    snap = snapshot.latest(conn)
    snap_date = snapshot.latest_date(conn)
    holdings = []
    for h in snap:
        px = h["last_price"] or h["close_price"] or h["average_price"]
        holdings.append({
            "symbol": h["symbol"], "qty": h["quantity"], "avg": h["average_price"], "price": px,
            "value": px * h["quantity"], "cost": (h["average_price"] or 0) * h["quantity"],
            "day_pct": ((h["last_price"] / h["close_price"] - 1) * 100) if h["last_price"] and h["close_price"] else None,
            "day_change": (h["last_price"] - h["close_price"]) * h["quantity"] if h["last_price"] and h["close_price"] else 0.0,
        })
    holdings.sort(key=lambda r: -r["value"])
    value = sum(h["value"] for h in holdings)
    cost = sum(h["cost"] for h in holdings)
    for h in holdings:
        h["weight"] = h["value"] / value if value else 0.0
        h["pnl"] = h["value"] - h["cost"]
        h["pnl_pct"] = (h["value"] / h["cost"] - 1) * 100 if h["cost"] else None
    daily = conn.execute("SELECT * FROM portfolio_daily ORDER BY date").fetchall()
    out = {"today": today, "benchmark": bench, "snap_date": snap_date, "holdings": holdings, "value": value,
           "cost": cost, "day_change": sum(h["day_change"] for h in holdings),
           "cash": daily[-1]["cash"] if daily else None, "daily": daily, "coverage": trades.coverage(conn)}

    # tradebook-based: lots, gains, XIRR, dividends
    if out["coverage"]:
        book = lots_mod.replay(conn, cfg, today)
        px_now = {s: lots_mod.price_now(conn, s, today) for s in {l.symbol for l in book.open_lots()}}
        lot_value = sum(l.quantity * (px_now.get(l.symbol) or 0) for l in book.open_lots())
        missing_px = sorted(s for s, p in px_now.items() if p is None)
        flows = list(book.flows)
        price_only = perf.xirr(flows + [(today, lot_value)]) if not missing_px else None
        div_flows = [(d, q * a) for d, _, q, a in book.dividends if d <= today]
        with_div = perf.xirr(flows + div_flows + [(today, lot_value)]) if not missing_px else None
        mir = perf.mirror(conn, flows, bench, today) if flows else None
        unreal = tax.unrealised_by_lot(book, {k: v for k, v in px_now.items() if v}, today)
        fy = tax.by_fy(book)
        cur = fy.get(fy_label(today)) or tax.FYGains(fy_label(today))
        est = tax.estimate(cur, cfg)
        kite_qty = {h["symbol"]: h["qty"] for h in holdings}
        out.update({
            "book": book, "lot_value": lot_value, "missing_px": missing_px, "xirr": price_only, "xirr_div": with_div,
            "mirror": mir, "unrealised": unreal, "fy": fy, "fy_now": cur, "estimate": est,
            "harvest": tax.harvest_room(unreal, est["exemption_left"]),
            "lt_soon": tax.turning_long_term(unreal, today, int(cfg.get("portfolio.lt_soon_days", 60))),
            "reconcile": lots_mod.reconcile(book, kite_qty) if holdings else [],
            "dividends": div_flows,
        })

    # exposure and risk on today's weights
    values = {h["symbol"]: h["value"] for h in holdings if h["value"] > 0}
    out["exposure"] = perf.exposure(conn, values) if values else None
    out["risk"] = perf.risk(conn, values, bench, today) if values else None

    # events with rupees at stake
    held = {h["symbol"]: h for h in holdings}
    ev = []
    for e in cal.upcoming(conn, today, today + timedelta(days=30), list(held)):
        if e["symbol"] not in held:
            continue
        snaps = [s for s in im.latest_for_event(conn, e["id"]) if s["underlying"] == e["symbol"]]
        mv = snaps[0]["move_pct"] if snaps else None
        ev.append({"event": e, "value": held[e["symbol"]]["value"], "implied": mv,
                   "swing": held[e["symbol"]]["value"] * mv / 100 if mv else None})
    out["events"] = ev
    out["positions"] = conn.execute(
        "SELECT * FROM positions_snapshots WHERE date=(SELECT MAX(date) FROM positions_snapshots) AND quantity<>0 "
        "ORDER BY exchange, symbol").fetchall()
    return out


def build(conn: sqlite3.Connection, cfg: Config, today: date | None = None) -> tuple[str, dict[str, str]]:
    g = gather(conn, cfg, today)
    today = g["today"]
    charts: dict[str, str] = {}
    L = ["# Portfolio", "",
         f"_Personal portfolio page generated {now_ist().strftime('%d %b %Y %H:%M')} IST from Kite snapshots"
         + (" and your Console tradebook" if g["coverage"] else "") + ". Not advice._", ""]

    if not g["holdings"] and not g["coverage"]:
        L += ["No holdings stored yet. Run `eqdesk daily` or `eqdesk portfolio` after `eqdesk login`; "
              "for XIRR and tax lots, also `eqdesk import-tradebook FILE` with the CSV from Console "
              "(Reports > Tradebook).", ""]
        return "\n".join(L), charts

    # ---------------- summary
    L += ["## Summary", ""]
    if g["holdings"]:
        pnl = g["value"] - g["cost"]
        L.append(f"- **Value {inr(g['value'])}** across {len(g['holdings'])} stocks, as of the "
                 f"{date.fromisoformat(g['snap_date']).strftime('%d %b %Y')} session.")
        L.append(f"- Invested {inr(g['cost'])} at Kite's average prices; unrealised {inr(pnl)} "
                 f"({_pct(pnl / g['cost'] * 100 if g['cost'] else None)}).")
        prev = g["value"] - g["day_change"]
        L.append(f"- Day change {inr(g['day_change'])} ({_pct(g['day_change'] / prev * 100 if prev else None, dp=2)}).")
        if g["cash"] is not None:
            L.append(f"- Cash and margin in the equity segment: {inr(g['cash'])}.")
        stale = (today - date.fromisoformat(g["snap_date"])).days
        if stale > 4:
            L.append(f"- The latest snapshot is {stale} days old: run `eqdesk portfolio` after `eqdesk login`.")
    if g["coverage"]:
        c = g["coverage"]
        if g.get("missing_px"):
            L.append(f"- XIRR needs a current price for {', '.join(g['missing_px'])}: run `eqdesk sync prices`.")
        elif g.get("xirr") is not None:
            L.append(f"- **XIRR {_pct(g['xirr'] * 100)}** a year on price alone"
                     + (f", {_pct(g['xirr_div'] * 100)} with estimated dividends"
                        if g.get("xirr_div") is not None and g["dividends"] else "")
                     + f", over trades from {c['first']} to {c['last']}.")
            m = g.get("mirror")
            if m and m.get("xirr") is not None:
                diff = (g["xirr"] - m["xirr"]) * 100
                L.append(f"- The same rupees in and out of the {g['benchmark']} price index, on the same days, would be worth "
                         f"{inr(m['value'])} now against {inr(g['lot_value'])}: XIRR {_pct(m['xirr'] * 100)}, so you are "
                         f"{abs(diff):.1f} points a year {'ahead' if diff >= 0 else 'behind'} on price.")
            elif m is None:
                L.append(f"- The {g['benchmark']} comparison needs index prices back to {c['first']}: run `eqdesk sync prices --full`.")
        if g.get("reconcile"):
            L.append(f"- XIRR and lots cover the tradebook only; {len(g['reconcile'])} stock(s) differ from Kite's holdings "
                     "(see Reconciliation below).")
    else:
        L.append("- For XIRR, tax lots and realised gains, import the tradebook from Console (Reports > Tradebook, CSV): "
                 "`eqdesk import-tradebook FILE`.")
    L.append("")
    if len(g["daily"]) >= 2:
        series = [(r["date"], r["market_value"]) for r in g["daily"]]
        invested = [(r["date"], r["invested"]) for r in g["daily"]]
        charts["value.svg"] = price_chart(series, invested, "Portfolio value since the first snapshot",
                                          labels=("Market value", "Invested at average price"), fmt=lakhs)
        L += ["![Portfolio value](value.svg)", ""]

    # ---------------- holdings
    if g["holdings"]:
        nxt = {}
        for e in g["events"]:
            nxt.setdefault(e["event"]["symbol"], e["event"])
        L += ["## Holdings", "", "| Stock | Qty | Avg | Last | Value | Weight | P&L | P&L % | Day | Next event |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
        for h in g["holdings"]:
            e = nxt.get(h["symbol"])
            ev = f"{cal.KIND_LABEL.get(e['kind'], e['kind'])} {date.fromisoformat(e['event_date']).strftime('%d %b')}" if e else ""
            L.append(f"| [{h['symbol']}](../stocks/{h['symbol']}.md) | {_qty(h['qty'])} | {inr(h['avg'], 2)} | "
                     f"{inr(h['price'], 2)} | {inr(h['value'])} | {h['weight'] * 100:.1f}% | {inr(h['pnl'])} | "
                     f"{_pct(h['pnl_pct'])} | {_pct(h['day_pct'], dp=2)} | {ev} |")
        L.append("")

    # ---------------- exposure and risk
    x = g["exposure"]
    if x:
        L += ["## Exposure", ""]
        charts["sectors.svg"] = hbar_chart(x["sectors"], "Weight by sector")
        L += ["![Weight by sector](sectors.svg)", ""]
        L.append(f"- Largest position {x['weights'][0][0]} at {x['weights'][0][1] * 100:.1f}%; top five "
                 f"{x['top5'] * 100:.1f}% of the book.")
        L.append(f"- Diversified like {x['effective_n']:.1f} equal-weight stocks (inverse of the sum of squared weights).")
        uncl = dict(x["sectors"]).get("Unclassified")
        if uncl:
            L.append(f"- {uncl * 100:.1f}% has no sector: sectors come from the index constituents file "
                     "(`eqdesk universe import nifty500 FILE`).")
        L.append("")
    r = g["risk"]
    if r:
        L += ["## Risk, last 12 months at today's weights", "",
              f"- Volatility {r['vol_pct']:.1f}% a year against {r['bench_vol_pct']:.1f}% for the {g['benchmark']}; "
              f"beta {r['beta']:.2f}." if r["beta"] is not None else f"- Volatility {r['vol_pct']:.1f}% a year.",
              f"- Worst fall from a high: {r['max_drawdown_pct']:.1f}%. Return over the window: {_pct(r['return_pct'])}.",
              f"- Uses split-adjusted closes over {r['days']} sessions; {r['coverage'] * 100:.0f}% of the book by value has a "
              "full year of prices. A what-if on today's weights, not your actual past returns.", ""]

    # ---------------- events
    if g["events"]:
        L += ["## Events in the next 30 days", "", "| Date | Stock | Event | Position | Implied move | Rupees at stake |",
              "|---|---|---|---:|---:|---:|"]
        for e in g["events"]:
            ev = e["event"]
            L.append(f"| {date.fromisoformat(ev['event_date']).strftime('%a %d %b')} | {ev['symbol']} | "
                     f"{cal.KIND_LABEL.get(ev['kind'], ev['kind'])} | {inr(e['value'])} | "
                     f"{'±' + format(e['implied'], '.2f') + '%' if e['implied'] else 'n/a'} | "
                     f"{'±' + inr(e['swing']) if e['swing'] else 'n/a'} |")
        L += ["", "_Rupees at stake: position value times the options market's implied move to the expiry after the event._", ""]

    # ---------------- tax lots
    if g["coverage"]:
        L += _tax_section(g, cfg)

    # ---------------- positions
    if g["positions"]:
        L += ["## Open positions", "", "| Exchange | Instrument | Product | Qty | Avg | Last | P&L |", "|---|---|---|---:|---:|---:|---:|"]
        for p in g["positions"]:
            L.append(f"| {p['exchange']} | {p['symbol']} | {p['product']} | {_qty(p['quantity'])} | {inr(p['average_price'], 2)} | "
                     f"{inr(p['last_price'], 2)} | {inr(p['pnl'])} |")
        L.append("")
    return "\n".join(L).rstrip() + "\n", charts


def _tax_section(g: dict, cfg: Config) -> list[str]:
    L = ["## Capital gains and tax lots", ""]
    cur, est = g["fy_now"], g["estimate"]
    L += [f"### {cur.label} so far", "",
          f"- Short-term {inr(cur.stcg)}, long-term {inr(cur.ltcg)}" + (f", intraday {inr(cur.intraday)}" if cur.intraday else "") + ".",
          f"- Rough tax on these: {inr(est['tax'])} (short-term at {est['st_rate']:g}%, long-term at {est['lt_rate']:g}% above "
          f"{inr(est['exemption'])}). Long-term exemption left this year: **{inr(est['exemption_left'])}**."]
    if cur.unmatched_qty:
        L.append(f"- {_qty(cur.unmatched_qty)} shares sold this year have no matching buy in the tradebook, so their gain "
                 "isn't counted.")
    L += ["", "_A guide, not a tax computation: before surcharge and cess, ignoring carried-forward losses, STT and charges. "
          "Rates from settings (portfolio.tax)._", ""]

    if g["harvest"]:
        L += ["### Long-term gains that fit in this year's exemption", "",
              "| Stock | Bought | Shares | Cost | Now | Gain realised |", "|---|---|---:|---:|---:|---:|"]
        for h in g["harvest"]:
            l = h["lot"]
            L.append(f"| {l.symbol} | {l.acquired} | {_qty(h['qty'])} | {inr(l.cost, 2)} | {inr(h['price'], 2)} | {inr(h['gain_used'])} |")
        L += ["", "_Selling and buying back these shares would reset their cost higher with no tax this year; the buy-back "
              "starts a new 12-month clock. Pre-Feb-2018 lots may owe less than shown (grandfathering)._", ""]

    if g["lt_soon"]:
        days = int(cfg.get("portfolio.lt_soon_days", 60))
        L += [f"### Lots turning long-term in the next {days} days", "",
              "| Stock | Bought | Shares | Long-term from | Unrealised |", "|---|---|---:|---|---:|"]
        for r in g["lt_soon"]:
            l = r["lot"]
            L.append(f"| {l.symbol} | {l.acquired} | {_qty(l.quantity)} | {r['lt_from']} | {inr(r['gain'])} |")
        L += ["", "_A gain realised before the date is taxed as short-term; a loss realised before it can be set off "
              "against short- and long-term gains alike._", ""]

    years = sorted(g["fy"].values(), key=lambda x: x.label, reverse=True)
    if years:
        L += ["### Realised by financial year", "", "| Year | Short-term | Long-term | Intraday | Sales |", "|---|---:|---:|---:|---:|"]
        for y in years[:8]:
            L.append(f"| {y.label} | {inr(y.stcg)} | {inr(y.ltcg)} | {inr(y.intraday)} | {y.sales} |")
        L.append("")

    divs: dict[str, float] = {}
    for d, amt in g["dividends"]:
        divs[fy_label(d)] = divs.get(fy_label(d), 0.0) + amt
    if divs:
        L += ["### Dividends (estimated)", "", "| Year | " + " | ".join(sorted(divs)[-6:]) + " |",
              "|---" * (min(len(divs), 6) + 1) + "|",
              "| Received | " + " | ".join(inr(divs[k]) for k in sorted(divs)[-6:]) + " |", "",
              "_Shares held at each ex-date times the declared dividend, before TDS._", ""]

    if g["reconcile"] or g["book"].notes:
        L += ["### Reconciliation", ""]
        for r in g["reconcile"]:
            L.append(f"- {r['symbol']}: lots hold {_qty(r['lots'])}, Kite shows {_qty(r['kite'])}. "
                     + ("Buys before the tradebook starts, an IPO allotment or a transfer in? Add them with "
                        "`eqdesk import-tradebook --manual FILE`." if r["diff"] > 0 else
                        "A sale or transfer out the tradebook doesn't have, or a corporate action not in the store."))
        for n in g["book"].notes[:20]:
            L.append(f"- {n}")
        L.append("")
    return L


def write(cfg: Config, md: str, charts: dict[str, str]) -> Path:
    out = cfg.reports_dir / "portfolio"
    out.mkdir(parents=True, exist_ok=True)
    (out / "README.md").write_text(md, encoding="utf-8")
    for name, svg in charts.items():
        if svg:
            (out / name).write_text(svg, encoding="utf-8")
    return out / "README.md"


def brief_lines(conn: sqlite3.Connection, cfg: Config, today: date | None = None) -> list[str]:
    """A short Portfolio section for the daily brief; empty when there are no holdings."""
    if not snapshot.latest_date(conn):
        return []
    g = gather(conn, cfg, today)
    if not g["holdings"]:
        return []
    prev = g["value"] - g["day_change"]
    L = ["## Portfolio", "",
         f"{inr(g['value'])} in {len(g['holdings'])} stocks; day change {inr(g['day_change'])} "
         f"({_pct(g['day_change'] / prev * 100 if prev else None, dp=2)}) on the "
         f"{date.fromisoformat(g['snap_date']).strftime('%d %b')} session."]
    movers = sorted((h for h in g["holdings"] if h["day_pct"] is not None), key=lambda h: -abs(h["day_change"]))[:3]
    if movers:
        L[-1] += " Biggest moves: " + ", ".join(f"{h['symbol']} {_pct(h['day_pct'], dp=2)} ({inr(h['day_change'])})"
                                                 for h in movers) + "."
    soon = [e for e in g["events"] if e["event"]["event_date"] <= (g["today"] + timedelta(days=7)).isoformat()]
    if soon:
        L.append("")
        L.append("This week: " + "; ".join(
            f"{e['event']['symbol']} {cal.KIND_LABEL.get(e['event']['kind'], e['event']['kind']).lower()} "
            f"{date.fromisoformat(e['event']['event_date']).strftime('%a %d')}"
            + (f", ±{inr(e['swing'])} implied" if e["swing"] else "") for e in soon) + ".")
    if g.get("lt_soon"):
        nxt = g["lt_soon"][0]
        L.append("")
        L.append(f"{len(g['lt_soon'])} lot(s) turn long-term soon; next: {nxt['lot'].symbol} on {nxt['lt_from']}.")
    L += ["", "Details: reports/portfolio/README.md", ""]
    return L
