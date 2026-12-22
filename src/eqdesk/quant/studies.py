"""Research behind the outlook: what our own history says about the next session and the next weeks.

`run()` recomputes every study from the store and saves the results in research_results; the outlook
reads them and applies them to today's state. State classifiers live here so the study and the daily
brief bucket a day the same way.

Studies
- gap_model: Nifty opening gap against the S&P 500's move since the previous Indian close (OLS), with
  a year-by-year out-of-sample check.
- gap_behaviour: by opening-gap size, how often the gap closes during the day and the drift after the open.
- vix_range: India VIX as a forecast of the day's range and move.
- calendar: pre-holiday sessions and weekdays.
- regimes: next 5 and 20 sessions by trend, breadth, India VIX, US VIX, the US 10-year's 20-day change,
  and oil and the rupee when their series are stored.
- setups: each stock setup against a survivorship baseline on today's liquid list.

Caveats the report prints: forward windows overlap (counts are days, not independent cases); the
stock universe is today's list, so dropped stocks are missing; returns are price only.
"""

from __future__ import annotations

import bisect
import json
import math
import sqlite3
import statistics
from collections import defaultdict
from datetime import date

from ..config import now_ist
from ..datalayer import macro
from . import setups as su

NIFTY, NIFTY500, IVIX = "NIFTY 50", "NIFTY 500", "INDIA VIX"


# ------------------------------------------------------------------ helpers


def pct(a: float, b: float) -> float:
    return (a / b - 1) * 100


def ols(x: list[float], y: list[float]) -> dict:
    mx, my = statistics.mean(x), statistics.mean(y)
    sxx = sum((a - mx) ** 2 for a in x)
    b = sum((a - mx) * (c - my) for a, c in zip(x, y)) / sxx
    a0 = my - b * mx
    res = [c - (a0 + b * a) for a, c in zip(x, y)]
    sst = sum((c - my) ** 2 for c in y)
    return {"a": a0, "b": b, "r2": 1 - sum(e * e for e in res) / sst if sst else 0.0,
            "resid_sd": statistics.stdev(res), "n": len(x),
            "t": b / math.sqrt(sum(e * e for e in res) / (len(x) - 2) / sxx)}


def summary(xs: list[float]) -> dict:
    if not xs:
        return {"n": 0}
    return {"n": len(xs), "mean": statistics.mean(xs), "median": statistics.median(xs),
            "up": sum(1 for x in xs if x > 0) / len(xs) * 100, "sd": statistics.stdev(xs) if len(xs) > 1 else None}


def clean(xs: list[float], cap: float = 60.0) -> list[float]:
    """Drop impossible values (data errors), then clip at the 1st and 99th percentiles."""
    xs = [x for x in xs if abs(x) <= cap]
    if len(xs) < 100:
        return xs
    s = sorted(xs)
    lo, hi = s[int(len(s) * 0.01)], s[int(len(s) * 0.99) - 1]
    return [min(max(x, lo), hi) for x in xs]


def nifty_bars(conn) -> list[tuple]:
    """(date, open, high, low, close) with a real open (index opens are sometimes stored equal to the close)."""
    return [tuple(r) for r in conn.execute(
        "SELECT date, open, high, low, close FROM prices_daily WHERE symbol=? AND date>='2010-01-01' ORDER BY date",
        (NIFTY,))]


# ------------------------------------------------------------------ state classifiers (shared with the outlook)


def trend_state(c: list[float], i: int) -> str | None:
    if i < 199:
        return None
    s50, s200 = sum(c[i - 49:i + 1]) / 50, sum(c[i - 199:i + 1]) / 200
    if c[i] > s50 > s200:
        return "uptrend"
    if c[i] < s50 < s200:
        return "downtrend"
    return "mixed"


def breadth_state(v: float | None) -> str | None:
    if v is None:
        return None
    return "under 25%" if v < 25 else "25-45%" if v < 45 else "45-65%" if v < 65 else "65-80%" if v < 80 else "over 80%"


