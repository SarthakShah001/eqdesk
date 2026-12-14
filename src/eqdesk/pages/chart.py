"""A static SVG price chart: adjusted close and its 200-day average, one y-axis.

Static image, so no hover layer; both series carry a legend with text
labels so identity never rests on colour alone (orange is below 3:1 on white).
Colours are the dataviz reference palette's first two categorical slots.
"""

from __future__ import annotations

import math
from datetime import date
from xml.sax.saxutils import escape

SURFACE = "#ffffff"
TEXT = "#191919"
TEXT_2 = "#666666"
GRID = "#e6e6e6"
SERIES = ["#257de0", "#f47230"]


def _nice_ticks(lo: float, hi: float, n: int = 5) -> list[float]:
    import math

    span = hi - lo or abs(hi) or 1
    raw = span / n
    mag = 10 ** math.floor(math.log10(raw))
    step = next(s * mag for s in (1, 2, 2.5, 5, 10) if s * mag >= raw)
    start = math.floor(lo / step) * step
    ticks, t = [], start
    while t <= hi + step * 0.5:
        if t >= lo - step * 0.01:
            ticks.append(round(t, 10))
        t += step
    return ticks


def _fmt(v: float) -> str:
    return f"{v:,.0f}" if abs(v) >= 100 else f"{v:,.2f}"


def lakhs(v: float) -> str:
    """Rupee axis labels the Indian way: 10.5 L, 1.2 Cr."""
    if abs(v) >= 1e7:
        return f"₹{v / 1e7:.2f} Cr"
    if abs(v) >= 1e5:
        return f"₹{v / 1e5:.1f} L"
    return f"₹{v:,.0f}"


