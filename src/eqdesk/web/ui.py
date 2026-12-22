"""HTML building blocks for the local app. Every outside string goes through esc()."""

from __future__ import annotations

import html
import json
from datetime import date

S1, S2 = "#257de0", "#f47230"

ICONS = {
    "dash": '<path d="M3 13h8V3H3zm10 8h8V11h-8zM3 21h8v-6H3zm10-18v6h8V3z" fill="currentColor"/>',
    "brief": '<path d="M5 3h14v18H5zM8 7h8M8 11h8M8 15h5" fill="none" stroke="currentColor" stroke-width="2"/>',
    "port": '<path d="M3 7h18v13H3zM8 7V4h8v3" fill="none" stroke="currentColor" stroke-width="2"/>',
    "screen": '<path d="M3 5h18M6 12h12M10 19h4" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
    "grades": '<path d="M4 20V10M10 20V4M16 20v-7M22 20H2" fill="none" stroke="currentColor" stroke-width="2"/>',
    "events": '<path d="M4 5h16v16H4zM4 10h16M9 3v4M15 3v4" fill="none" stroke="currentColor" stroke-width="2"/>',
    "list": '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/>',
    "status": '<path d="M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zm0 5v5l3 2" fill="none" stroke="currentColor" stroke-width="2"/>',
    "search": '<circle cx="11" cy="11" r="7" fill="none" stroke="currentColor" stroke-width="2"/><path d="M20 20l-4-4" stroke="currentColor" stroke-width="2"/>',
}

NAV = [("Dashboard", "/", "dash"), ("Outlook", "/outlook", "brief"), ("Portfolio", "/portfolio", "port"), ("Screener", "/screener", "screen"),
       ("Grades", "/grades", "grades"), ("Events", "/events", "events"), ("Stocks", "/stocks", "list"),
       ("Research", "/research", "grades"), ("Brief", "/brief", "brief"), ("Status", "/status", "status")]


def esc(s) -> str:
    return html.escape("" if s is None else str(s), quote=True)


def icon(name: str) -> str:
    return f'<svg viewBox="0 0 24 24" aria-hidden="true">{ICONS[name]}</svg>'


# ------------------------------------------------------------------ numbers


def group_in(n: float, dp: int = 0) -> str:
    """Indian digit grouping: 12,34,567.89"""
    neg = n < 0
    s = f"{abs(n):.{dp}f}"
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    return ("-" if neg else "") + whole + ("." + frac if frac else "")


def inr(v, dp: int | None = None) -> str:
    if v is None:
        return "n/a"
    if dp is None:
        dp = 0 if abs(v) >= 1000 else 2
    return ("-" if v < 0 else "") + "₹" + group_in(abs(v), dp)


def cr(v) -> str:
    """Rupees crore, e.g. ₹4,75,056 cr; lakh crore above 1 lakh crore."""
    if v is None:
        return "n/a"
    sign = "-" if v < 0 else ""
    if abs(v) >= 100000:
        return f"{sign}₹{abs(v) / 100000:.2f} L cr"
    return sign + "₹" + group_in(abs(v), 0 if abs(v) >= 100 else 1) + " cr"


def num(v, dp: int = 1) -> str:
    return "n/a" if v is None else group_in(v, dp)


def pct(v, dp: int = 1, signed: bool = True) -> str:
    if v is None:
        return "n/a"
    return f"{v:+.{dp}f}%" if signed else f"{v:.{dp}f}%"


def cls(v) -> str:
    if v is None:
        return "flat"
    return "up" if v > 0 else "down" if v < 0 else "flat"


def chg(v, dp: int = 2) -> str:
    """Signed percent with colour class; the sign carries the meaning, colour repeats it."""
    return f'<span class="{cls(v)}">{pct(v, dp)}</span>'


def dv(v) -> str:
    """data-v attribute value for sorting."""
    return "" if v is None else f"{v:.6g}"


# ------------------------------------------------------------------ grades


def grade_chip(g: str | None, small: bool = False) -> str:
    if not g:
        return f'<span class="g na{" sm" if small else ""}" title="Not enough data">–</span>'
    return f'<span class="g {g[0]}{" sm" if small else ""}">{esc(g)}</span>'


# ------------------------------------------------------------------ charts