def ivix_state(v: float | None) -> str | None:
    if v is None:
        return None
    return "under 12" if v < 12 else "12-15" if v < 15 else "15-20" if v < 20 else "20-25" if v < 25 else "25 and over"


def usvix_state(v: float | None) -> str | None:
    if v is None:
        return None
    return "under 15" if v < 15 else "15-20" if v < 20 else "20-30" if v < 30 else "30 and over"


def ust_state(bp: float | None) -> str | None:
    if bp is None:
        return None
    return ("down over 25 bp" if bp < -25 else "down 10-25 bp" if bp < -10 else "within 10 bp" if bp <= 10
            else "up 10-25 bp" if bp <= 25 else "up over 25 bp")


def change_state(p: float | None, small: float, big: float) -> str | None:
    """For oil and the rupee: 20-session % change bucketed."""
    if p is None:
        return None
    return (f"down over {big:g}%" if p < -big else f"down {small:g}-{big:g}%" if p < -small
            else f"within {small:g}%" if p <= small else f"up {small:g}-{big:g}%" if p <= big else f"up over {big:g}%")


STATE_ORDER = {
    "trend": ["uptrend", "mixed", "downtrend"],
    "breadth": ["under 25%", "25-45%", "45-65%", "65-80%", "over 80%"],
    "ivix": ["under 12", "12-15", "15-20", "20-25", "25 and over"],
    "usvix": ["under 15", "15-20", "20-30", "30 and over"],
    "ust10": ["down over 25 bp", "down 10-25 bp", "within 10 bp", "up 10-25 bp", "up over 25 bp"],
    "oil": ["down over 10%", "down 3-10%", "within 3%", "up 3-10%", "up over 10%"],
    "usdinr": ["down over 2%", "down 0.5-2%", "within 0.5%", "up 0.5-2%", "up over 2%"],
}
STATE_LABELS = {"trend": "Nifty trend (50- and 200-day averages)", "breadth": "Liquid stocks above their 50-day average",
                "ivix": "India VIX", "usvix": "US VIX", "ust10": "US 10-year yield, change over 20 sessions",
                "oil": "Crude oil (MCX), change over 20 sessions", "usdinr": "USD/INR, change over 20 sessions"}


def asof(series: list[tuple[str, float]], d: str, strict: bool = False):
    """Last (date, value) on or before d (before d if strict)."""
    ds = [x[0] for x in series]
    k = (bisect.bisect_left(ds, d) if strict else bisect.bisect_right(ds, d)) - 1
    return series[k] if k >= 0 else None


def change_over(series: list[tuple[str, float]], d: str, n: int, mode: str = "pct") -> float | None:
    ds = [x[0] for x in series]
    k = bisect.bisect_right(ds, d) - 1
    if k < n:
        return None
    a, b = series[k][1], series[k - n][1]
    return (a - b) * 100 if mode == "bp" else pct(a, b)


def breadth_by_date(conn, symbols: list[str], start: str = "2010-06-01") -> dict[str, float]:
    """Share of `symbols` above their 50-day average, per trading date (needs 100 stocks with data that day)."""
    up: dict[str, int] = defaultdict(int)
    tot: dict[str, int] = defaultdict(int)
    from ..datalayer import adjust

    for s in symbols:
        # split-adjusted, so a split or bonus never reads as a fall below the 50-day average
        rows = [r for r in adjust.clean_history(adjust.adjusted_closes(conn, s)) if r[0] >= start]
        run = 0.0
        closes = [r[1] for r in rows]
        for i, (d, c) in enumerate(rows):
            run += c
            if i >= 50:
                run -= closes[i - 50]
            if i >= 49:
                tot[d] += 1
                up[d] += c > run / 50
    return {d: up[d] / n * 100 for d, n in tot.items() if n >= 100}