def price_chart(series: list[tuple[str, float]], overlay: list[tuple[str, float]] | None,
                title: str, width: int = 760, height: int = 300,
                labels: tuple[str, str] = ("Close (split-adjusted)", "200-day average"), fmt=None) -> str:
    fmt = fmt or _fmt
    if len(series) < 2:
        return ""
    ml, mr, mt, mb = 64, 16, 44, 32
    pw, ph = width - ml - mr, height - mt - mb
    d0, d1 = date.fromisoformat(series[0][0]), date.fromisoformat(series[-1][0])
    span_days = max((d1 - d0).days, 1)
    vals = [c for _, c in series] + [c for _, c in (overlay or [])]
    lo, hi = min(vals), max(vals)
    ticks = _nice_ticks(lo, hi)
    lo, hi = min(lo, ticks[0]), max(hi, ticks[-1])

    def x(d: str) -> float:
        return ml + (date.fromisoformat(d) - d0).days / span_days * pw

    def y(v: float) -> float:
        return mt + (1 - (v - lo) / (hi - lo or 1)) * ph

    def path(s):
        return "M" + " L".join(f"{x(d):.1f},{y(c):.1f}" for d, c in s)

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
           f'font-family="-apple-system, Segoe UI, Helvetica, Arial, sans-serif" role="img" aria-label="{escape(title)}">',
           f'<rect width="{width}" height="{height}" fill="{SURFACE}"/>',
           f'<text x="{ml}" y="18" font-size="13" font-weight="600" fill="{TEXT}">{escape(title)}</text>']
    # legend row
    lx = ml
    for i, lab in enumerate(labels[: 2 if overlay else 1]):
        out.append(f'<line x1="{lx}" y1="32" x2="{lx + 16}" y2="32" stroke="{SERIES[i]}" stroke-width="2" stroke-linecap="round"/>')
        out.append(f'<text x="{lx + 22}" y="36" font-size="11" fill="{TEXT_2}">{escape(lab)}</text>')
        lx += 30 + len(lab) * 6.2
    # grid + y labels
    for t in ticks:
        yy = y(t)
        out.append(f'<line x1="{ml}" y1="{yy:.1f}" x2="{ml + pw}" y2="{yy:.1f}" stroke="{GRID}" stroke-width="1"/>')
        out.append(f'<text x="{ml - 8}" y="{yy + 4:.1f}" font-size="11" fill="{TEXT_2}" text-anchor="end">{fmt(t)}</text>')
    # x labels: first, middle, last; day and month when the span is short
    xfmt = "%d %b" if span_days < 180 else "%b %Y"
    for d in (series[0][0], series[len(series) // 2][0], series[-1][0]):
        anchor = "start" if d == series[0][0] else "end" if d == series[-1][0] else "middle"
        out.append(f'<text x="{x(d):.1f}" y="{height - 10}" font-size="11" fill="{TEXT_2}" text-anchor="{anchor}">'
                   f'{date.fromisoformat(d).strftime(xfmt)}</text>')
    if overlay:
        out.append(f'<path d="{path(overlay)}" fill="none" stroke="{SERIES[1]}" stroke-width="2" stroke-linejoin="round"/>')
    out.append(f'<path d="{path(series)}" fill="none" stroke="{SERIES[0]}" stroke-width="2" stroke-linejoin="round"/>')
    # end marker and last value in text ink
    ex, ey = x(series[-1][0]), y(series[-1][1])
    out.append(f'<circle cx="{ex:.1f}" cy="{ey:.1f}" r="4" fill="{SERIES[0]}" stroke="{SURFACE}" stroke-width="2"/>')
    out.append(f'<text x="{ex - 8:.1f}" y="{ey - 9:.1f}" font-size="11" fill="{TEXT}" text-anchor="end">{fmt(series[-1][1])}</text>')
    out.append("</svg>")
    return "\n".join(out)


def hbar_chart(items: list[tuple[str, float]], title: str, width: int = 760, fmt=lambda v: f"{v * 100:.1f}%") -> str:
    """Horizontal bars for one measure (e.g. sector weights), largest first, value printed at each bar end.

    One series, so no legend; the category name sits beside each bar.
    """
    if not items:
        return ""
    row, bar, mt = 24, 14, 34
    label_w = min(220, max(60, math.ceil(max(len(k) for k, _ in items) * 6.6) + 16))
    ml, mr = label_w, 64
    pw = width - ml - mr
    height = mt + row * len(items) + 8
    top = max(v for _, v in items) or 1
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
           f'font-family="-apple-system, Segoe UI, Helvetica, Arial, sans-serif" role="img" aria-label="{escape(title)}">',
           f'<rect width="{width}" height="{height}" fill="{SURFACE}"/>',
           f'<text x="8" y="18" font-size="13" font-weight="600" fill="{TEXT}">{escape(title)}</text>',
           f'<line x1="{ml}" y1="{mt - 4}" x2="{ml}" y2="{height - 8}" stroke="{GRID}" stroke-width="1"/>']
    for i, (k, v) in enumerate(items):
        y0 = mt + i * row + (row - bar) / 2
        w = max(v / top * pw, 2.0)
        r = min(4.0, w / 2)
        # square at the baseline, rounded at the data end
        out.append(f'<path d="M{ml},{y0:.1f} h{w - r:.1f} a{r},{r} 0 0 1 {r},{r} v{bar - 2 * r:.1f} '
                   f'a{r},{r} 0 0 1 {-r},{r} h{-(w - r):.1f} z" fill="{SERIES[0]}"/>')
        lab = k if len(k) * 6.6 + 16 <= label_w else k[: int((label_w - 16) / 6.6) - 1] + "…"
        out.append(f'<text x="{ml - 8}" y="{y0 + bar - 3:.1f}" font-size="11" fill="{TEXT}" text-anchor="end">{escape(lab)}</text>')
        out.append(f'<text x="{ml + w + 6:.1f}" y="{y0 + bar - 3:.1f}" font-size="11" fill="{TEXT_2}">{escape(fmt(v))}</text>')
    out.append("</svg>")
    return "\n".join(out)
