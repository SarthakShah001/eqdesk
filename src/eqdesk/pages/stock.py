"""Stage 3: one markdown page per stock, in reports/stocks/SYMBOL.md (+ SYMBOL.svg).

Built entirely from the local store: prices, fundamentals, corporate actions,
events, implied moves, outcomes and filings. No outside content.
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

from .. import metrics
from ..config import Config, now_ist
from ..datalayer import fundamentals as fund
from ..datalayer import outcomes
from ..desk import calendar as cal
from ..desk import filings as fil
from ..desk import implied_move as im
from ..universe import lists_for
from .chart import price_chart

NIFTY = "NIFTY 50"


def _pct(v: float | None, signed: bool = True) -> str:
    if v is None:
        return "n/a"
    return f"{v:+.1f}%" if signed else f"{v:.1f}%"


def _num(v: float | None, dp: int = 2) -> str:
    if v is None:
        return "n/a"
    return f"{v:,.{dp}f}"


def _md(s) -> str:
    return str(s or "").replace("|", "\\|").replace("\n", " ").strip()


def _quarter_label(pe: str) -> str:
    d = date.fromisoformat(pe)
    return d.strftime("%b %y")


def _results_table(conn: sqlite3.Connection, symbol: str, period_type: str, n: int) -> list[str]:
    cols = [("revenue", "Revenue (₹ cr)", 0), ("net_profit", "Net profit (₹ cr)", 0), ("eps", "EPS (₹)", 2),
            ("opm_pct", "OPM %", 1), ("npm_pct", "NPM %", 1)]
    data = {m: {r["period_end"]: r for r in fund.latest(conn, symbol, m, period_type, limit=n + 4)} for m, _, _ in cols}
    periods = sorted({p for d in data.values() for p in d}, reverse=True)[:n]
    if not periods:
        return []
    lines = ["| Period | " + " | ".join(h for _, h, _ in cols) + " | Profit YoY |", "|---" * (len(cols) + 2) + "|"]
    for p in periods:
        cells = []
        for m, _, dp in cols:
            r = data[m].get(p)
            cells.append(_num(r["value"], dp) if r and r["value"] is not None else "n/a")
        yoy = "n/a"
        prev = (date.fromisoformat(p).replace(year=date.fromisoformat(p).year - 1)).isoformat()
        cur, old = data["net_profit"].get(p), data["net_profit"].get(prev)
        if cur and old and cur["value"] is not None and old["value"] and old["value"] > 0:
            yoy = _pct((cur["value"] / old["value"] - 1) * 100)
        label = _quarter_label(p) if period_type == "Q" else f"FY{p[2:4]}"
        lines.append(f"| {label} | " + " | ".join(cells) + f" | {yoy} |")
    srcs = sorted({r["source"] for d in data.values() for r in d.values()})
    lines.append("")
    lines.append(f"_Source: {', '.join(srcs)}. Standalone or consolidated basis is not stated by the BSE snapshot._"
                 if srcs == ["bse_snapshot"] else f"_Sources: {', '.join(srcs)}._")
    return lines


def build(conn: sqlite3.Connection, cfg: Config, symbol: str, today: date | None = None) -> tuple[str, str]:
    """Returns (markdown, svg). svg is '' when there are too few prices to chart."""
    today = today or now_ist().date()
    sec = conn.execute("SELECT * FROM securities WHERE symbol=?", (symbol,)).fetchone()
    name = (sec["name"] if sec and sec["name"] else symbol)
    lines = [f"# {name} ({symbol})", ""]
    facts = [f"NSE: {symbol}"]
    if sec and sec["bse_code"]:
        facts.append(f"BSE: {sec['bse_code']}")
    if sec and sec["sector"]:
        facts.append(f"Sector: {sec['sector']}")
    lists = lists_for(conn, symbol)
    if lists:
        facts.append("In: " + ", ".join(lists))
    lines += [" · ".join(facts), "",
              f"_Personal research page generated {now_ist().strftime('%d %b %Y %H:%M')} IST from exchange filings "
              "and market data. Not advice._", ""]

    # ---------------- price
    series = metrics.adjusted(conn, symbol, today - timedelta(days=365 * 3 + 30))
    full = metrics.adjusted(conn, symbol)
    svg = ""
    if len(series) >= 2:
        ma = [p for p in metrics.moving_average(full, 200) if p[0] >= series[0][0]]
        svg = price_chart(series, ma or None, f"{symbol}: last 3 years")
        lines += [f"![{symbol} price chart]({symbol}.svg)", ""]
        last_d, last_c = full[-1]
        rng = metrics.range_52w(full)
        lines += [f"**Last close** ₹{_num(last_c)} on {date.fromisoformat(last_d).strftime('%d %b %Y')}"
                  + (f" · 52-week range ₹{_num(rng['low'])} to ₹{_num(rng['high'])} ({_pct(rng['from_high_pct'])} from high)"
                     if rng else ""), ""]
        r_stock = metrics.returns(full)
        r_idx = metrics.returns(metrics.adjusted(conn, NIFTY))
        heads = list(metrics.PERIODS)
        lines += ["| Return | " + " | ".join(heads) + " |", "|---" * (len(heads) + 1) + "|",
                  f"| {symbol} | " + " | ".join(_pct(r_stock[h]) for h in heads) + " |",
                  f"| Nifty 50 | " + " | ".join(_pct(r_idx[h]) for h in heads) + " |",
                  "", "_Price returns, split- and bonus-adjusted; 3Y and 5Y annualised; dividends excluded._", ""]
        stale = (today - date.fromisoformat(last_d)).days
        if stale > 5:
            lines += [f"> Prices are {stale} days old: run `eqdesk sync prices`.", ""]
    else:
        lines += ["No stored prices yet: run `eqdesk sync prices` (needs a Kite login).", ""]

    lines += _position(conn, cfg, symbol, today)

    # ---------------- valuation
    lines += ["## Valuation", ""]
    pe = metrics.pe_now(conn, symbol, today)
    if pe and pe.get("pe"):
        hist = [v for _, v in metrics.pe_history(conn, symbol, 60, today)]
        pr = metrics.percentile_rank(hist, pe["pe"]) if len(hist) >= 12 else None
        sp = metrics.sector_pe(conn, symbol, today)
        basis = "trailing four quarters" if pe["basis"] == "ttm" else f"last full year ({pe['basis'][3:]})"
        lines.append(f"- **P/E {pe['pe']:.1f}** on EPS ₹{_num(pe['eps'])} ({basis}).")
        if pr is not None:
            lines.append(f"- Higher than {pr:.0f}% of its own month-end P/Es over the last {len(hist)} months "
                         f"(range {min(hist):.1f} to {max(hist):.1f}).")
        else:
            lines.append(f"- Own P/E history: {len(hist)} month-ends so far; a percentile needs 12. It builds as results accumulate.")
        if sp and sp.get("median"):
            lines.append(f"- Sector median P/E {sp['median']:.1f} across {sp['n']} other {sp['sector']} stocks in the store.")
        elif sp:
            lines.append(f"- Sector comparison needs at least 3 {sp['sector']} peers with a P/E; have {sp['n']}.")
    elif pe and pe.get("eps") is not None and pe["eps"] <= 0:
        lines.append(f"- P/E not meaningful: trailing EPS is ₹{_num(pe['eps'])}.")
    else:
        lines.append("- No EPS in the store yet: run `eqdesk sync fundamentals`.")
    recent_split = conn.execute(
        "SELECT ex_date, purpose FROM corporate_actions WHERE symbol=? AND kind IN ('split','bonus') AND ex_date > ?",
        (symbol, (today - timedelta(days=400)).isoformat())).fetchone()
    if recent_split:
        lines.append(f"- Caution: {recent_split['purpose']} (ex-date {recent_split['ex_date']}). Reported EPS before it may be "
                     "on the old share count, which distorts the P/E until four post-split quarters are in.")
    dy = metrics.dividend_yield(conn, symbol, today)
    if dy:
        lines.append(f"- Dividend yield {dy['yield_pct']:.2f}% (₹{_num(dy['dps_12m'])} per share over 12 months, "
                     f"{dy['count']} payment{'s' if dy['count'] != 1 else ''}).")
    lines.append("- P/B and EV/EBITDA need balance-sheet data, which the current free source doesn't carry.")
    lines.append("")

    # ---------------- results
    q = _results_table(conn, symbol, "Q", 8)
    fy = _results_table(conn, symbol, "FY", 5)
    lines += ["## Results", ""]
    if q:
        lines += ["### Quarterly", "", *q, ""]
    if fy:
        lines += ["### Annual", "", *fy, ""]
    if not q and not fy:
        lines += ["No results in the store yet.", ""]

    # ---------------- dividends and actions
    divs = metrics.dividends_by_fy(conn, symbol)
    acts = conn.execute("SELECT * FROM corporate_actions WHERE symbol=? AND kind!='dividend' ORDER BY ex_date DESC LIMIT 10",
                        (symbol,)).fetchall()
    if divs or acts:
        lines += ["## Dividends and corporate actions", ""]
        if divs:
            lines += ["| Financial year | " + " | ".join(k for k, _ in divs) + " |", "|---" * (len(divs) + 1) + "|",
                      "| Dividend per share (₹) | " + " | ".join(_num(v) for _, v in divs) + " |", "",
                      "_By ex-date; per share as declared, not adjusted for later splits or bonuses._", ""]
        for a in acts:
            lines.append(f"- {a['ex_date']}: {_md(a['purpose'])}")
        if acts:
            lines.append("")

    # ---------------- events and options
    evs = [e for e in cal.upcoming(conn, today, today + timedelta(days=60)) if e["symbol"] == symbol]
    lines += ["## Upcoming events", ""]
    if evs:
        for e in evs:
            snaps = im.latest_for_event(conn, e["id"])
            imp = "; ".join(f"implied ±{s['move_pct']:.2f}% to {s['expiry']}" for s in snaps)
            lines.append(f"- {date.fromisoformat(e['event_date']).strftime('%a %d %b')}: {_md(e['title'])}" + (f" ({imp})" if imp else ""))
    else:
        lines.append("None in the next 60 days.")
    lines.append("")
    past = outcomes.recent(conn, symbol, "results", limit=8)
    if past:
        lines += ["### How past results moved the stock", "",
                  "| Results | Implied (to expiry) | Next close | To expiry |", "|---|---|---|---|"]
        for o in past:
            lines.append(f"| {o['event_date']} | {_pct(o['implied_pct'], signed=False).replace('%', '%') if o['implied_pct'] is not None else 'n/a'} | "
                         f"{_pct(o['move_1d_pct'])} | {_pct(o['move_to_expiry_pct'])} |")
        lines.append("")

    # ---------------- filings
    rows = fil.digest(conn, now_ist() - timedelta(days=30), [symbol], 3)["shown"]
    lines += ["## Filings, last 30 days (importance 3 and up)", ""]
    if rows:
        for r in rows[:20]:
            link = r["attachment_url"] or r["url"]
            line = f"- {r['published_at'][:10]} · {fil.TAG_LABEL.get(r['tag'], r['tag'])}: {_md(r['headline'] or r['subject'])}"
            if r["summary"]:
                line += f". {_md(r['summary'])}"
            if link:
                line += f" [filing]({link})"
            lines.append(line)
    else:
        lines.append("None above the noise threshold.")
    lines.append("")
    return "\n".join(lines).rstrip() + "\n", svg


def _position(conn: sqlite3.Connection, cfg: Config, symbol: str, today: date) -> list[str]:
    """Your holding, from the latest Kite snapshot and (if imported) the tradebook lots."""
    from ..portfolio import lots as lots_mod
    from ..portfolio import snapshot
    from .portfolio import inr

    d = snapshot.latest_date(conn)
    h = conn.execute("SELECT * FROM holdings_snapshots WHERE date=? AND symbol=?", (d, symbol)).fetchone() if d else None
    if not h:
        return []
    px = h["last_price"] or h["close_price"] or h["average_price"]
    cost = (h["average_price"] or 0) * h["quantity"]
    value = px * h["quantity"]
    L = ["## Your position", "",
         f"{h['quantity']:g} shares at an average {inr(h['average_price'], 2)}: worth {inr(value)}, "
         f"{inr(value - cost)} ({_pct((value / cost - 1) * 100 if cost else None)}) unrealised, as of the "
         f"{date.fromisoformat(d).strftime('%d %b')} session.", ""]
    if conn.execute("SELECT 1 FROM trades WHERE symbol=? LIMIT 1", (symbol,)).fetchone():
        book = lots_mod.replay(conn, cfg, today)
        open_lots = book.lots.get(symbol, [])
        if open_lots:
            L += ["| Bought | Shares | Cost | Gain now | Long-term |", "|---|---:|---:|---:|---|"]
            for l in open_lots:
                lt = lots_mod.is_long_term(l.acquired, today)
                when = "yes" if lt else f"from {lots_mod.long_term_from(l.acquired).strftime('%d %b %Y')}"
                L.append(f"| {l.acquired}{' (bonus)' if l.origin == 'bonus' else ''} | {l.quantity:g} | "
                         f"{inr(l.cost, 2)} | {inr((px - l.cost) * l.quantity)} | {when} |")
            L.append("")
        if abs(book.held(symbol) - h["quantity"]) > 1e-6:
            L += [f"_The tradebook accounts for {book.held(symbol):g} of these shares; see the portfolio page._", ""]
    return L


def write(cfg: Config, symbol: str, md: str, svg: str) -> Path:
    out = cfg.reports_dir / "stocks"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{symbol}.md").write_text(md, encoding="utf-8")
    if svg:
        (out / f"{symbol}.svg").write_text(svg, encoding="utf-8")
    return out / f"{symbol}.md"


def write_index(cfg: Config, conn: sqlite3.Connection, symbols: list[str]) -> Path:
    out = cfg.reports_dir / "stocks"
    out.mkdir(parents=True, exist_ok=True)
    path = out / "README.md"
    path.write_text(index_md(conn, symbols), encoding="utf-8")
    return path


def index_md(conn: sqlite3.Connection, symbols: list[str]) -> str:
    lines = ["# Stock pages", "", "| Stock | Lists | Last close | 1Y | P/E |", "|---|---|---|---|---|"]
    for s in symbols:
        full = metrics.adjusted(conn, s)
        r = metrics.returns(full) if full else {"1Y": None}
        pe = metrics.pe_now(conn, s)
        lines.append(f"| [{s}]({s}.md) | {', '.join(lists_for(conn, s))} | {_num(full[-1][1]) if full else 'n/a'} | "
                     f"{_pct(r['1Y'])} | {_num(pe['pe'], 1) if pe and pe.get('pe') else 'n/a'} |")
    return "\n".join(lines) + "\n"