# ------------------------------------------------------------------ studies


def gap_rows(bars, spx):
    """(date, us_move, gap, open_to_close, bar) for sessions with a usable open and a US session before them."""
    sd = [d for d, _ in spx]
    sv = [v for _, v in spx]
    out = []
    for i in range(1, len(bars)):
        d_prev, d = bars[i - 1][0], bars[i][0]
        j0, j1 = bisect.bisect_left(sd, d_prev), bisect.bisect_left(sd, d)
        if j1 <= j0 or j0 == 0:
            continue
        o, pc = bars[i][1], bars[i - 1][4]
        if not o or not pc or o == pc or o == bars[i][4]:
            continue
        out.append((d, pct(sv[j1 - 1], sv[j0 - 1]), pct(o, pc), pct(bars[i][4], o), bars[i]))
    return out


def study_gap_model(rows) -> dict:
    res = {}
    x, y = [r[1] for r in rows], [r[2] for r in rows]
    if len(x) < 200:
        return res
    res["all"] = ols(x, y)
    recent = [r for r in rows if r[0] >= f"{int(rows[-1][0][:4]) - 3}-01-01"]
    if len(recent) > 100:
        res["recent3y"] = ols([r[1] for r in recent], [r[2] for r in recent])
    # out of sample: each year predicted from all earlier years
    oos = []
    for y0 in sorted({r[0][:4] for r in rows})[3:]:
        tr = [r for r in rows if r[0] < f"{y0}-01-01"]
        te = [r for r in rows if r[0].startswith(y0)]
        if len(te) < 30 or len(tr) < 200:
            continue
        m = ols([r[1] for r in tr], [r[2] for r in tr])
        called = [(m["a"] + m["b"] * r[1], r[2]) for r in te if abs(m["a"] + m["b"] * r[1]) > 0.1]
        if called:
            oos.append({"year": y0, "n": len(te), "called": len(called),
                        "right": sum(1 for p, a in called if (p > 0) == (a > 0)) / len(called) * 100})
    res["out_of_sample"] = {"years": oos}
    return res


GAP_BUCKETS = [(-99, -1.0, "down over 1%"), (-1.0, -0.5, "down 0.5-1%"), (-0.5, -0.2, "down 0.2-0.5%"),
               (-0.2, 0.2, "flat (within 0.2%)"), (0.2, 0.5, "up 0.2-0.5%"), (0.5, 1.0, "up 0.5-1%"), (1.0, 99, "up over 1%")]


def gap_bucket(g: float) -> str:
    return next(lab for lo, hi, lab in GAP_BUCKETS if lo <= g < hi)


def study_gap_behaviour(rows, since: str = "2015-01-01") -> dict:
    by: dict[str, list] = defaultdict(list)
    for d, _, g, oc, b in rows:
        if d >= since:
            by[gap_bucket(g)].append((g, oc, b))
    out = {}
    for _, _, lab in GAP_BUCKETS:
        sel = by.get(lab, [])
        if len(sel) < 20:
            continue
        prev = [b[1] / (1 + g / 100) for g, _, b in sel]          # previous close
        filled = sum(1 for (g, _, b), pc in zip(sel, prev) if (g > 0 and b[3] <= pc) or (g < 0 and b[2] >= pc) or g == 0)
        oc = [x[1] for x in sel]
        out[lab] = {"n": len(sel), "filled": filled / len(sel) * 100, "oc": summary(oc),
                    "cc_mean": statistics.mean(g + o for g, o, _ in sel)}
    return out


