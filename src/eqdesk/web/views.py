"""The app's pages, built from the local store on each request.

Every number comes from code over stored data (Kite prices, BSE filings and
results, your Kite holdings). Outside text (company names, filing headlines)
is escaped; links to filings are limited to http(s).
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta

from .. import metrics, universe
from ..config import Config, now_ist
from ..desk import calendar as cal
from ..desk import filings as fil
from ..quant import grades as gr
from ..quant.inputs import FACTOR_LABELS, FACTORS, MEASURE_LABELS
from . import data
from .ui import (S1, S2, Charts, card, chg, cls, cr, date_badge, dv, esc, grade_chip, group_in, inr, kpi, layout, note,
                 num, pct, spark, stat, table)

NIFTY = "NIFTY 50"
STRIP = ["NIFTY 50", "NIFTY BANK", "NIFTY MIDCAP 150", "NIFTY SMLCAP 250", "NIFTY IT", "INDIA VIX"]
TABS = [("summary", "Summary"), ("financials", "Financials"), ("valuation", "Valuation"), ("growth", "Growth"),
        ("profitability", "Profitability"), ("momentum", "Momentum"), ("dividends", "Dividends"),
        ("ownership", "Ownership"), ("peers", "Peers"), ("filings", "Filings")]
GENERAL_ROWS = [("revenue", "Revenue", "cr"), ("other_income", "Other income", "cr"), ("total_income", "Total income", "cr"),
                ("expenses", "Total expenses", "cr"), ("employee_cost", "Employee cost", "cr"), ("ebitda", "EBITDA", "cr"),
                ("opm_pct", "EBITDA margin", "pct"), ("depreciation", "Depreciation", "cr"), ("interest", "Finance cost", "cr"),
                ("exceptional", "Exceptional items", "cr"), ("pbt", "Profit before tax", "cr"), ("tax", "Tax", "cr"),
                ("net_profit", "Net profit", "cr"), ("npm_pct", "Net margin", "pct"), ("eps", "EPS (₹)", "inr")]
BANK_ROWS = [("interest_earned", "Interest earned", "cr"), ("interest_expended", "Interest expended", "cr"),
             ("nii", "Net interest income", "cr"), ("other_income", "Other income", "cr"),
             ("total_income", "Total income", "cr"), ("employee_cost", "Employee cost", "cr"),
             ("operating_profit", "Operating profit (pre-provision)", "cr"), ("provisions", "Provisions", "cr"),
             ("pbt", "Profit before tax", "cr"), ("tax", "Tax", "cr"), ("net_profit", "Net profit", "cr"),
             ("eps", "EPS (₹)", "inr"), ("gnpa_pct", "Gross NPA %", "pct"), ("nnpa_pct", "Net NPA %", "pct"),
             ("roa_pct", "ROA % (quarter)", "pct"), ("cet1_pct", "CET1 %", "pct")]
BS_ROWS = [("total_assets", "Total assets", "cr"), ("current_assets", "Current assets", "cr"),
           ("cash", "Cash and equivalents", "cr"), ("bank_balances", "Other bank balances", "cr"),
           ("current_investments", "Current investments", "cr"), ("receivables", "Trade receivables", "cr"),
           ("inventories", "Inventories", "cr"), ("ppe", "Property, plant and equipment", "cr"),
           ("cwip", "Capital work in progress", "cr"), ("goodwill", "Goodwill", "cr"),
           ("noncurrent_investments", "Non-current investments", "cr"),
           ("total_liabilities", "Total liabilities", "cr"), ("current_liabilities", "Current liabilities", "cr"),
           ("payables", "Trade payables", "cr"), ("borrowings_lt", "Long-term borrowings", "cr"),
           ("borrowings_st", "Short-term borrowings", "cr"), ("total_debt", "Total debt", "cr"),
           ("total_equity", "Total equity", "cr"), ("equity_parent", "Equity, owners of the company", "cr")]
BS_BANK_ROWS = [("total_assets", "Total assets", "cr"), ("advances", "Advances", "cr"), ("investments", "Investments", "cr"),
                ("cash_rbi", "Cash and balances with RBI", "cr"), ("bank_balances", "Balances with banks, call money", "cr"),
                ("deposits", "Deposits", "cr"), ("borrowings", "Borrowings", "cr"), ("bank_capital", "Capital", "cr"),
                ("bank_reserves", "Reserves and surplus", "cr"), ("total_equity", "Total equity", "cr")]
CF_ROWS = [("cfo", "Cash from operations", "cr"), ("capex", "Capital expenditure", "cr"),
           ("cfi", "Cash from investing", "cr"), ("cff", "Cash from financing", "cr"),
           ("dividends_paid", "Dividends paid", "cr")]
STRONG = {"total_assets", "total_equity", "total_debt", "cfo", "advances", "deposits", "fcf",
          "revenue", "ebitda", "net_profit", "nii", "operating_profit", "interest_earned"}


def _val(v, kind: str) -> str:
    if v is None:
        return "–"
    if kind == "cr":
        return group_in(v, 0 if abs(v) >= 100 else 1)
    if kind == "pct":
        return f"{v:.1f}%"
    if kind == "inr":
        return f"{v:,.2f}"
    return num(v)


def _plabel(pe: str, ptype: str) -> str:
    d = date.fromisoformat(pe)
    return d.strftime("%b %y") if ptype == "Q" else f"FY{str(d.year)[2:]}"


# ------------------------------------------------------------------ shared bits


def ticker(conn: sqlite3.Connection) -> str:
    out = []
    for s in STRIP:
        q = data.quote(conn, s)
        if q:
            name = s.replace("NIFTY ", "").title() if s != "NIFTY 50" else "Nifty 50"
            out.append(f'<span><b>{esc(name)}</b>{group_in(q["price"], 2)} {chg(q["day_pct"])}</span>')
    return "".join(out)


def page(conn, title: str, body: str, active: str, charts: Charts | None = None, refresh: int | None = None) -> str:
    return layout(title, body, active, ticker(conn), refresh=refresh, charts=charts)


def search(conn: sqlite3.Connection, q: str, limit: int = 10) -> list[dict]:
    q = (q or "").strip().upper()
    if not q:
        return []
    rows = conn.execute(
        """SELECT symbol, name, CASE WHEN symbol=? THEN 0 WHEN symbol LIKE ? THEN 1 WHEN UPPER(name) LIKE ? THEN 2 ELSE 3 END AS k
           FROM securities WHERE symbol LIKE ? OR UPPER(name) LIKE ? ORDER BY k, LENGTH(symbol), symbol LIMIT ?""",
        (q, q + "%", q + "%", "%" + q + "%", "%" + q + "%", limit)).fetchall()
    out = [{"symbol": r[0], "name": r[1]} for r in rows]
    seen = {r["symbol"] for r in out}
    if len(out) < limit:     # held or priced symbols that have no securities row yet
        for r in conn.execute("""SELECT symbol FROM (SELECT symbol FROM holdings_snapshots UNION SELECT symbol FROM
                                 price_sync_state) WHERE symbol LIKE ? AND symbol NOT LIKE '%:%' ORDER BY LENGTH(symbol), symbol LIMIT ?""",
                              (q + "%", limit)):
            if r[0] not in seen:
                out.append({"symbol": r[0], "name": None})
                seen.add(r[0])
    if len(out) < limit:
        for r in conn.execute("""SELECT tradingsymbol, name FROM instruments WHERE exchange='NSE' AND segment='NSE'
                                 AND instrument_type='EQ' AND instr(tradingsymbol,'-')=0 AND (tradingsymbol LIKE ? OR UPPER(name) LIKE ?)
                                 ORDER BY LENGTH(tradingsymbol) LIMIT ?""", (q + "%", "%" + q + "%", limit)):
            if r[0] not in seen:
                out.append({"symbol": r[0], "name": r[1]})
                seen.add(r[0])
    return out[:limit]


def _grade_cells(facs: dict | None, small: bool = True) -> str:
    cells = []
    for f in gr.FACTOR_ORDER + ["composite"]:
        g = (facs or {}).get(f)
        cells.append(f'<td class="r" data-v="{dv(g["score"]) if g else ""}">{grade_chip(g["grade"] if g else None, small)}</td>')
    return "".join(cells)


GRADE_HEADS = [("Val", "num", "valuation"), ("Gro", "num", "growth"), ("Prof", "num", "profitability"),
               ("Mom", "num", "momentum"), ("Earn", "num", "earnings"), ("Overall", "num", "composite")]


# ------------------------------------------------------------------ dashboard


def dashboard(conn: sqlite3.Connection, cfg: Config) -> tuple[str, str, Charts]:
    ch = Charts()
    today = now_ist().date()
    # index tiles
    tiles = []
    for s in ["NIFTY 50", "NIFTY BANK", "NIFTY MIDCAP 150", "NIFTY SMLCAP 250"]:
        q = data.quote(conn, s)
        if not q:
            continue
        ser = [c for _, c in data.series(conn, s, today - timedelta(days=120))]
        name = {"NIFTY 50": "Nifty 50", "NIFTY BANK": "Nifty Bank", "NIFTY MIDCAP 150": "Nifty Midcap 150",
                "NIFTY SMLCAP 250": "Nifty Smallcap 250"}[s]
        tiles.append(kpi(name, group_in(q["price"], 2), f'{chg(q["day_pct"])} <span class="tiny">{esc(q["date"])}</span>',
                         spark(ser)))
    body = [f'<div class="head mb"><div><h1>Dashboard</h1><div class="muted">{today.strftime("%A, %d %B %Y")}</div></div></div>']
    if tiles:
        body.append(f'<div class="grid g4 mb">{"".join(tiles)}</div>')
    else:
        body.append(note("No index prices yet. Log in to Kite and sync (Status page), or run <code>eqdesk daily</code>.") +
                    '<div class="mb"></div>')

    # portfolio + events
    from ..pages import portfolio as pf

    try:
        g = pf.gather(conn, cfg, today)
    except Exception:  # noqa: BLE001
        g = None
    left = ""
    if g and g["holdings"]:
        pnl = g["value"] - g["cost"]
        dv_pct = g["day_change"] / (g["value"] - g["day_change"]) * 100 if g["value"] - g["day_change"] else None
        rows = []
        for h in g["holdings"][:8]:
            rows.append(f'<tr><td><a class="sym" href="/stocks/{esc(h["symbol"])}">{esc(h["symbol"])}</a></td>'
                        f'<td class="r">{inr(h["price"], 2)}</td><td class="r">{chg(h["day_pct"])}</td>'
                        f'<td class="r">{inr(h["value"])}</td><td class="r">{chg(h["pnl_pct"], 1)}</td>'
                        f'<td class="r">{h["weight"] * 100:.1f}%</td></tr>')
        left = card(
            f'<div class="grid g3 mb"><div><div class="tiny">VALUE</div><div style="font-size:22px;font-weight:650">{inr(g["value"])}</div></div>'
            f'<div><div class="tiny">TODAY</div><div style="font-size:18px;font-weight:600" class="{cls(g["day_change"])}">'
            f'{"+" if g["day_change"] > 0 else ""}{inr(g["day_change"])} <span class="small">{pct(dv_pct, 2)}</span></div></div>'
            f'<div><div class="tiny">UNREALISED</div><div style="font-size:18px;font-weight:600" class="{cls(pnl)}">'
            f'{"+" if pnl > 0 else ""}{inr(pnl)} <span class="small">{pct(pnl / g["cost"] * 100 if g["cost"] else None)}</span></div></div></div>'
            + table([("Stock", ""), ("Price", "r"), ("Day", "r"), ("Value", "r"), ("P&L", "r"), ("Weight", "r")], rows),
            "Portfolio", '<a href="/portfolio">Open →</a>')
    else:
        left = card('<p class="muted">No holdings snapshot yet. It is taken from Kite on each sync.</p>', "Portfolio")

    evs = cal.upcoming(conn, today, today + timedelta(days=21), universe.members(conn))
    ev_items = "".join(
        f'<li>{date_badge(e["event_date"])}<div class="what">{_event_link(e)}<br><small>{esc(e["kind"].replace("_", " "))}'
        f'{" · estimated" if e["estimated"] else ""}</small></div></li>' for e in evs[:9])
    right = card(f'<ul class="list">{ev_items}</ul>' if ev_items else '<p class="empty">Nothing in the next three weeks.</p>',
                 "Upcoming events", '<a href="/events">All →</a>')
    body.append(f'<div class="grid g32 mb">{left}{right}</div>')

    # watchlist with grades + movers
    as_of, gt = data.grade_rows(conn)
    follow = universe.members(conn)
    rets = data.bulk_returns(conn, follow)
    wrows = []
    for s in follow:
        r = rets.get(s, {})
        wrows.append(f'<tr><td><a class="sym" href="/stocks/{esc(s)}">{esc(s)}</a></td>'
                     f'<td class="r" data-v="{dv(r.get("price"))}">{inr(r.get("price"), 2) if r else "n/a"}</td>'
                     f'<td class="r" data-v="{dv(r.get("1D"))}">{chg(r.get("1D"))}</td>'
                     f'<td class="r" data-v="{dv(r.get("1M"))}">{chg(r.get("1M"), 1)}</td>'
                     f'<td class="r" data-v="{dv(r.get("1Y"))}">{chg(r.get("1Y"), 1)}</td>{_grade_cells(gt.get(s))}</tr>')
    wl = card(table([("Stock", "text"), ("Price", "num"), ("1D", "num"), ("1M", "num"), ("1Y", "num")] + GRADE_HEADS,
                    wrows, sortable=True) if wrows else '<p class="empty">Add stocks to config/watchlist.yaml.</p>',
              "Watchlist and holdings", f'<span class="tiny">grades as of {esc(as_of) if as_of else "never: run eqdesk grades"}</span>',
              cls_="flush")

    movers = _movers(conn)
    body.append(f'<div class="grid g32 mb">{wl}{movers}</div>')

    # leaders + filings
    leaders = _leaders(gt)
    filings_html = _filings_list(conn, follow, days=7, limit=10)
    body.append(f'<div class="grid g2">{leaders}{card(filings_html, "Filings this week", "")}</div>')
    return "Dashboard", "".join(body), ch


def _event_link(e) -> str:
    t = esc(e["title"])
    if e["symbol"]:
        return f'<a href="/stocks/{esc(e["symbol"])}"><b>{esc(e["symbol"])}</b></a> · {t}'
    return f"<b>{t}</b>"


def _movers(conn: sqlite3.Connection) -> str:
    """Biggest moves on the last session among the liquid list (or whatever the store has)."""
    end = data.last_date(conn)
    if not end:
        return card('<p class="empty">No prices yet.</p>', "Movers")
    lst = [r[0] for r in conn.execute("SELECT DISTINCT symbol FROM universe_members WHERE list LIKE 'liquid%' "
                                      "OR list IN ('nifty500','watchlist','holdings')")]
    if not lst:
        return card('<p class="empty">No universe yet.</p>', "Movers")
    q = ",".join("?" * len(lst))
    prev = conn.execute("SELECT MAX(date) FROM prices_daily WHERE symbol='NIFTY 50' AND date<?", (end,)).fetchone()[0]
    if not prev:
        return card('<p class="empty">Need two sessions of prices.</p>', "Movers")
    rows = conn.execute(f"""SELECT a.symbol, a.close, (a.close / b.close - 1) * 100 AS ch FROM prices_daily a
                            JOIN prices_daily b ON b.symbol=a.symbol AND b.date=?
                            WHERE a.date=? AND a.symbol IN ({q})""", (prev, end, *lst)).fetchall()
    adj = {r[0] for r in conn.execute("SELECT symbol FROM price_adjustments WHERE ex_date=? AND status='applied'", (end,))}
    rows = [r for r in rows if r[0] not in adj]
    up = sorted((r for r in rows if r[2] > 0), key=lambda r: -r[2])[:6]
    dn = sorted((r for r in rows if r[2] < 0), key=lambda r: r[2])[:6]

    def li(r):
        return (f'<tr><td><a class="sym" href="/stocks/{esc(r[0])}">{esc(r[0])}</a></td><td class="r">{inr(r[1], 2)}</td>'
                f'<td class="r">{chg(r[2])}</td></tr>')

    def block(title, rs):
        if not rs:
            return f'<h3>{title}</h3><p class="empty">None today.</p>'
        return f'<h3>{title}</h3>' + table([("Stock", ""), ("Price", "r"), ("Day", "r")], [li(r) for r in rs])

    body = block("Gainers", up) + block("Losers", dn)
    return card(body, "Movers", f'<span class="tiny">{len(rows)} stocks, {esc(end)}</span>')


def _leaders(gt: dict) -> str:
    if not gt:
        return card('<p class="empty">No grades yet: run <code>eqdesk grades</code> after a sync.</p>', "Top overall grades")
    ranked = sorted((s for s in gt if gt[s].get("composite") and gt[s]["composite"]["score"] is not None),
                    key=lambda s: -gt[s]["composite"]["score"])[:10]
    rows = [f'<tr><td><a class="sym" href="/stocks/{esc(s)}">{esc(s)}</a></td><td class="muted small">'
            f'{esc(gt[s]["composite"]["peer_group"])}</td>{_grade_cells(gt[s])}</tr>' for s in ranked]
    return card(table([("Stock", ""), ("Peer group", "")] + GRADE_HEADS, rows), "Top overall grades",
                '<a href="/screener">Screener →</a>', cls_="flush")


def _filings_list(conn, symbols: list[str], days: int = 7, limit: int = 10, min_imp: int = 3) -> str:
    rows = fil.digest(conn, now_ist() - timedelta(days=days), symbols, min_imp)["shown"][:limit]
    if not rows:
        return '<p class="empty">No important filings.</p>'
    items = []
    for r in rows:
        link = r["attachment_url"] or r["url"]
        href = esc(link) if link and str(link).startswith(("http://", "https://")) else ""
        head = esc(r["headline"] or r["subject"])
        items.append(f'<li><div class="when">{esc(r["published_at"][5:10])}</div><div class="what">'
                     f'<a href="/stocks/{esc(r["symbol"])}"><b>{esc(r["symbol"])}</b></a> '
                     f'<span class="pill">{esc(fil.TAG_LABEL.get(r["tag"], r["tag"]))}</span><br>'
                     f'{f"<a href={chr(34)}{href}{chr(34)} rel=noopener target=_blank>{head}</a>" if href else head}'
                     f'{"<br><small>" + esc(r["summary"]) + "</small>" if r["summary"] else ""}</div></li>')
    return f'<ul class="list">{"".join(items)}</ul>'


# ------------------------------------------------------------------ stock page


def stock(conn: sqlite3.Connection, cfg: Config, sym: str, tab: str = "summary", params: dict | None = None
          ) -> tuple[str, str, Charts]:
    params = params or {}
    ch = Charts()
    today = now_ist().date()
    sec = conn.execute("SELECT * FROM securities WHERE symbol=?", (sym,)).fetchone()
    prof = conn.execute("SELECT * FROM stock_profile WHERE symbol=?", (sym,)).fetchone()
    name = (sec["name"] if sec and sec["name"] else None) or sym
    q = data.quote(conn, sym)
    full = data.series(conn, sym)
    facs = gr.latest_for(conn, sym)
    facs = {k: {**dict(v), "detail": json.loads(v["detail"] or "{}")} for k, v in facs.items()}
    meas = data.measure_values(facs)

    # header
    pills = []
    sector = (prof["sector"] if prof and prof["sector"] else None) or (sec["sector"] if sec else None)
    if sector:
        pills.append(f'<span class="pill blue">{esc(sector)}</span>')
    if prof and prof["industry"]:
        pills.append(f'<span class="pill">{esc(prof["industry"])}</span>')
    for lst in universe.lists_for(conn, sym):
        pills.append(f'<span class="pill">{esc(lst)}</span>')
    codes = f"NSE: {esc(sym)}" + (f" · BSE: {esc(sec['bse_code'])}" if sec and sec["bse_code"] else "")
    pxh = ""
    if q:
        pxh = (f'<div><span class="px">{inr(q["price"], 2)}</span><span class="chg {cls(q["day_pct"])}">'
               f'{"+" if (q["day_abs"] or 0) > 0 else ""}{num(q["day_abs"], 2)} ({pct(q["day_pct"], 2)})</span>'
               f'<div class="meta">Close {date.fromisoformat(q["date"]).strftime("%d %b %Y")}</div></div>')
    head = (f'<div class="qhead"><div><h1>{esc(name)}</h1><div class="meta">{codes}</div><div style="margin-top:6px">'
            f'{"".join(pills)}</div></div>{pxh}</div>')

    # key stats
    rng = metrics.range_52w(full) if full else None
    pe = meas.get("pe")
    if pe is None:
        p2 = metrics.pe_now(conn, sym, today)
        pe = p2.get("pe") if p2 else None
    mcap = (prof["mcap_cr"] if prof and prof["mcap_cr"] else None) or meas.get("mcap_cr")
    dy = metrics.dividend_yield(conn, sym, today)
    b = (data.bases(conn, sym) or ["standalone"])[0]
    rev_ttm = _ttm(conn, sym, "revenue", b)
    np_ttm = _ttm(conn, sym, "net_profit", b)
    prom = data.latest_fund(conn, sym, "promoter_pct", 1)
    rng_html = ""
    if rng and q:
        pos = (q["price"] - rng["low"]) / (rng["high"] - rng["low"]) * 100 if rng["high"] > rng["low"] else 50
        rng_html = (f'<div class="range"><i style="left:calc({max(0, min(100, pos)):.1f}% - 1px)"></i></div>'
                    f'<div class="range-l"><span>{inr(rng["low"], 2)}</span><span>{inr(rng["high"], 2)}</span></div>')
    stats = "".join([
        stat("Market cap", cr(mcap)),
        stat("P/E (TTM)", num(pe, 1) if pe else "n/a"),
        stat("P/B", num(prof["pb"], 2) if prof and prof["pb"] else "n/a", "BSE"),
        stat("ROE", pct(prof["roe_pct"], 1, False) if prof and prof["roe_pct"] else
             pct(meas["roe"], 1, False) if meas.get("roe") is not None else "n/a", "BSE" if prof and prof["roe_pct"] else "TTM"),
        stat("Dividend yield", pct(dy["yield_pct"], 2, False) if dy and dy["yield_pct"] else "none"),
        stat("Revenue (TTM)", cr(rev_ttm)),
        stat("Net profit (TTM)", cr(np_ttm)),
        stat("Promoters", pct(prom[0][1], 1, False) if prom else "n/a"),
        stat("ROCE", pct(meas.get("roce"), 1, False) if meas.get("roce") is not None else "n/a", "TTM"),
        stat("Debt / equity", num(meas.get("debt_equity"), 2) if meas.get("debt_equity") is not None else "n/a"),
        stat("FCF yield", pct(meas.get("fcf_yield"), 1, False) if meas.get("fcf_yield") is not None else "n/a", "TTM"),
        stat("Cash conversion", pct(meas.get("cash_conversion"), 0, False) if meas.get("cash_conversion") is not None
             else "n/a", "CFO / profit"),
        f'<div style="grid-column:span 2"><dt>52-week range</dt><dd>{rng_html or "n/a"}</dd></div>',
    ])
    # grades strip
    gcards = []
    for f in gr.FACTOR_ORDER + ["composite"]:
        g = facs.get(f)
        sc = g["score"] if g else None
        gcards.append(f'<a class="gcard{" overall" if f == "composite" else ""}" href="/stocks/{esc(sym)}?tab={f if f in dict(TABS) else "summary"}" '
                      f'style="color:inherit;text-decoration:none"><div class="lab">{FACTOR_LABELS[f]}</div><div class="row">'
                      f'{grade_chip(g["grade"] if g else None)}<span class="pct">{f"{sc:.0f}th pct" if sc is not None else ""}</span></div></a>')
    gnote = ""
    if facs.get("composite"):
        c = facs["composite"]
        gnote = (f'<div class="tiny" style="margin-top:6px">Ranked within <b>{esc(c["peer_group"])}</b> '
                 f'({c["n_peers"]} stocks) as of {esc(c["as_of"])}. Percentiles: higher is better on every factor.</div>')
    header = card(head + f'<dl class="stats">{stats}</dl><div class="grades">{"".join(gcards)}</div>{gnote}')

    tabs = "".join(f'<a href="/stocks/{esc(sym)}?tab={k}" class="{"on" if k == tab else ""}">{v}</a>' for k, v in TABS)
    fn = {"summary": _tab_summary, "financials": _tab_financials, "valuation": _tab_factor, "growth": _tab_factor,
          "profitability": _tab_factor, "momentum": _tab_factor, "dividends": _tab_dividends,
          "ownership": _tab_ownership, "peers": _tab_peers, "filings": _tab_filings}.get(tab, _tab_summary)
    body = fn(conn, cfg, sym, ch, params=params, tab=tab, facs=facs, full=full, today=today, q=q)
    return sym, header + f'<nav class="tabs">{tabs}</nav>' + body, ch


def _ttm(conn, sym: str, metric: str, basis: str) -> float | None:
    periods, d = data.fund_table(conn, sym, "Q", basis, [metric], 4)
    vals = [d[metric].get(p) for p in periods]
    if len(vals) == 4 and all(v is not None for v in vals):
        ends = [date.fromisoformat(p) for p in periods]
        if all(70 <= (ends[i] - ends[i + 1]).days <= 110 for i in range(3)):
            return sum(vals)
    return None


def _price_chart(conn, ch: Charts, sym: str, full, height: int = 300) -> str:
    if len(full) < 2:
        return '<p class="empty">No stored prices yet: they come from Kite on the next sync.</p>'
    idx = data.series(conn, NIFTY, date.fromisoformat(full[0][0]))
    series = [{"name": sym, "color": S1, "points": [[d, round(c, 2)] for d, c in full]}]
    if idx and sym != NIFTY:
        series.append({"name": "Nifty 50", "color": S2, "points": [[d, round(c, 2)] for d, c in idx], "compare": True})
    return ch.line(series, fmt="inr", ranges=["1M", "3M", "6M", "1Y", "3Y", "5Y", "MAX"], default="1Y",
                   compare_label="Compare with Nifty 50 (rebased to 100)" if len(series) > 1 else None, height=height,
                   title=f"{sym} price", legend=False)


def _tab_summary(conn, cfg, sym, ch, *, facs, full, today, q, **_):
    left = [card(_price_chart(conn, ch, sym, full), "Price", '<span class="tiny">split- and bonus-adjusted</span>')]
    # latest quarter vs a year ago
    b = (data.bases(conn, sym) or ["standalone"])[0]
    periods, d = data.fund_table(conn, sym, "Q", b, ["revenue", "ebitda", "net_profit", "eps", "opm_pct", "nii"], 12)
    if periods:
        p0 = periods[0]
        p4 = (date.fromisoformat(p0).replace(year=date.fromisoformat(p0).year - 1)).isoformat()
        rows = []
        for m, lab, kind in (("revenue", "Revenue", "cr"), ("nii", "Net interest income", "cr"), ("ebitda", "EBITDA", "cr"),
                             ("opm_pct", "EBITDA margin", "pct"), ("net_profit", "Net profit", "cr"), ("eps", "EPS (₹)", "inr")):
            a, bb = d.get(m, {}).get(p0), d.get(m, {}).get(p4)
            if a is None:
                continue
            g = (a / bb - 1) * 100 if bb and bb > 0 and kind != "pct" else None
            delta = f"{a - bb:+.1f} pts" if kind == "pct" and bb is not None else chg(g, 1)
            rows.append(f'<tr><td class="lbl">{lab}</td><td class="r">{_val(a, kind)}</td><td class="r">{_val(bb, kind)}</td>'
                        f'<td class="r">{delta if bb is not None else "–"}</td></tr>')
        left.append(card(table([("", ""), (_plabel(p0, "Q"), "r"), (_plabel(p4, "Q"), "r"), ("YoY", "r")], rows),
                         f"Latest quarter ({b})", '<a href="?tab=financials">All results →</a>'))
        rev = [(p, d["revenue"].get(p)) for p in reversed(periods) if d.get("revenue", {}).get(p) is not None]
        if len(rev) >= 3:
            left.append(card(ch.bars([_plabel(p, "Q") for p, _ in rev], [round(v, 1) for _, v in rev], "Revenue",
                                     fmt="cr", height=190), "Quarterly revenue, ₹ crore"))
    # drivers of the grade
    drivers = []
    for f in gr.FACTOR_ORDER:
        g = facs.get(f)
        if not g:
            continue
        for m, dd in g["detail"].items():
            if isinstance(dd, dict) and dd.get("pct") is not None:
                drivers.append((dd["pct"], m, dd["value"], f))
    right = []
    if drivers:
        drivers.sort()
        best, worst = drivers[::-1][:4], drivers[:4]

        def li(t):
            p_, m, v, f = t
            return (f'<tr><td>{esc(MEASURE_LABELS.get(m, m))}<div class="tiny">{FACTOR_LABELS[f]}</div></td>'
                    f'<td class="r">{num(v, 1)}</td><td class="r" style="width:90px"><div class="bar"><i style="width:{p_:.0f}%"></i></div>'
                    f'<span class="tiny">{p_:.0f}th</span></td></tr>')

        right.append(card("<h3>Strongest</h3>" + table([("Measure", ""), ("Value", "r"), ("Peer pct", "r")], [li(t) for t in best])
                          + "<h3>Weakest</h3>" + table([("Measure", ""), ("Value", "r"), ("Peer pct", "r")], [li(t) for t in worst]),
                          "What drives the grades"))
    pos = _position_html(conn, cfg, sym, today)
    if pos:
        right.append(card(pos, "Your position"))
    evs = [e for e in cal.upcoming(conn, today, today + timedelta(days=60)) if e["symbol"] == sym]
    if evs:
        right.append(card('<ul class="list">' + "".join(
            f'<li>{date_badge(e["event_date"])}<div class="what">{esc(e["title"])}</div></li>' for e in evs) + "</ul>",
            "Upcoming"))
    right.append(card(_filings_list(conn, [sym], days=60, limit=6), "Recent filings", '<a href="?tab=filings">All →</a>'))
    return f'<div class="grid g32"><div class="grid">{"".join(left)}</div><div class="grid" style="align-content:start">{"".join(right)}</div></div>'


def _position_html(conn, cfg, sym, today) -> str:
    from ..portfolio import snapshot

    d = snapshot.latest_date(conn)
    h = conn.execute("SELECT * FROM holdings_snapshots WHERE date=? AND symbol=?", (d, sym)).fetchone() if d else None
    if not h:
        return ""
    px = h["last_price"] or h["close_price"] or h["average_price"]
    cost = (h["average_price"] or 0) * h["quantity"]
    value = px * h["quantity"]
    pnl = value - cost
    body = (f'<dl class="stats" style="border:0;margin:0;grid-template-columns:repeat(2,minmax(0,1fr))">{stat("Shares", f"{h["quantity"]:g}")}{stat("Average cost", inr(h["average_price"], 2))}'
            f'{stat("Value", inr(value))}{stat("Unrealised", f"<span class={cls(pnl)}>{inr(pnl)} ({pct(pnl / cost * 100 if cost else None)})</span>")}</dl>')
    from ..pages.stock import _position

    lines = _position(conn, cfg, sym, today)
    lots = [ln for ln in lines if ln.startswith("|")]
    if lots:
        from .server import render_md

        body += '<div class="md">' + render_md("\n".join(lots)) + "</div>"
    return body + f'<div class="tiny">From the Kite snapshot of {esc(d)}.</div>'


def _hlabel(pe: str, ptype: str) -> str:
    """Indian financial years end in March: Sep 2026 is H1 FY27, Mar 2026 is FY26."""
    d = date.fromisoformat(pe)
    fy = d.year + (1 if d.month > 3 else 0)
    if ptype == "FY":
        return f"FY{str(fy)[2:]}"
    if ptype == "H":
        return f"H1 FY{str(fy)[2:]}" if d.month == 9 else d.strftime("6m to %b %Y")
    return d.strftime("%b %Y")


def _tab_statements(conn, sym, basis, ptype, ctl, is_bank) -> str:
    """Balance sheet (period type BS) or cash flow (H and FY) from the XBRL filings."""
    have = [r[0] for r in conn.execute("SELECT DISTINCT basis FROM fundamentals WHERE symbol=? AND period_type=? "
                                       "AND source='bse_xbrl'", (sym, "BS" if ptype == "BS" else "FY"))]
    if basis not in have and have:
        basis = "consolidated" if "consolidated" in have else have[0]
    title = "Balance sheet" if ptype == "BS" else "Cash flow"
    src = ('<span class="tiny">BSE XBRL filings (from March 2025; earlier years are not filed in this form) '
           '· ₹ crore</span>')
    if ptype == "BS":
        spec = BS_BANK_ROWS if is_bank else BS_ROWS
        periods, d = data.fund_table(conn, sym, "BS", basis, [m for m, _, _ in spec], 6)
        cols = [(p, "BS") for p in periods]
    else:
        spec = CF_ROWS
        pf, df = data.fund_table(conn, sym, "FY", basis, [m for m, _, _ in spec], 4)
        ph, dh = data.fund_table(conn, sym, "H", basis, [m for m, _, _ in spec], 4)
        cols = sorted([(p, "FY") for p in pf] + [(p, "H") for p in ph], key=lambda c: (c[0], c[1] == "FY"),
                      reverse=True)[:6]
        d = {m: {(p, "FY"): v for p, v in df.get(m, {}).items()} | {(p, "H"): v for p, v in dh.get(m, {}).items()}
             for m, _, _ in spec}
    if not cols:
        return card(ctl + note("No balance sheet or cash flow stored yet. They come from the company's XBRL filings "
                               "on BSE in the results sync (<code>eqdesk sync results</code>).", info=True), title)

    def get(m, c):
        return d.get(m, {}).get(c[0] if ptype == "BS" else c)

    heads = [("₹ crore", "")] + [(_hlabel(p, t), "r") for p, t in cols]
    rows = []
    for m, lab, kind in spec:
        if not any(get(m, c) is not None for c in cols):
            continue
        rows.append(f'<tr class="{"strong" if m in STRONG else ""}"><td class="lbl">{lab}</td>' +
                    "".join(f'<td class="r">{_val(get(m, c), kind)}</td>' for c in cols) + "</tr>")
    derived = []
    if ptype == "BS" and not is_bank:
        def ratio(c, f):
            try:
                return f(c)
            except (TypeError, ZeroDivisionError):
                return None
        derived = [
            ("Net debt (debt − cash, bank balances, current investments)", "cr",
             lambda c: get("total_debt", c) - (get("cash", c) or 0) - (get("bank_balances", c) or 0)
             - (get("current_investments", c) or 0)),
            ("Debt / equity", "x", lambda c: get("total_debt", c) / get("total_equity", c)),
            ("Current ratio", "x", lambda c: get("current_assets", c) / get("current_liabilities", c)),
        ]
        derived = [(lab, kind, [ratio(c, f) for c in cols]) for lab, kind, f in derived]
    elif ptype == "BS":
        def ad(c):
            a, dp = get("advances", c), get("deposits", c)
            return a / dp * 100 if a is not None and dp else None
        derived = [("Advances / deposits", "pct", [ad(c) for c in cols])]
    else:
        derived = [("Free cash flow (operations − capex)", "cr",
                    [get("cfo", c) - get("capex", c) if get("cfo", c) is not None and get("capex", c) is not None
                     else None for c in cols])]
    for lab, kind, vals in derived:
        if any(v is not None for v in vals):
            cells = "".join(f'<td class="r">{num(v, 2) + "x" if kind == "x" and v is not None else _val(v, kind) if kind != "x" else "–"}</td>'
                            for v in vals)
            rows.append(f'<tr class="strong"><td class="lbl">{lab}</td>{cells}</tr>')
    foot = ('<p class="tiny">Cash flow is filed for the half year (April–September) and the full year. '
            'Capital expenditure is purchases of fixed and intangible assets.</p>' if ptype != "BS" else "")
    return card(ctl + table(heads, rows) + foot, f"{title} · {basis}", src, cls_="")


def _tab_financials(conn, cfg, sym, ch, *, params, **_):
    bases = data.bases(conn, sym)
    if not bases:
        return card(note("No results stored yet. The next sync pulls them from BSE (<code>eqdesk sync results</code>)."))
    basis = params.get("basis") if params.get("basis") in bases else bases[0]
    ptype = params.get("period") if params.get("period") in ("FY", "BS", "CF") else "Q"
    is_bank = conn.execute("SELECT 1 FROM fundamentals WHERE symbol=? AND metric='interest_earned' LIMIT 1", (sym,)).fetchone()
    spec = BANK_ROWS if is_bank else GENERAL_ROWS
    n = 12 if ptype == "Q" else 8
    periods, d = data.fund_table(conn, sym, ptype, basis, [m for m, _, _ in spec], n)
    periods_cols = periods[:8] if ptype == "Q" else periods[:6]
    seg_b = "".join(f'<a href="?tab=financials&basis={b}&period={ptype}" class="{"on" if b == basis else ""}">{b.title()}</a>'
                    for b in bases)
    seg_p = "".join(f'<a href="?tab=financials&basis={basis}&period={p}" class="{"on" if p == ptype else ""}">{lab}</a>'
                    for p, lab in (("Q", "Quarterly"), ("FY", "Annual"), ("BS", "Balance sheet"), ("CF", "Cash flow")))
    ctl = f'<div class="ctl"><div class="seg">{seg_p}</div><div class="seg">{seg_b}</div></div>'
    if ptype in ("BS", "CF"):
        return _tab_statements(conn, sym, basis, ptype, ctl, bool(is_bank))
    if not periods_cols:
        return card(ctl + '<p class="empty">No periods of this kind stored.</p>', "Results")
    heads = [("₹ crore", "")] + [(_plabel(p, ptype), "r") for p in periods_cols]
    rows = []
    for m, lab, kind in spec:
        vals = d.get(m, {})
        if not any(vals.get(p) is not None for p in periods_cols):
            continue
        rows.append(f'<tr class="{"strong" if m in STRONG else ""}"><td class="lbl">{lab}</td>' +
                    "".join(f'<td class="r">{_val(vals.get(p), kind)}</td>' for p in periods_cols) + "</tr>")
        if m in ("revenue", "net_profit", "nii", "eps"):
            yo = []
            for p in periods_cols:
                pd_ = date.fromisoformat(p)
                prev = (pd_.replace(year=pd_.year - 1)).isoformat() if not (pd_.month == 2 and pd_.day == 29) else None
                a, bb = vals.get(p), vals.get(prev) if prev else None
                g = (a / bb - 1) * 100 if a is not None and bb and bb > 0 else None
                yo.append(f'<td class="r">{chg(g, 1) if g is not None else "–"}</td>')
            rows.append(f'<tr class="sub"><td class="lbl">&nbsp;&nbsp;YoY growth</td>{"".join(yo)}</tr>')
    out = [card(ctl + table(heads, rows), f"Results · {basis}",
                '<span class="tiny">BSE filings · amounts in ₹ crore</span>', cls_="")]
    # charts
    for m, lab in (("revenue", "Revenue"), ("net_profit", "Net profit")):
        ser = [(p, d.get(m, {}).get(p)) for p in reversed(periods)]
        ser = [(p, v) for p, v in ser if v is not None]
        if len(ser) >= 3:
            out.append(card(ch.bars([_plabel(p, ptype) for p, _ in ser], [round(v, 1) for _, v in ser], lab, fmt="cr",
                                    signed=(m == "net_profit")), f"{lab}, ₹ crore"))
    # full filed statement for the latest period
    p0 = periods_cols[0]
    lines = conn.execute("SELECT label, value, unit FROM results_lines WHERE symbol=? AND basis=? AND period_end=? "
                         "AND period_type=? ORDER BY line_no", (sym, basis, p0, ptype)).fetchall()
    if lines:
        lr = [f'<tr><td class="lbl">{esc(r["label"])}</td><td class="r">'
              f'{_val(r["value"], "cr" if r["unit"] == "inr_cr" else "pct" if r["unit"] == "pct" else "inr") if r["value"] is not None else "–"}'
              f'</td><td class="tiny">{esc({"inr_cr": "₹ cr", "inr": "₹", "pct": "%", "count": "", "text": ""}.get(r["unit"], ""))}</td></tr>'
              for r in lines]
        out.append(card(table([("Line as filed", ""), (_plabel(p0, ptype), "r"), ("", "")], lr),
                        f"Full statement as filed · {_plabel(p0, ptype)}"))
    return f'<div class="grid">{out[0]}<div class="grid g2">{"".join(out[1:3])}</div>{"".join(out[3:])}</div>'


def _factor_table(conn, sym, factor: str, facs: dict) -> str:
    g = facs.get(factor)
    if not g:
        return note("No grade yet for this factor: run <code>eqdesk grades</code> after a sync.", info=True)
    _, table_all = data.grade_rows(conn)
    med = data.peer_medians(table_all, g["peer_group"], factor)
    rows = []
    for m, dd in g["detail"].items():
        if not isinstance(dd, dict):
            continue
        p_ = dd.get("pct")
        rows.append(f'<tr><td>{esc(MEASURE_LABELS.get(m, m))}</td><td class="r">{num(dd.get("value"), 1)}</td>'
                    f'<td class="r">{num(med.get(m), 1)}</td><td class="r" style="width:140px">'
                    + (f'<div class="bar"><i style="width:{p_:.0f}%"></i></div><span class="tiny">{p_:.0f}th percentile</span>'
                       if p_ is not None else '<span class="tiny">no data</span>') + "</td></tr>")
    sc = g["score"]
    head = (f'<div class="ctl"><div>{grade_chip(g["grade"])} <b style="margin-left:6px">{FACTOR_LABELS[factor]}</b>'
            f'<span class="muted small"> · score {sc:.0f} of 100</span></div>' if sc is not None else
            f'<div class="ctl"><div>{grade_chip(None)} <b>{FACTOR_LABELS[factor]}</b> <span class="muted small">'
            f'· too few inputs ({g["coverage"] * 100:.0f}% available)</span></div>')
    head += (f'<span class="tiny">vs {esc(g["peer_group"])} · {g["n_peers"]} stocks · {g["coverage"] * 100:.0f}% of inputs</span></div>')
    return head + table([("Measure", ""), ("This stock", "r"), ("Peer median", "r"), ("Rank in peer group", "r")], rows)


def _tab_factor(conn, cfg, sym, ch, *, tab, facs, full, today, **_):
    out = [card(_factor_table(conn, sym, tab, facs), f"{FACTOR_LABELS[tab]} grade")]
    b = (data.bases(conn, sym) or ["standalone"])[0]
    if tab == "valuation":
        hist = metrics.pe_history(conn, sym, 60, today)
        if len(hist) >= 6:
            out.append(card(ch.line([{"name": "P/E", "color": S1, "points": [[d, round(v, 1)] for d, v in hist]}],
                                    fmt="x", height=240, title="P/E history"), "P/E at each month-end",
                            '<span class="tiny">trailing EPS known at the time</span>'))
        sp = metrics.sector_pe(conn, sym, today)
        if sp and sp.get("median"):
            out.append(note(f"Sector median P/E {sp['median']:.1f} across {sp['n']} other {esc(sp['sector'])} stocks in the store.",
                            info=True))
    elif tab == "growth":
        periods, d = data.fund_table(conn, sym, "Q", b, ["revenue", "net_profit", "nii"], 16)
        for m, lab in (("revenue", "Revenue growth, YoY %"), ("net_profit", "Net profit growth, YoY %")):
            labs, vals = [], []
            for p in reversed(periods):
                pd_ = date.fromisoformat(p)
                prev = date(pd_.year - 1, pd_.month, pd_.day if pd_.day <= 28 else 28)
                a = d.get(m, {}).get(p)
                bb = next((v for pp, v in d.get(m, {}).items() if abs((date.fromisoformat(pp) - prev).days) < 5), None)
                if a is not None and bb and bb > 0:
                    labs.append(_plabel(p, "Q"))
                    vals.append(round((a / bb - 1) * 100, 1))
            if len(vals) >= 2:
                out.append(card(ch.bars(labs, vals, lab, fmt="pct", signed=True), lab))
    elif tab == "profitability":
        periods, d = data.fund_table(conn, sym, "Q", b, ["opm_pct", "npm_pct"], 16)
        ser = []
        for m, lab, col in (("opm_pct", "EBITDA margin", S1), ("npm_pct", "Net margin", S2)):
            pts = [[p, round(d[m][p], 2)] for p in reversed(periods) if d.get(m, {}).get(p) is not None]
            if len(pts) >= 2:
                ser.append({"name": lab, "color": col, "points": pts})
        if ser:
            out.append(card(ch.line(ser, fmt="pctabs", height=240, title="Margins"), "Margins by quarter"))
    elif tab == "momentum":
        out.insert(0, card(_price_chart(conn, ch, sym, full), "Price"))
        r_s = metrics.returns(full)
        r_i = metrics.returns(data.series(conn, NIFTY))
        heads = list(metrics.PERIODS)
        rows = [f'<tr><td><b>{esc(sym)}</b></td>' + "".join(f'<td class="r">{chg(r_s[h], 1)}</td>' for h in heads) + "</tr>",
                '<tr><td>Nifty 50</td>' + "".join(f'<td class="r">{chg(r_i[h], 1)}</td>' for h in heads) + "</tr>",
                '<tr class="sub"><td>Difference</td>' + "".join(
                    f'<td class="r">{chg(r_s[h] - r_i[h], 1) if r_s[h] is not None and r_i[h] is not None else "–"}</td>'
                    for h in heads) + "</tr>"]
        out.append(card(table([("Return", "")] + [(h, "r") for h in heads], rows) +
                        '<div class="tiny" style="margin-top:6px">Price returns, split-adjusted; 3Y and 5Y annualised; '
                        'dividends excluded.</div>', "Returns against the Nifty 50"))
    return f'<div class="grid">{"".join(out)}</div>'


def _tab_dividends(conn, cfg, sym, ch, *, today, **_):
    out = []
    dy = metrics.dividend_yield(conn, sym, today)
    divs = metrics.dividends_by_fy(conn, sym, years=10)
    k = [kpi("Dividend yield (12m)", pct(dy["yield_pct"], 2, False) if dy else "n/a",
             f"₹{dy['dps_12m']:.2f} a share, {dy['count']} payments" if dy else ""),
         kpi("Years paid (of last 10)", str(sum(1 for _, v in divs if v > 0)) if divs else "0")]
    if len(divs) >= 2:
        a, b2 = divs[-1][1], divs[0][1]
        yrs = len(divs) - 1
        cagr = ((a / b2) ** (1 / yrs) - 1) * 100 if a > 0 and b2 > 0 else None
        k.append(kpi(f"Dividend growth ({divs[0][0]} to {divs[-1][0]})", pct(cagr, 1) if cagr is not None else "n/a", "a year"))
    out.append(f'<div class="grid g3">{"".join(k)}</div>')
    if divs:
        out.append(card(ch.bars([k_ for k_, _ in divs], [round(v, 2) for _, v in divs], "Dividend per share", fmt="inr",
                                height=200), "Dividend per share by financial year (₹, as declared)"))
    acts = conn.execute("SELECT * FROM corporate_actions WHERE symbol=? ORDER BY ex_date DESC LIMIT 40", (sym,)).fetchall()
    if acts:
        rows = [f'<tr><td>{esc(a["ex_date"])}</td><td><span class="pill">{esc(a["kind"])}</span></td><td>{esc(a["purpose"])}</td>'
                f'<td class="r">{inr(a["amount"], 2) if a["amount"] else ""}</td></tr>' for a in acts]
        out.append(card(table([("Ex-date", ""), ("Kind", ""), ("Purpose", ""), ("₹ / share", "r")], rows),
                        "Corporate actions", cls_="flush"))
    else:
        out.append(card('<p class="empty">No corporate actions stored.</p>', "Corporate actions"))
    return f'<div class="grid">{"".join(out)}</div>'


def _tab_ownership(conn, cfg, sym, ch, **_):
    ms = [("promoter_pct", "Promoters"), ("fii_pct", "Foreign institutions"), ("dii_pct", "Domestic institutions"),
          ("public_pct", "Public (all non-promoters)")]
    series = {m: dict(data.latest_fund(conn, sym, m, 16)) for m, _ in ms}
    periods = sorted({p for s in series.values() for p in s}, reverse=True)[:8]
    if not periods:
        return card(note("No shareholding stored yet. The next sync pulls it from BSE."))
    rows = [f'<tr><td class="lbl">{lab}</td>' + "".join(
        f'<td class="r">{f"{series[m][p]:.2f}%" if p in series[m] else "–"}</td>' for p in periods) + "</tr>" for m, lab in ms]
    out = [card(table([("Holder", "")] + [(_plabel(p, "Q"), "r") for p in periods], rows), "Shareholding pattern",
                '<span class="tiny">BSE · FII and DII from the peer table, latest quarter only at first</span>')]
    pts = [[p, round(v, 2)] for p, v in sorted(series["promoter_pct"].items())]
    if len(pts) >= 2:
        out.append(card(ch.line([{"name": "Promoter holding", "color": S1, "points": pts}], fmt="pctabs", height=220),
                        "Promoter holding"))
    out.append(note("Pledged shares, insider trades and bulk deals are on the feature list (docs/FEATURES.md) "
                    "from BSE's pledge, SAST and deals endpoints.", info=True))
    return f'<div class="grid">{"".join(out)}</div>'


def _tab_peers(conn, cfg, sym, ch, *, facs, **_):
    out = []
    peers = conn.execute("SELECT * FROM peers WHERE symbol=? ORDER BY pos", (sym,)).fetchall()
    _, gt = data.grade_rows(conn)
    if peers:
        rows = []
        for p in peers:
            d = json.loads(p["data"] or "{}")
            name = p["peer_name"]
            known = conn.execute("SELECT 1 FROM securities WHERE symbol=?", (name,)).fetchone()
            link = f'<a class="sym" href="/stocks/{esc(name)}">{esc(name)}</a>' if known else f'<span class="sym">{esc(name)}</span>'
            rows.append(f'<tr><td>{link}</td><td class="r">{inr(d.get("LTP"), 2)}</td><td class="r">{chg(d.get("Change"))}</td>'
                        f'<td class="r" data-v="{dv(d.get("PE"))}">{num(d.get("PE"), 1)}</td>'
                        f'<td class="r" data-v="{dv(d.get("Revenue"))}">{group_in(d["Revenue"], 0) if d.get("Revenue") else "–"}</td>'
                        f'<td class="r" data-v="{dv(d.get("PAT"))}">{group_in(d["PAT"], 0) if d.get("PAT") else "–"}</td>'
                        f'<td class="r" data-v="{dv(d.get("OPM"))}">{num(d.get("OPM"), 1)}%</td>'
                        f'<td class="r" data-v="{dv(d.get("NPM"))}">{num(d.get("NPM"), 1)}%</td>'
                        f'{_grade_cells(gt.get(name))}</tr>')
        q = json.loads(peers[0]["data"] or "{}").get("Results_QuarterName") or ""
        out.append(card(table([("Company", "text"), ("Price", "num"), ("Day", "num"), ("P/E", "num"), ("Revenue ₹cr", "num"),
                               ("Profit ₹cr", "num"), ("OPM", "num"), ("NPM", "num")] + GRADE_HEADS, rows, sortable=True),
                        "BSE peer group", f'<span class="tiny">latest quarter {esc(q)} · BSE</span>', cls_="flush"))
    grp = (facs.get("composite") or {}).get("peer_group")
    if grp and gt:
        same = [s for s, f in gt.items() if f.get("composite") and f["composite"]["peer_group"] == grp]
        same.sort(key=lambda s: -(gt[s]["composite"]["score"] or -1))
        rets = data.bulk_returns(conn, same[:60])
        rows = []
        for s in same[:60]:
            mv = data.measure_values(gt[s])
            r = rets.get(s, {})
            rows.append(f'<tr{" style=background:#f2f6fc" if s == sym else ""}><td><a class="sym" href="/stocks/{esc(s)}">{esc(s)}</a></td>'
                        f'<td class="r" data-v="{dv(mv.get("mcap_cr"))}">{cr(mv.get("mcap_cr"))}</td>'
                        f'<td class="r" data-v="{dv(mv.get("pe"))}">{num(mv.get("pe"), 1)}</td>'
                        f'<td class="r" data-v="{dv(mv.get("revenue_growth"))}">{chg(mv.get("revenue_growth"), 1)}</td>'
                        f'<td class="r" data-v="{dv(mv.get("opm") or mv.get("roa_pct"))}">{num(mv.get("opm") if mv.get("opm") is not None else mv.get("roa_pct"), 1)}</td>'
                        f'<td class="r" data-v="{dv(r.get("1Y"))}">{chg(r.get("1Y"), 1)}</td>{_grade_cells(gt[s])}</tr>')
        out.append(card(table([("Stock", "text"), ("Mkt cap", "num"), ("P/E", "num"), ("Rev growth", "num"),
                               ("EBITDA % / ROA", "num"), ("1Y", "num")] + GRADE_HEADS, rows, sortable=True),
                        f"Graded peers: {grp}", f'<span class="tiny">{len(same)} stocks</span>', cls_="flush"))
    if not out:
        out.append(card('<p class="empty">No peer data yet.</p>'))
    return f'<div class="grid">{"".join(out)}</div>'


def _tab_filings(conn, cfg, sym, ch, **_):
    rows = conn.execute("""SELECT f.*, t.tag, t.importance, t.summary FROM filings f LEFT JOIN filing_tags t ON t.filing_id=f.id
                           WHERE f.symbol=? ORDER BY f.published_at DESC LIMIT 150""", (sym,)).fetchall()
    if not rows:
        return card('<p class="empty">No filings stored for this stock.</p>')
    items = []
    for r in rows:
        link = r["attachment_url"] or r["url"]
        href = esc(link) if link and str(link).startswith(("http://", "https://")) else ""
        head = esc(r["headline"] or r["subject"])
        imp = r["importance"] or 0
        items.append(f'<tr><td>{esc(r["published_at"][:10])}</td><td><span class="pill{" blue" if imp >= 4 else ""}">'
                     f'{esc(fil.TAG_LABEL.get(r["tag"], r["tag"] or "untagged"))}</span></td>'
                     f'<td style="white-space:normal">{f"<a href={chr(34)}{href}{chr(34)} target=_blank rel=noopener>{head}</a>" if href else head}'
                     f'{"<div class=tiny>" + esc(r["summary"]) + "</div>" if r["summary"] else ""}</td>'
                     f'<td class="r">{"●" * imp}</td></tr>')
    return card(table([("Date", ""), ("Type", ""), ("Filing", ""), ("Importance", "r")], items), "Exchange filings",
                f'<span class="tiny">{len(rows)} most recent · BSE</span>', cls_="flush")


# ------------------------------------------------------------------ screener


SCREEN_COLS = [("mcap_cr", "Mkt cap", "cr"), ("pe", "P/E", "x"), ("earnings_yield", "Earn yld", "pct"),
               ("revenue_growth", "Rev gr", "spct"), ("eps_growth", "EPS gr", "spct"), ("opm", "EBITDA %", "pct"),
               ("ret_6m", "6M", "spct")]
CSV_EXTRA = ["roe", "ret_12_1", "ret_3m", "vs_200dma", "profit_growth", "npm"]


def screener_rows(conn: sqlite3.Connection) -> tuple[str | None, list[dict]]:
    as_of, gt = data.grade_rows(conn)
    mine = set(universe.members(conn))
    syms = sorted(gt) if gt else universe.members(conn)
    names = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT symbol, name, sector FROM securities")}
    psec = {r[0]: r[1] for r in conn.execute("SELECT symbol, sector FROM stock_profile")}
    rets = data.bulk_returns(conn, syms)
    out = []
    for s in syms:
        facs = gt.get(s, {})
        mv = data.measure_values(facs)
        r = rets.get(s, {})
        out.append({"symbol": s, "name": names.get(s, (None, None))[0], "sector": psec.get(s) or names.get(s, (None, None))[1],
                    "price": r.get("price"), "1D": r.get("1D"), "1Y": r.get("1Y"), "mine": s in mine, "m": mv,
                    "grades": {f: (facs.get(f) or {}).get("grade") for f in gr.FACTOR_ORDER + ["composite"]},
                    "scores": {f: (facs.get(f) or {}).get("score") for f in gr.FACTOR_ORDER + ["composite"]}})
    return as_of, out


def screener(conn: sqlite3.Connection, cfg: Config) -> tuple[str, str, Charts]:
    as_of, rows = screener_rows(conn)
    sectors = sorted({r["sector"] for r in rows if r["sector"]})
    trs = []
    for r in rows:
        attrs = (f'data-q="{esc((r["symbol"] + " " + (r["name"] or "")).lower())}" data-sector="{esc(r["sector"] or "")}" '
                 f'data-mine="{1 if r["mine"] else 0}" ' +
                 " ".join(f'data-g-{f}="{esc(g or "")}"' for f, g in r["grades"].items()) + " " +
                 " ".join(f'data-n-{k}="{dv(r["m"].get(k))}"' for k, _, _ in SCREEN_COLS))
        cells = []
        for k, _, kind in SCREEN_COLS:
            v = r["m"].get(k)
            txt = (cr(v) if kind == "cr" else num(v, 1) if kind == "x" else chg(v, 1) if kind == "spct" else
                   (f"{v:.1f}%" if v is not None else "n/a"))
            cells.append(f'<td class="r" data-v="{dv(v)}">{txt}</td>')
        trs.append(f'<tr {attrs}><td class="sym"><a href="/stocks/{esc(r["symbol"])}">{esc(r["symbol"])}</a>'
                   f'<small>{esc(r["name"] or "")}{" · " + esc(r["sector"]) if r["sector"] else ""}</small></td>'
                   f'<td class="r" data-v="{dv(r["price"])}">{inr(r["price"], 2) if r["price"] else "n/a"}</td>'
                   f'<td class="r" data-v="{dv(r["1Y"])}">{chg(r["1Y"], 1)}</td>'
                   + "".join(cells) + "".join(
                       f'<td class="r" data-v="{dv(r["scores"][f])}">{grade_chip(r["grades"][f], True)}</td>'
                       for f in gr.FACTOR_ORDER + ["composite"]) + "</tr>")
    grade_opts = '<option value="">any</option>' + "".join(f'<option>{g}</option>' for _, g in gr.GRADE_SCALE[:-1])
    filt = (f'<form class="screener filters" data-table="scr">'
            f'<input name="q" placeholder="Filter by name or symbol" style="width:220px">'
            f'<select name="sector"><option value="">All sectors</option>{"".join(f"<option>{esc(s)}</option>" for s in sectors)}</select>'
            + "".join(f'<label>{FACTOR_LABELS[f]} ≥ <select name="min_{f}" data-min="{f}">{grade_opts}</select></label>'
                      for f in ["composite", "valuation", "growth", "profitability", "momentum"]) +
            '<label>P/E ≤ <input name="max_pe" data-num="pe" data-op="max" type="number" step="any" style="width:70px"></label>'
            '<label>Mkt cap ≥ ₹cr <input name="min_mcap" data-num="mcap_cr" data-op="min" type="number" step="any" style="width:90px"></label>'
            '<label><input type="checkbox" name="mine"> mine only</label></form>')
    presets = [("Quality growth", {"min_growth": "B+", "min_profitability": "B+"}, "composite"),
               ("Value", {"min_valuation": "A-", "min_profitability": "B-"}, "valuation"),
               ("Momentum leaders", {"min_momentum": "A"}, "momentum"),
               ("Top overall", {"min_composite": "A-"}, "composite"),
               ("Cheap and improving", {"min_valuation": "B+", "min_earnings": "B+"}, "earnings")]
    pre = "".join(f'<button type="button" class="alt" data-preset="{esc(json.dumps(p))}" data-sortby="{s}">{esc(n)}</button> '
                  for n, p, s in presets)
    heads = ([("Stock", "text", "symbol"), ("Price", "num"), ("1Y", "num")] +
             [(lab, "num", k) for k, lab, _ in SCREEN_COLS] + GRADE_HEADS)
    body = (f'<div class="head mb"><div><h1>Screener</h1><div class="muted"><span id="scr-count">{len(rows)}</span> of '
            f'{len(rows)} stocks · grades as of {esc(as_of or "never")} · <a href="/screener.csv">CSV</a></div></div></div>'
            f'<div class="mb">{pre}</div>' +
            (note("Grades rank stocks within their sector. With only a few stocks in the store they're relative to those few: "
                  "run <code>eqdesk backfill</code> once for the whole market.") + '<div class="mb"></div>' if len(rows) < 50 else "") +
            card(filt + table(heads, trs, sortable=True, tid="scr"), cls_="flush"))
    return "Screener", body, Charts()


def screener_csv(conn: sqlite3.Connection) -> str:
    import csv
    import io

    _, rows = screener_rows(conn)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["symbol", "name", "sector", "price", "ret_1d", "ret_1y"] + [k for k, _, _ in SCREEN_COLS] + CSV_EXTRA
               + [f"grade_{f}" for f in gr.FACTOR_ORDER + ["composite"]] + [f"score_{f}" for f in gr.FACTOR_ORDER + ["composite"]])
    for r in rows:
        w.writerow([r["symbol"], r["name"], r["sector"], r["price"], r["1D"], r["1Y"]] + [r["m"].get(k) for k, _, _ in SCREEN_COLS]
                   + [r["m"].get(k) for k in CSV_EXTRA]
                   + [r["grades"][f] for f in gr.FACTOR_ORDER + ["composite"]]
                   + [r["scores"][f] for f in gr.FACTOR_ORDER + ["composite"]])
    return buf.getvalue()


# ------------------------------------------------------------------ grades, events, stocks


def grades_page(conn: sqlite3.Connection, cfg: Config) -> tuple[str, str, Charts]:
    ch = Charts()
    as_of, gt = data.grade_rows(conn)
    parts = ['<div class="head mb"><div><h1>Grades</h1><div class="muted">How the factor grades work, how they are '
             'distributed today, and whether they have predicted anything.</div></div></div>']
    expl = ["<p>Each stock is ranked against its <b>peer group</b>: its BSE sector, or all banks together on bank measures. "
            "A measure's percentile is the share of peers it beats; a factor's score is the average percentile of its measures "
            "(at least half must be available); the letter follows the score. <b>Overall</b> is the average of the factor scores "
            "(at least three). Sectors with fewer than "
            f"{int(cfg.get('grades.min_peers', 8))} graded stocks are ranked against all non-bank stocks instead.</p>",
            '<div class="tw"><table class="t"><thead><tr><th>Factor</th><th>Measures (companies)</th><th>Measures (banks)</th></tr></thead><tbody>']
    for f in gr.FACTOR_ORDER:
        gen = ", ".join(MEASURE_LABELS.get(m, m) + ("" if hib else " (lower is better)") for m, hib in FACTORS[f]["general"])
        bank = ", ".join(MEASURE_LABELS.get(m, m) + ("" if hib else " (lower is better)") for m, hib in FACTORS[f]["bank"])
        expl.append(f"<tr><td><b>{FACTOR_LABELS[f]}</b></td><td style='white-space:normal'>{esc(gen)}</td>"
                    f"<td style='white-space:normal'>{esc(bank)}</td></tr>")
    expl.append("</tbody></table></div><p class='small muted'>Scale: " + " · ".join(
        f"{g} ≥ {c}" for c, g in gr.GRADE_SCALE) + ". Earnings trend stands in for analyst estimate revisions, which need a "
        "paid estimates source.</p>")
    parts.append(card("".join(expl), "Method"))
    if gt:
        dist = {f: {} for f in gr.FACTOR_ORDER + ["composite"]}
        groups = {}
        for s, facs in gt.items():
            for f, g in facs.items():
                if g["grade"]:
                    dist[f][g["grade"][0]] = dist[f].get(g["grade"][0], 0) + 1
            c = facs.get("composite")
            if c:
                groups[c["peer_group"]] = groups.get(c["peer_group"], 0) + 1
        rows = [f'<tr><td>{FACTOR_LABELS[f]}</td>' + "".join(f'<td class="r">{dist[f].get(L, 0)}</td>' for L in "ABCDF") + "</tr>"
                for f in gr.FACTOR_ORDER + ["composite"]]
        grows = [f'<tr><td>{esc(g)}</td><td class="r">{n}</td></tr>' for g, n in sorted(groups.items(), key=lambda kv: -kv[1])]
        parts.append(f'<div class="grid g2">{card(table([("Factor", "")] + [(L + "s", "r") for L in "ABCDF"], rows), f"Distribution as of {as_of}")}'
                     f'{card(table([("Peer group", ""), ("Stocks", "r")], grows), "Peer groups")}</div>')
    else:
        parts.append(note("No grades yet. Run <code>eqdesk grades</code> (or the daily sync) once prices and results are in."))
    bt = cfg.reports_dir / "grades_backtest.md"
    if bt.exists():
        from .server import render_md

        parts.append(card('<div class="md">' + render_md(bt.read_text(encoding="utf-8")) + "</div>", "Backtest",
                          f'<span class="tiny">{datetime.fromtimestamp(bt.stat().st_mtime).strftime("%d %b %Y")}</span>'))
    else:
        parts.append(note("No backtest yet. Run <code>eqdesk grades --backtest</code> after <code>eqdesk backfill</code>: "
                          "a grade earns trust only if its top quintile has beaten its bottom quintile out of sample.", info=True))
    return "Grades", '<div class="grid">' + "".join(parts) + "</div>", ch


def events_page(conn: sqlite3.Connection, cfg: Config) -> tuple[str, str, Charts]:
    today = now_ist().date()
    evs = cal.upcoming(conn, today - timedelta(days=1), today + timedelta(days=45), universe.members(conn))
    if not evs:
        return "Events", card('<p class="empty">No events stored. They come from BSE and the macro calendar on sync.</p>',
                              "Events"), Charts()
    by_day: dict[str, list] = {}
    for e in evs:
        by_day.setdefault(e["event_date"], []).append(e)
    blocks = []
    for d, es in by_day.items():
        items = "".join(f'<li><div class="when">{esc(e["event_time"] or "")}</div><div class="what">{_event_link(e)}'
                        f'<br><small>{esc(e["kind"].replace("_", " "))}{" · estimated" if e["estimated"] else ""}'
                        f'{" · " + esc(e["detail"]) if e["detail"] else ""}</small></div></li>' for e in es)
        dd = date.fromisoformat(d)
        blocks.append(card(f'<ul class="list">{items}</ul>', dd.strftime("%A %d %B") + (" · today" if dd == today else "")))
    return "Events", ('<div class="head mb"><div><h1>Events</h1><div class="muted">Results, ex-dates, expiries and macro '
                      'events for the next six weeks</div></div></div><div class="grid">' + "".join(blocks) + "</div>"), Charts()


def stocks_index(conn: sqlite3.Connection, cfg: Config) -> tuple[str, str, Charts]:
    syms = universe.members(conn)
    _, gt = data.grade_rows(conn)
    rets = data.bulk_returns(conn, syms)
    rows = []
    for s in syms:
        r = rets.get(s, {})
        rows.append(f'<tr><td><a class="sym" href="/stocks/{esc(s)}">{esc(s)}</a></td><td class="small">'
                    f'{esc(", ".join(universe.lists_for(conn, s)))}</td><td class="r" data-v="{dv(r.get("price"))}">'
                    f'{inr(r.get("price"), 2) if r else "n/a"}</td><td class="r" data-v="{dv(r.get("1D"))}">{chg(r.get("1D"))}</td>'
                    f'<td class="r" data-v="{dv(r.get("1Y"))}">{chg(r.get("1Y"), 1)}</td>{_grade_cells(gt.get(s))}</tr>')
    n_all = conn.execute("SELECT COUNT(DISTINCT symbol) FROM prices_daily").fetchone()[0]
    return "Stocks", (f'<div class="head mb"><div><h1>Stocks</h1><div class="muted">Your watchlist and holdings. '
                      f'Prices are stored for {n_all} symbols: search any of them at the top, or use the '
                      f'<a href="/screener">screener</a>.</div></div></div>' +
                      card(table([("Stock", "text"), ("Lists", "text"), ("Price", "num"), ("1D", "num"), ("1Y", "num")]
                                 + GRADE_HEADS, rows, sortable=True), cls_="flush")), Charts()


# ------------------------------------------------------------------ portfolio


def portfolio(conn: sqlite3.Connection, cfg: Config) -> tuple[str, str, Charts]:
    from ..pages import portfolio as pf
    from .server import render_md

    ch = Charts()
    g = pf.gather(conn, cfg)
    md, charts = pf.build(conn, cfg)
    if not g["holdings"]:
        return "Portfolio", '<h1>Portfolio</h1>' + card('<div class="md">' + render_md(md, charts) + "</div>"), ch
    pnl = g["value"] - g["cost"]
    tiles = [kpi("Value", inr(g["value"]), f'{len(g["holdings"])} holdings · {esc(g["snap_date"])}'),
             kpi("Today", f'<span class="{cls(g["day_change"])}">{"+" if g["day_change"] > 0 else ""}{inr(g["day_change"])}</span>',
                 pct(g["day_change"] / (g["value"] - g["day_change"]) * 100 if g["value"] - g["day_change"] else None, 2)),
             kpi("Unrealised", f'<span class="{cls(pnl)}">{"+" if pnl > 0 else ""}{inr(pnl)}</span>',
                 pct(pnl / g["cost"] * 100 if g["cost"] else None)),
             kpi("XIRR", pct(g.get("xirr") * 100 if g.get("xirr") is not None else None, 1) if g.get("coverage") else "n/a",
                 "from the tradebook" if g.get("coverage") else "import your Console tradebook")]
    daily = g["daily"]
    chart = ""
    if len(daily) >= 2:
        chart = card(ch.line([{"name": "Market value", "color": S1, "points": [[r["date"], round(r["market_value"], 0)] for r in daily]},
                              {"name": "Invested", "color": S2, "points": [[r["date"], round(r["invested"], 0)] for r in daily]}],
                             fmt="inr", height=260), "Value and invested amount")
    _, gt = data.grade_rows(conn)
    rows = []
    for h in g["holdings"]:
        rows.append(f'<tr><td><a class="sym" href="/stocks/{esc(h["symbol"])}">{esc(h["symbol"])}</a></td>'
                    f'<td class="r" data-v="{h["qty"]}">{h["qty"]:g}</td><td class="r" data-v="{dv(h["avg"])}">{inr(h["avg"], 2)}</td>'
                    f'<td class="r" data-v="{dv(h["price"])}">{inr(h["price"], 2)}</td><td class="r" data-v="{dv(h["day_pct"])}">{chg(h["day_pct"])}</td>'
                    f'<td class="r" data-v="{dv(h["value"])}">{inr(h["value"])}</td><td class="r" data-v="{dv(h["pnl"])}">'
                    f'<span class="{cls(h["pnl"])}">{inr(h["pnl"])}</span></td><td class="r" data-v="{dv(h["pnl_pct"])}">{chg(h["pnl_pct"], 1)}</td>'
                    f'<td class="r" data-v="{dv(h["weight"])}">{h["weight"] * 100:.1f}%</td>{_grade_cells(gt.get(h["symbol"]))}</tr>')
    hold = card(table([("Stock", "text"), ("Qty", "num"), ("Avg", "num"), ("Price", "num"), ("Day", "num"), ("Value", "num"),
                       ("P&L", "num"), ("P&L %", "num"), ("Weight", "num")] + GRADE_HEADS, rows, sortable=True), "Holdings",
                cls_="flush")
    sectors = ""
    if g.get("exposure"):
        sec = g["exposure"]["sectors"]
        sectors = card(ch.bars([s for s, _ in sec], [round(w * 100, 1) for _, w in sec], "Weight", fmt="pctabs", height=220),
                       "Weight by sector")
    # weighted grade profile
    prof = []
    for f in gr.FACTOR_ORDER + ["composite"]:
        tot = sum(h["weight"] for h in g["holdings"] if (gt.get(h["symbol"], {}).get(f) or {}).get("score") is not None)
        if tot:
            sc = sum(h["weight"] * gt[h["symbol"]][f]["score"] for h in g["holdings"]
                     if (gt.get(h["symbol"], {}).get(f) or {}).get("score") is not None) / tot
            prof.append(f'<div class="gcard"><div class="lab">{FACTOR_LABELS[f]}</div><div class="row">'
                        f'{grade_chip(gr.letter(sc))}<span class="pct">{sc:.0f}</span></div></div>')
    gprof = card(f'<div class="grades" style="margin-top:0">{"".join(prof)}</div><div class="tiny" style="margin-top:8px">'
                 'Value-weighted average of your holdings\' factor scores.</div>', "Portfolio grade profile") if prof else ""
    rest = card('<div class="md">' + render_md(md, charts) + "</div>", "Details: risk, events, tax lots")
    body = (f'<div class="head mb"><h1>Portfolio</h1></div><div class="grid g4 mb">{"".join(tiles)}</div>'
            f'<div class="grid">{gprof}<div class="grid g32">{chart or card("<p class=empty>History builds one point per sync.</p>", "Value")}'
            f'{sectors}</div>{hold}{rest}</div>')
    return "Portfolio", body, ch