class Charts:
    """Collects chart specs for a page; each becomes a JSON block the page script reads."""

    def __init__(self):
        self.specs: dict[str, dict] = {}

    def line(self, series: list[dict], fmt: str = "inr", ranges: list[str] | None = None, default: str = "1Y",
             compare_label: str | None = None, height: int = 280, title: str = "", zero: bool = False,
             legend: bool | None = None) -> str:
        cid = f"c{len(self.specs)}"
        self.specs[cid] = {"type": "line", "series": series, "fmt": fmt, "range": default, "ranges": bool(ranges),
                           "height": height, "title": title, "zero": zero}
        ctl = ""
        if ranges:
            ctl += '<div class="seg ctl-ranges">' + "".join(
                f'<button type="button" data-r="{r}" class="{"on" if r == default else ""}">{r}</button>' for r in ranges) + "</div>"
        lg = ""
        if legend or (legend is None and len(series) > 1):
            lg = '<div class="legend">' + "".join(
                f'<span><i style="background:{s["color"]}"></i>{esc(s["name"])}</span>' for s in series) + "</div>"
        if compare_label:
            lg = (f'<label class="small muted"><input type="checkbox" class="ctl-compare"> {esc(compare_label)}</label>' + lg)
        head = f'<div class="ctl">{ctl}{lg}</div>' if (ctl or lg) else ""
        return f'<div data-chart="{cid}">{head}<div class="chart"></div></div>'

    def bars(self, labels: list[str], values: list[float | None], name: str, fmt: str = "cr", signed: bool = False,
             height: int = 200, title: str = "", tip_labels: list[str] | None = None, extra: list[str] | None = None,
             color: str = S1) -> str:
        cid = f"c{len(self.specs)}"
        self.specs[cid] = {"type": "bar", "labels": labels, "values": values, "name": name, "fmt": fmt,
                           "signed": signed, "height": height, "title": title, "tipLabels": tip_labels,
                           "extra": extra, "color": color}
        return f'<div data-chart="{cid}"><div class="chart"></div></div>'

    def blocks(self) -> str:
        out = []
        for cid, spec in self.specs.items():
            data = json.dumps(spec, separators=(",", ":"), default=str).replace("</", "<\\/")
            out.append(f'<script type="application/json" id="{cid}">{data}</script>')
        return "".join(out)


def spark(values: list[float]) -> str:
    vals = [round(v, 2) for v in values if v is not None][-120:]
    return f'<svg class="spark" data-v="{esc(json.dumps(vals))}" aria-hidden="true"></svg>' if len(vals) > 1 else ""


# ------------------------------------------------------------------ pieces


def card(body: str, title: str | None = None, right: str = "", cls_: str = "") -> str:
    head = f'<div class="head"><h2>{esc(title)}</h2><div>{right}</div></div>' if title else ""
    return f'<section class="card {cls_}">{head}{body}</section>'


def table(headers: list[tuple[str, str]], rows: list[str], sortable: bool = False, tid: str = "") -> str:
    """headers: (label, kind) where kind is '', 'r' (right/number), 'text' or 'num' for sortable columns."""
    ths = []
    for h in headers:
        label, kind = h[0], h[1]
        key = h[2] if len(h) > 2 else ""
        attrs = ""
        if sortable and kind in ("num", "text", "r"):
            attrs += f' data-sort="{"text" if kind == "text" else "num"}"'
        if key:
            attrs += f' data-key="{esc(key)}"'
        c = ' class="r"' if kind in ("r", "num") else ""
        ths.append(f"<th{c}{attrs}>{label}</th>")
    idattr = f' id="{tid}"' if tid else ""
    return (f'<div class="tw"><table class="t{" sortable" if sortable else ""}"{idattr}><thead><tr>{"".join(ths)}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def stat(label: str, value: str, sub: str = "") -> str:
    return f'<div><dt>{esc(label)}</dt><dd>{value}</dd>{f"<div class=tiny>{sub}</div>" if sub else ""}</div>'


def kpi(label: str, value: str, sub: str = "", sparkline: str = "") -> str:
    return (f'<section class="card kpi"><div class="lab">{esc(label)}</div><div class="val">{value}</div>'
            f'<div class="sub">{sub}</div>{sparkline}</section>')


def date_badge(d: str) -> str:
    x = date.fromisoformat(d)
    return f'<div class="date-badge"><b>{x.day}</b><span>{x.strftime("%b")}</span></div>'


def note(text: str, info: bool = False) -> str:
    return f'<div class="note{" info" if info else ""}">{text}</div>'


def layout(title: str, body: str, active: str = "", ticker: str = "", refresh: int | None = None,
           charts: Charts | None = None) -> str:
    nav = "".join(f'<a href="{u}" class="{"on" if active == k else ""}">{icon(i)}{k}</a>' for k, u, i in NAV)
    meta = f'<meta http-equiv="refresh" content="{refresh}">' if refresh else ""
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">' + meta +
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{esc(title)} · eqdesk</title>"
        '<link rel="stylesheet" href="/static/app.css"><script src="/static/app.js" defer></script></head><body>'
        '<div class="app"><aside class="side"><div class="brand"><span class="dot"></span>eqdesk</div>'
        f'<nav>{nav}</nav><div class="foot">Personal research desk for Indian markets. Your own data and grades; '
        'not advice.</div></aside>'
        '<div class="main"><header class="top"><div class="search">' + icon("search") +
        '<input placeholder="Search stocks  ( / )" aria-label="Search stocks" autocomplete="off"><div class="dd"></div></div>'
        f'<div class="ticker">{ticker}</div></header>'
        f'<main class="content">{body}</main></div></div>{charts.blocks() if charts else ""}</body></html>'
    )