def study_vix_range(bars, ivix: dict[str, float], since: str = "2015-01-01") -> dict:
    """India VIX against the next day's range and move.

    The share of days inside VIX's one-day 1-sd band says little about pricing: Nifty returns have fat
    tails, which put more days inside the band even when volatility is priced fairly. The fair comparison
    is volatility with volatility: realised (from squared daily log returns) against implied (VIX)."""
    x, rng, inside, n = [], [], 0, 0
    r2, iv2 = [], []
    by: dict[str, list] = defaultdict(list)
    for i in range(1, len(bars)):
        dp, d = bars[i - 1][0], bars[i][0]
        if d < since or dp not in ivix:
            continue
        sd1 = ivix[dp] / math.sqrt(252)
        move = abs(pct(bars[i][4], bars[i - 1][4]))
        hl = pct(bars[i][2], bars[i][3])
        x.append(sd1)
        rng.append(hl)
        inside += move <= sd1
        n += 1
        lr = math.log(bars[i][4] / bars[i - 1][4])
        r2.append(lr * lr)
        iv2.append((ivix[dp] / 100) ** 2 / 252)
        by[ivix_state(ivix[dp])].append((hl, move))
    if n < 200:
        return {}
    m2 = statistics.mean(r2)
    realised = math.sqrt(m2 * 252) * 100
    implied = math.sqrt(statistics.mean(iv2) * 252) * 100
    out = {"model": {**ols(x, rng), "inside_1sd": inside / n * 100, "realised_vol": realised, "implied_vol": implied,
                     "premium_pts": implied - realised, "kurtosis": statistics.mean(v * v for v in r2) / (m2 * m2)}}
    for k, v in by.items():
        out[k] = {"n": len(v), "range_median": statistics.median(a for a, _ in v),
                  "move_median": statistics.median(b for _, b in v),
                  "move_p80": sorted(b for _, b in v)[int(len(v) * 0.8)]}
    return out


def is_pre_holiday(d0: date, d1: date) -> bool:
    """d1 is the next session after d0: a holiday sits between unless the gap is just a weekend."""
    gap = (d1 - d0).days
    return gap > 3 or (gap >= 2 and d0.weekday() != 4)


def study_calendar(bars) -> dict:
    cc = [(bars[i][0], pct(bars[i][4], bars[i - 1][4])) for i in range(1, len(bars))]
    pre, other = [], []
    for k in range(len(cc) - 1):
        (d0, r), (d1, _) = cc[k], cc[k + 1]
        (pre if is_pre_holiday(date.fromisoformat(d0), date.fromisoformat(d1)) else other).append(r)
    out = {"pre_holiday": summary(pre), "other": summary(other)}
    for wd, lab in enumerate(("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")):
        out[lab] = summary([r for d, r in cc if date.fromisoformat(d).weekday() == wd])
    return out


def study_regimes(bars, states: dict[str, dict[str, str]]) -> dict:
    """states: name -> {date: state}. Returns name -> state -> next-5 and next-20 stats; plus a baseline."""
    c = [b[4] for b in bars]
    d = [b[0] for b in bars]
    f5 = {d[i]: pct(c[i + 5], c[i]) for i in range(len(c) - 5)}
    f20 = {d[i]: pct(c[i + 20], c[i]) for i in range(len(c) - 20)}
    start = d[200] if len(d) > 200 else d[0]
    out = {"baseline": {"next5": summary([v for k, v in f5.items() if k >= start]),
                        "next20": summary([v for k, v in f20.items() if k >= start])}}
    for name, by_date in states.items():
        groups: dict[str, list[str]] = defaultdict(list)
        for k, s in by_date.items():
            if s is not None and k in f20 and k >= start:
                groups[s].append(k)
        out[name] = {s: {"next5": summary([f5[k] for k in ks]), "next20": summary([f20[k] for k in ks])}
                     for s, ks in groups.items() if len(ks) >= 30}
    return out


def _setup_stats(es: list[dict], base: list[dict], cost: float) -> dict:
    """Net-of-cost averages at 5/10/20 sessions, and the 20-session edge over the baseline (gross)."""
    row = {"n": len(es)}
    for h in (5, 10, 20):
        xs = clean([e[h] for e in es])
        row[f"h{h}"] = {"mean": statistics.mean(xs) - cost, "beat": sum(1 for x in xs if x > cost) / len(xs) * 100,
                        "median": statistics.median(xs) - cost} if xs else None
    b20 = clean([e[20] for e in base])
    if b20 and row.get("h20"):
        row["edge20_mean"] = row["h20"]["mean"] + cost - statistics.mean(b20)
        row["edge20_median"] = row["h20"]["median"] + cost - statistics.median(b20)
    return row


def study_setups(conn, symbols: list[str], since: str = "2016-01-01", progress=None, cost: float = 0.4,
                 min_price: float = 50.0, min_traded_cr: float = 10.0, holdout: str = "2024-01-01") -> dict:
    """Each setup against a survivorship baseline, with what makes a backtest honest:
    - entry at the next session's open, benchmark from that same open (open to close for both);
    - a round-trip cost (`cost`, %) taken off every trade;
    - only stocks tradable at the time: price at least `min_price`, 20-day traded value at least `min_traded_cr`;
    - a holdout: rules were chosen on data before `holdout`, so a setup counts as validated only if it
      also beats the baseline after it."""
    bars = {r[0]: (r[1], r[2]) for r in conn.execute(
        "SELECT date, open, close FROM prices_daily WHERE symbol=? ORDER BY date", (NIFTY500,))}
    bd = sorted(bars)
    bclose = {d: bars[d][1] for d in bd}
    m5 = {bd[i]: pct(bclose[bd[i]], bclose[bd[i - 5]]) for i in range(5, len(bd))}
    ev: dict[str, list] = defaultdict(list)
    for n, sym in enumerate(symbols, 1):
        s = su.load(conn, sym, "2014-06-01")
        if s is None or len(s.dates) < 300:
            continue
        last: dict[str, int] = {}
        for i in range(260, len(s.dates) - 21):
            if s.dates[i] < since or not su.tradable(s, i, min_price, min_traded_cr):
                continue
            hits = ["baseline"] if i % 10 == 0 else []
            hits += [k for k, (_, _, fn) in su.SETUPS.items() if fn(s, i, m5)]
            if not hits:
                continue
            entry_day = s.dates[i + 1]
            b_open = (bars.get(entry_day) or (None, None))[0]
            if not b_open:
                continue
            for k in hits:
                if i - last.get(k, -99) < 10:
                    continue
                last[k] = i
                rec = {"date": s.dates[i]}
                for h in (5, 10, 20):
                    kh = bisect.bisect_right(bd, s.dates[i + h]) - 1
                    rec[h] = pct(s.close[i + h], s.open[i + 1]) - pct(bclose[bd[kh]], b_open)
                ev[k].append(rec)
        if progress and n % 100 == 0:
            progress(f"research: setups {n}/{len(symbols)} stocks")
    base = ev.get("baseline", [])
    base_by_year = defaultdict(list)
    for e in base:
        base_by_year[e["date"][:4]].append(e[20])
    base_year_mean = {y: statistics.mean(clean(v)) for y, v in base_by_year.items() if v}
    out = {}
    for k, es in ev.items():
        row = _setup_stats(es, base, cost)
        row["cost"], row["min_price"], row["min_traded_cr"] = cost, min_price, min_traded_cr
        if k != "baseline" and row.get("h20"):
            by_y = defaultdict(list)
            for e in es:
                by_y[e["date"][:4]].append(e[20])
            yrs = {y: statistics.mean(clean(v)) - base_year_mean.get(y, 0) for y, v in by_y.items() if len(v) >= 20}
            row["years_better"] = sum(1 for v in yrs.values() if v > 0) / len(yrs) * 100 if yrs else None
            row["years"] = len(yrs)
            fit = _setup_stats([e for e in es if e["date"] < holdout], [e for e in base if e["date"] < holdout], cost)
            hold = _setup_stats([e for e in es if e["date"] >= holdout], [e for e in base if e["date"] >= holdout], cost)
            row["fit"], row["holdout"] = fit, hold
            fit_ok = (fit["n"] >= 200 and (fit.get("edge20_mean") or 0) >= 0.3 and (fit.get("edge20_median") or 0) > 0
                      and (row["years_better"] or 0) >= 60)
            hold_ok = hold["n"] >= 100 and (hold.get("edge20_mean") or 0) > 0
            net_ok = (row["h20"]["mean"] or 0) > 0
            row["validated"] = bool(fit_ok and hold_ok and net_ok)
        out[k] = row
    return out


def macro_series_or_prices(conn, name: str) -> list[tuple[str, float]]:
    """A daily series from macro_series, else split-adjusted from prices_daily (indices, futures series)."""
    s = macro.series(conn, name)
    if s:
        return s
    from ..datalayer import adjust

    return adjust.adjusted_closes(conn, name)


# ------------------------------------------------------------------ run and store


def daily_states(conn, bars, breadth: dict[str, float]) -> dict[str, dict[str, str]]:
    """Each trading date's state on every dimension, as known at that day's close."""
    c = [b[4] for b in bars]
    d = [b[0] for b in bars]
    ivix = dict(conn.execute("SELECT date, close FROM prices_daily WHERE symbol=?", (IVIX,)).fetchall())
    usvix = macro.series(conn, "CBOE:VIX")
    ust = macro.series(conn, "UST:10Y")
    oil = macro_series_or_prices(conn, "MCX:CRUDEOIL")
    fx = macro_series_or_prices(conn, "CDS:USDINR")
    st: dict[str, dict[str, str]] = {k: {} for k in ("trend", "breadth", "ivix", "usvix", "ust10", "oil", "usdinr")}
    for i, day in enumerate(d):
        st["trend"][day] = trend_state(c, i)
        st["breadth"][day] = breadth_state(breadth.get(day))
        st["ivix"][day] = ivix_state(ivix.get(day))
        if usvix:
            v = asof(usvix, day, strict=True)            # the US close before India's close that day
            st["usvix"][day] = usvix_state(v[1]) if v else None
        if ust:
            st["ust10"][day] = ust_state(change_over(ust, day, 20, "bp"))
        if oil:
            st["oil"][day] = change_state(change_over(oil, day, 20), 3, 10)
        if fx:
            st["usdinr"][day] = change_state(change_over(fx, day, 20), 0.5, 2)
    return {k: v for k, v in st.items() if any(x is not None for x in v.values())}


def run(conn: sqlite3.Connection, cfg=None, progress=print, setups: bool = True) -> dict:
    bars = nifty_bars(conn)
    if len(bars) < 500:
        return {"note": "not enough Nifty history; run eqdesk backfill first"}
    spx = macro.series(conn, "CBOE:SPX")
    ivix = dict(conn.execute("SELECT date, close FROM prices_daily WHERE symbol=?", (IVIX,)).fetchall())
    lists = list((cfg.get("outlook.universe", ["liquid500"]) if cfg else ["liquid500"]) or ["liquid500"])
    q = ",".join("?" * len(lists))
    symbols = [r[0] for r in conn.execute(f"SELECT DISTINCT symbol FROM universe_members WHERE list IN ({q})", lists)]
    results: dict[str, dict] = {}
    rows = gap_rows(bars, spx) if spx else []
    if rows:
        results["gap_model"] = study_gap_model(rows)
        results["gap_behaviour"] = study_gap_behaviour(rows)
    results["vix_range"] = study_vix_range(bars, ivix)
    results["calendar"] = study_calendar(bars)
    progress("research: breadth history")
    breadth = breadth_by_date(conn, symbols)
    results["regimes"] = study_regimes(bars, daily_states(conn, bars, breadth))
    if setups:
        g = (lambda k, d: cfg.get(k, d)) if cfg else (lambda k, d: d)
        results["setups"] = study_setups(conn, symbols, progress=progress, cost=float(g("outlook.cost_pct", 0.4)),
                                         min_price=float(g("outlook.min_price", 50)),
                                         min_traded_cr=float(g("outlook.min_traded_cr", 10)))
    now = now_ist().isoformat()
    conn.execute("DELETE FROM research_results")
    for study, by_key in results.items():
        for key, stats in by_key.items():
            conn.execute("INSERT INTO research_results VALUES (?,?,?,?,?,?)",
                         (study, key, json.dumps(stats), bars[0][0], bars[-1][0], now))
    conn.commit()
    return results


def load_results(conn: sqlite3.Connection) -> dict[str, dict]:
    out: dict[str, dict] = defaultdict(dict)
    for r in conn.execute("SELECT study, key, stats FROM research_results"):
        out[r[0]][r[1]] = json.loads(r[2])
    return dict(out)


# ------------------------------------------------------------------ report


def _f(x, d=2, sign=True, unit="%"):
    if x is None:
        return "–"
    return (f"{x:+.{d}f}" if sign else f"{x:.{d}f}") + unit


def to_markdown(res: dict, sample: tuple[str, str] | None = None) -> str:
    L = ["# Research: what our history says", ""]
    if sample:
        L += [f"Nifty sample {sample[0]} to {sample[1]}. Forward windows overlap, so counts are days, not independent "
              "cases. Stock studies use today's liquid list (stocks that dropped out are missing) and price returns only.", ""]
    g = res.get("gap_model", {})
    if g.get("all"):
        m = g["all"]
        L += ["## Opening gap and the US session", "",
              f"Gap % = {m['a']:+.3f} + {m['b']:.3f} × S&P 500 move % since the last Indian close "
              f"({m['n']:,} sessions; R² {m['r2']:.2f}; residual sd {m['resid_sd']:.2f}%).", ""]
        oos = g.get("out_of_sample", {}).get("years", [])
        if oos:
            L += ["| Year | Sessions | Gaps called (over 0.1%) | Direction right |", "|---|---:|---:|---:|"]
            L += [f"| {o['year']} | {o['n']} | {o['called']} | {o['right']:.0f}% |" for o in oos]
            L.append("")
    gb = res.get("gap_behaviour", {})
    if gb:
        L += ["## After the open (2015 on)", "", "| Opening gap | Sessions | Gap closed during the day | Open to close avg | Open to close up |",
              "|---|---:|---:|---:|---:|"]
        for _, _, lab in GAP_BUCKETS:
            if lab in gb:
                b = gb[lab]
                L.append(f"| {lab} | {b['n']} | {b['filled']:.0f}% | {_f(b['oc']['mean'])} | {b['oc']['up']:.0f}% |")
        L.append("")
    vr = res.get("vix_range", {})
    if vr.get("model"):
        m = vr["model"]
        L += ["## India VIX and the next day's range (2015 on)", "",
              f"High-low range % = {m['a']:+.2f} + {m['b']:.2f} × VIX/√252 (R² {m['r2']:.2f}). Since 2015 India VIX "
              f"averaged {m.get('implied_vol', 0):.1f}% against realised volatility of {m.get('realised_vol', 0):.1f}%: a premium "
              f"of {m.get('premium_pts', 0):.1f} points. The close stayed within VIX's one-day 1-sd band on "
              f"{m['inside_1sd']:.0f}% of days, but that mostly reflects fat tails (kurtosis {m.get('kurtosis', 0):.0f}; "
              "3 for a normal curve), not pricing.", "",
              "| India VIX the day before | Days | Median range | Median move | 80% of moves under |", "|---|---:|---:|---:|---:|"]
        for k in STATE_ORDER["ivix"]:
            if k in vr:
                v = vr[k]
                L.append(f"| {k} | {v['n']} | {v['range_median']:.2f}% | {v['move_median']:.2f}% | {v['move_p80']:.2f}% |")
        L.append("")
    cal = res.get("calendar", {})
    if cal:
        L += ["## Calendar", "", "| Session | Days | Avg | Up |", "|---|---:|---:|---:|"]
        for k in ("pre_holiday", "other", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday"):
            if k in cal and cal[k].get("n"):
                L.append(f"| {k.replace('_', ' ')} | {cal[k]['n']} | {_f(cal[k]['mean'], 3)} | {cal[k]['up']:.0f}% |")
        L.append("")
    rg = res.get("regimes", {})
    if rg:
        base = rg.get("baseline", {})
        L += ["## Regimes: the Nifty's next 5 and 20 sessions", ""]
        if base:
            L += [f"Baseline: next 20 sessions {_f(base['next20']['mean'])} on average, up {base['next20']['up']:.0f}%, "
                  f"sd {_f(base['next20']['sd'], 2, False)}.", ""]
        for name in ("trend", "breadth", "ivix", "usvix", "ust10", "oil", "usdinr"):
            if name not in rg:
                continue
            L += [f"**{STATE_LABELS[name]}**", "", "| State | Days | Next 5 avg | up | Next 20 avg | up | Next 20 sd |",
                  "|---|---:|---:|---:|---:|---:|---:|"]
            for s in STATE_ORDER[name]:
                if s in rg[name]:
                    a, b = rg[name][s]["next5"], rg[name][s]["next20"]
                    L.append(f"| {s} | {b['n']} | {_f(a['mean'])} | {a['up']:.0f}% | {_f(b['mean'])} | {b['up']:.0f}% | "
                             f"{_f(b['sd'], 2, False)} |")
            L.append("")
    st = res.get("setups", {})
    if st:
        b = st.get("baseline") or {}
        L += ["## Stock setups against a survivorship baseline (2016 on)", "",
              f"Enter at the next open; return minus the Nifty 500 from that same open, after a {b.get('cost', 0.4):.1f}% "
              f"round-trip cost. Only stocks tradable at the time (price ₹{b.get('min_price', 50):.0f}+, 20-day traded value "
              f"₹{b.get('min_traded_cr', 10):.0f} cr+). The rules were chosen on data before 2024; validated means: on that "
              "data at least 200 cases, a 20-session edge over the baseline of 0.3 points or more with a positive median, "
              "better than the baseline in 60% of years; and on 2024 onwards (the holdout) still better than the "
              "baseline; and positive after costs.", "",
              "| Setup | Cases | 5 sessions, net | 20 sessions, net | beat | Edge over baseline (avg / median) | "
              "Holdout edge (cases) | Years better | Validated |",
              "|---|---:|---:|---:|---:|---:|---:|---:|:-:|"]
        if b.get("h20"):
            L.append(f"| Baseline: any tradable stock-day | {b['n']:,} | {_f(b['h5']['mean'])} | {_f(b['h20']['mean'])} | "
                     f"{b['h20']['beat']:.0f}% | – | – | – | – |")
        for k, (name, rule, _) in su.SETUPS.items():
            r = st.get(k)
            if not r or not r.get("h20"):
                continue
            ho = r.get("holdout") or {}
            L.append(f"| {name}: {rule} | {r['n']:,} | {_f(r['h5']['mean'])} | {_f(r['h20']['mean'])} | {r['h20']['beat']:.0f}% | "
                     f"{_f(r.get('edge20_mean'), 2, True, '')} / {_f(r.get('edge20_median'), 2, True, '')} | "
                     f"{_f(ho.get('edge20_mean'), 2, True, '')} ({ho.get('n', 0):,}) | "
                     f"{_f(r.get('years_better'), 0, False)} | {'yes' if r.get('validated') else 'no'} |")
        L.append("")
    return "\n".join(L) + "\n"
