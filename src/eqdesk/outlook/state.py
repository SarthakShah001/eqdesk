"""Every number the outlook prints, computed from the store (and Kite's option chain when logged in).

`build()` returns a plain dict (JSON-safe) so a run can be stored, re-rendered and scored later.
Nothing here forecasts on its own: expectations come from the research results (quant/studies.py),
applied to today's state with the same classifiers the studies used.
"""

from __future__ import annotations

import bisect
import math
import sqlite3
import statistics
from datetime import date, datetime, time, timedelta

from ..config import IST, Config, now_ist
from ..datalayer import adjust, macro
from ..quant import setups as su
from ..quant import studies

GLOBAL_SERIES = [
    # (series, label, kind): kind decides how change is shown (pct, or bp for yields and spreads)
    ("CBOE:SPX", "S&P 500", "pct"), ("FRED:NASDAQCOM", "Nasdaq Composite", "pct"), ("CBOE:RUT", "Russell 2000", "pct"),
    ("FRED:NIKKEI225", "Nikkei 225", "pct"),
    ("CBOE:VIX", "US VIX", "level"), ("CBOE:VIX3M", "US VIX 3-month", "level"), ("CBOE:VVIX", "VVIX (vol of VIX)", "level"),
    ("CBOE:SKEW", "Cboe SKEW", "level"), ("CBOE:VXN", "Nasdaq volatility (VXN)", "level"),
    ("CBOE:VXEEM", "Emerging-market volatility (VXEEM)", "level"), ("CBOE:VXFXI", "China volatility (VXFXI)", "level"),
    ("CBOE:OVX", "Oil volatility (OVX)", "level"), ("CBOE:GVZ", "Gold volatility (GVZ)", "level"),
    ("UST:2Y", "US 2-year yield", "bp"), ("UST:10Y", "US 10-year yield", "bp"), ("UST:30Y", "US 30-year yield", "bp"),
    ("FRED:DTWEXBGS", "Dollar index (Fed broad)", "pct"), ("FRED:DCOILBRENTEU", "Brent crude, $", "pct"),
    ("FRED:BAMLH0A0HYM2", "US high-yield credit spread", "bp"), ("FRED:T10YIE", "US 10-year breakeven inflation", "bp"),
    ("MCX:CRUDEOIL", "Crude oil, MCX ₹", "pct"), ("MCX:GOLD", "Gold, MCX ₹", "pct"), ("CDS:USDINR", "USD/INR futures", "pct"),
]
SECTOR_INDICES = ["NIFTY BANK", "NIFTY IT", "NIFTY PHARMA", "NIFTY AUTO", "NIFTY FMCG", "NIFTY METAL", "NIFTY REALTY",
                  "NIFTY ENERGY", "NIFTY FIN SERVICE", "NIFTY PSU BANK", "NIFTY PVT BANK", "NIFTY MEDIA", "NIFTY INFRA",
                  "NIFTY CONSUMPTION", "NIFTY HEALTHCARE"]
STYLE_INDICES = ["NIFTY MIDCAP 150", "NIFTY SMLCAP 250", "NIFTY200MOMENTM30", "NIFTY200 VALUE 30", "NIFTY100 QUALTY30",
                 "NIFTY ALPHA 50", "NIFTY500 EQUAL WEIGHT"]
CAL_COUNTRIES = {"USD", "CNY", "JPY", "EUR", "GBP", "INR"}


# ------------------------------------------------------------------ sessions


from ..sessions import next_session  # noqa: E402  (re-exported: used by tests and callers)


def target(now: datetime, holidays: set[str]) -> tuple[date, str]:
    """The session an outlook run is for, and the kind of run: before 9:15 on a trading day it is that day
    (pre-market); later it is the next session (evening)."""
    today = now.date()
    trading = today.weekday() < 5 and today.isoformat() not in holidays
    if trading and now.time() < time(9, 15):
        return today, "premarket"
    return next_session(today, holidays), "evening"


# ------------------------------------------------------------------ small helpers


def _chg(series: list[tuple[str, float]], n: int, kind: str) -> float | None:
    if len(series) <= n:
        return None
    a, b = series[-1][1], series[-1 - n][1]
    if kind == "bp":
        return (a - b) * 100
    return (a / b - 1) * 100 if b else None


def _pct_rank(xs: list[float], x: float) -> float | None:
    return sum(1 for v in xs if v <= x) / len(xs) * 100 if xs else None


def _closes(conn, sym: str, n: int = 400) -> list[tuple[str, float]]:
    s = adjust.adjusted_closes(conn, sym)
    return s[-n:]


def _price_series(conn, name: str) -> list[tuple[str, float]]:
    return studies.macro_series_or_prices(conn, name)


# ------------------------------------------------------------------ blocks


def global_block(conn, last_india: str) -> dict:
    out = {"rows": [], "us_move": None, "us_sessions": 0}
    for name, label, kind in GLOBAL_SERIES:
        s = _price_series(conn, name)
        if not s:
            continue
        row = {"series": name, "label": label, "kind": kind, "date": s[-1][0], "last": s[-1][1],
               "d1": _chg(s, 1, "bp" if kind == "bp" else "pct"), "d5": _chg(s, 5, "bp" if kind == "bp" else "pct"),
               "d20": _chg(s, 20, "bp" if kind == "bp" else "pct")}
        yr = [v for _, v in s[-252:]]
        row["pctile_1y"] = _pct_rank(yr, s[-1][1]) if kind == "level" else None
        out["rows"].append(row)
    spx = macro.series(conn, "CBOE:SPX")
    if spx:
        ds = [d for d, _ in spx]
        j0 = bisect.bisect_left(ds, last_india)          # US sessions dated on/after the last Indian close
        if 0 < j0 < len(spx):
            out["us_move"] = studies.pct(spx[-1][1], spx[j0 - 1][1])
            out["us_sessions"] = len(spx) - j0
        elif j0 >= len(spx):
            out["us_move"], out["us_sessions"] = 0.0, 0
    vix, v3 = macro.series(conn, "CBOE:VIX"), macro.series(conn, "CBOE:VIX3M")
    if vix and v3 and vix[-1][0] == v3[-1][0]:
        out["vix_term"] = vix[-1][1] / v3[-1][1]          # over 1: inverted, near-term stress
    out["risk_appetite"] = risk_appetite(conn)
    return out


def risk_appetite(conn) -> dict | None:
    """A simple cross-asset risk gauge in the spirit of the Kansas City Fed's RORO index: each input's
    5-session change as a z-score against its last year, signed so that positive = risk-on, averaged.
    Context only: not tested for prediction."""
    inputs = [("CBOE:SPX", "pct", +1), ("CBOE:VIX", "level", -1), ("CBOE:VXEEM", "level", -1),
              ("FRED:BAMLH0A0HYM2", "level", -1), ("FRED:DTWEXBGS", "pct", -1)]
    parts = {}
    for name, kind, sign in inputs:
        s = _price_series(conn, name)
        if len(s) < 270:
            continue
        v = [x for _, x in s[-270:]]
        ch = [((v[i] / v[i - 5] - 1) * 100 if kind == "pct" else v[i] - v[i - 5]) for i in range(5, len(v))]
        sd = statistics.pstdev(ch[:-1])
        if sd:
            parts[name] = sign * (ch[-1] - statistics.mean(ch[:-1])) / sd
    if not parts:
        return None
    return {"score": statistics.mean(parts.values()), "parts": parts}


def india_block(conn) -> dict:
    bars = conn.execute("SELECT date, open, high, low, close FROM prices_daily WHERE symbol='NIFTY 50' "
                        "ORDER BY date DESC LIMIT 300").fetchall()[::-1]
    if len(bars) < 210:
        return {}
    c = [b[4] for b in bars]
    i = len(c) - 1
    out = {"date": bars[-1][0], "close": c[-1], "d1": studies.pct(c[-1], c[-2]), "d5": studies.pct(c[-1], c[-6]),
           "d20": studies.pct(c[-1], c[-21]), "trend": studies.trend_state(c, i)}
    for n in (20, 50, 200):
        out[f"sma{n}"] = sum(c[-n:]) / n
    rets = [studies.pct(c[k], c[k - 1]) for k in range(len(c) - 20, len(c))]
    out["rv20"] = statistics.stdev(rets) * math.sqrt(252)
    out["sd1"] = statistics.stdev(rets)
    out["levels"] = levels(bars)
    out["high_52w"] = max(c[-252:])
    vix = conn.execute("SELECT date, close FROM prices_daily WHERE symbol='INDIA VIX' ORDER BY date DESC LIMIT 260"
                       ).fetchall()[::-1]
    if vix:
        out["ivix"] = vix[-1][1]
        out["ivix_date"] = vix[-1][0]
        out["ivix_d5"] = vix[-1][1] - vix[-6][1] if len(vix) > 5 else None
        out["ivix_pctile_1y"] = _pct_rank([v for _, v in vix], vix[-1][1])
    bank = _closes(conn, "NIFTY BANK", 260)
    if len(bank) > 200:
        bc = [v for _, v in bank]
        out["bank"] = {"close": bc[-1], "d1": studies.pct(bc[-1], bc[-2]), "d5": studies.pct(bc[-1], bc[-6]),
                       "vs50": studies.pct(bc[-1], sum(bc[-50:]) / 50), "vs200": studies.pct(bc[-1], sum(bc[-200:]) / 200)}
    rel = []
    for sym in SECTOR_INDICES + STYLE_INDICES:
        s = _closes(conn, sym, 70)
        if len(s) > 60 and s[-1][0] == out["date"]:
            v = [x for _, x in s]
            rel.append({"index": sym, "style": sym in STYLE_INDICES, "d1": studies.pct(v[-1], v[-2]),
                        "rs5": studies.pct(v[-1], v[-6]) - out["d5"], "rs20": studies.pct(v[-1], v[-21]) - out["d20"],
                        "above50": v[-1] > sum(v[-50:]) / 50})
    out["sectors"] = rel
    return out


def levels(bars, lookback: int = 120, k: int = 3, band: float = 0.06) -> dict:
    """Support and resistance from swing lows and highs (a low/high that is the extreme of ±k sessions),
    within ±6% of the last close, nearest first, merged when within 0.25% of each other."""
    bars = bars[-lookback:]
    close = bars[-1][4]
    lows, highs = [], []
    for i in range(k, len(bars) - 1):
        win = bars[max(0, i - k):i + k + 1]
        if bars[i][3] == min(b[3] for b in win):
            lows.append((bars[i][3], bars[i][0]))
        if bars[i][2] == max(b[2] for b in win):
            highs.append((bars[i][2], bars[i][0]))

    def pick(cands, below):
        cands = [x for x in cands if (x[0] < close if below else x[0] > close) and abs(x[0] / close - 1) <= band]
        cands.sort(key=lambda x: -x[0] if below else x[0])
        out = []
        for v, d in cands:
            if all(abs(v / o["level"] - 1) > 0.0025 for o in out):
                out.append({"level": v, "date": d})
            if len(out) == 3:
                break
        return out

    return {"support": pick(lows, True), "resistance": pick(highs, False)}


def breadth_block(conn, symbols: list[str]) -> dict:
    """Breadth of the liquid list today and 5 and 20 sessions ago; advancers and decliners on the last day."""
    snap = {0: [0, 0, 0, 0], 5: [0, 0, 0, 0], 20: [0, 0, 0, 0]}   # above20, above50, above200, count
    adv = dec = hi = lo = 0
    last_date = None
    for s in symbols:
        # split-adjusted: a split or bonus must not look like a collapse below the averages or a 52-week low
        rows = adjust.clean_history(adjust.adjusted_closes(conn, s))[-275:]
        if len(rows) < 230:
            continue
        c = [r[1] for r in rows]
        last_date = max(last_date or rows[-1][0], rows[-1][0])
        for back, acc in snap.items():
            k = len(c) - 1 - back
            acc[0] += c[k] > sum(c[k - 19:k + 1]) / 20
            acc[1] += c[k] > sum(c[k - 49:k + 1]) / 50
            acc[2] += c[k] > sum(c[k - 199:k + 1]) / 200
            acc[3] += 1
        adv += c[-1] > c[-2]
        dec += c[-1] < c[-2]
        hi += c[-1] >= max(c[-253:-1])
        lo += c[-1] <= min(c[-253:-1])
    out = {"date": last_date, "advancers": adv, "decliners": dec, "new_highs": hi, "new_lows": lo}
    for back, (a20, a50, a200, n) in snap.items():
        if n:
            out[f"t{back}"] = {"n": n, "above20": a20 / n * 100, "above50": a50 / n * 100, "above200": a200 / n * 100}
    return out


def flows_block(conn) -> dict:
    dates = [r[0] for r in conn.execute("SELECT DISTINCT date FROM fpi_daily ORDER BY date DESC LIMIT 20")]
    if not dates:
        return {}

    def net(seg, route, ds):
        q = ",".join("?" * len(ds))
        r = conn.execute(f"SELECT SUM(net_inr), COUNT(*) FROM fpi_daily WHERE segment=? AND route=? AND date IN ({q})",
                         (seg, route, *ds)).fetchone()
        return r[0] if r and r[1] else None

    out = {"date": dates[0], "days": len(dates),
           "fpi_equity": net("Equity", "Sub-total", dates[:1]), "fpi_equity_5": net("Equity", "Sub-total", dates[:5]),
           "fpi_equity_20": net("Equity", "Sub-total", dates[:20]), "fpi_total": net("Total", "Total", dates[:1]),
           "mf_equity": net("Mutual Funds", "Equity schemes", dates[:1]),
           "mf_equity_5": net("Mutual Funds", "Equity schemes", dates[:5])}
    oi = conn.execute("SELECT date, oi_contracts FROM fpi_derivatives WHERE product='Index Futures' "
                      "ORDER BY date DESC LIMIT 2").fetchall()
    if oi:
        out["fpi_index_fut_oi"] = oi[0][1]
        out["fpi_index_fut_oi_chg"] = oi[0][1] - oi[1][1] if len(oi) > 1 else None
    return out


def events_block(conn, cfg: Config, session: date, now: datetime, holidays: set[str]) -> dict:
    nxt = next_session(session, holidays)
    until = datetime.combine(nxt, time(15, 30), IST)
    world = []
    for r in conn.execute("SELECT * FROM econ_calendar WHERE impact IN ('High','Medium','Holiday') ORDER BY at"):
        try:
            at = datetime.fromisoformat(r["at"]).astimezone(IST)
        except ValueError:
            continue
        if now - timedelta(hours=12) <= at <= until and (r["country"] in CAL_COUNTRIES):
            world.append({"at": at.strftime("%a %d %b %H:%M"), "country": r["country"], "title": r["title"],
                          "impact": r["impact"], "forecast": r["forecast"], "previous": r["previous"],
                          "past": at < now})
    from ..desk import calendar as cal
    from .. import universe

    india = [{"date": e["event_date"], "time": e["event_time"], "kind": e["kind"], "symbol": e["symbol"], "title": e["title"]}
             for e in cal.upcoming(conn, session, nxt + timedelta(days=4), universe.members(conn))]
    return {"world": world, "india": india, "session": session.isoformat(), "next_session": nxt.isoformat(),
            "pre_holiday": studies.is_pre_holiday(session, nxt), "weekday": session.strftime("%A")}


JUNK_HEADLINES = [r"option premium", r"\boi\s*&\s*price", r"share price today", r"stock price (today|live)",
                  r"live updates?", r"live blog", r"top (gainers|losers)", r"\bstocks? to (buy|watch|sell)\b",
                  r"stock picks?", r"trading guide", r"price target", r"target price", r"\bbuy or sell\b",
                  r"multibagger", r"\bhindi\b", r"\bquiz\b"]


def news_block(conn, cfg: Config, now: datetime, hours: int = 20, per_topic: int = 5) -> dict:
    """Headlines by topic, without SEO quote pages and live blogs, one per story (first words, publisher dropped)."""
    import re as _re

    from ..desk.news import headline_text

    from ..desk import news as nw

    pats = [_re.compile(p, _re.I) for p in (cfg.get("news.exclude_patterns") or JUNK_HEADLINES)]
    topics = {f.get("name"): f.get("topic") for f in (cfg.get("news.feeds", []) or []) if f.get("topic")}
    since = (now - timedelta(hours=hours)).isoformat()
    rows = conn.execute("SELECT feed, title, link, published_at, symbols FROM news_items WHERE published_at >= ? "
                        "ORDER BY published_at DESC", (since,)).fetchall()
    # stock matches made when a headline arrived are re-checked with today's matcher (it gets stricter)
    syms = sorted({x for r in rows if r["symbols"] for x in r["symbols"].split(",")})
    spats = nw._patterns(conn, syms) if syms else {}
    seen, out = set(), {"stocks": [], "macro": [], "global": [], "market": []}
    for r in rows:
        title = headline_text(r["title"], r["feed"])
        if any(p.search(title) for p in pats):
            continue
        key = _re.sub(r"[^a-z0-9 ]", "", title.lower())[:50]
        if key in seen:
            continue
        seen.add(key)
        matched = nw.match({k: spats[k] for k in (r["symbols"] or "").split(",") if k in spats}, title) if r["symbols"] else []
        item = {"title": title, "link": r["link"], "at": r["published_at"][:16], "feed": r["feed"],
                "symbols": ",".join(matched) or None}
        t = topics.get(r["feed"])
        if t in out and len(out[t]) < per_topic:
            out[t].append(item)
        elif item["symbols"] and len(out["stocks"]) < 8:
            out["stocks"].append(item)
    return out


def positioning_block(conn, kite, spot: float | None, now: datetime) -> dict:
    """Nifty options: OI by strike on the nearest expiry → PCR, the largest call and put OI strikes, ATM straddle.
    Positioning only: no published evidence that these predict the index."""
    if kite is None or not spot:
        return {}
    from ..desk import implied_move as im

    exp = conn.execute("SELECT MIN(expiry) FROM instruments WHERE exchange='NFO' AND name='NIFTY' AND instrument_type='CE' "
                       "AND expiry >= ?", (now.date().isoformat(),)).fetchone()[0]
    if not exp:
        return {}
    rows = conn.execute("SELECT tradingsymbol, strike, instrument_type FROM instruments WHERE exchange='NFO' AND name='NIFTY' "
                        "AND expiry=? AND instrument_type IN ('CE','PE') AND strike BETWEEN ? AND ?",
                        (exp, spot * 0.94, spot * 1.06)).fetchall()
    if not rows:
        return {}
    keys = [f"NFO:{r['tradingsymbol']}" for r in rows][:480]
    try:
        q = kite.quote(keys)
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}
    oi = {"CE": {}, "PE": {}}
    for r in rows:
        x = q.get(f"NFO:{r['tradingsymbol']}")
        if x:
            oi[r["instrument_type"]][r["strike"]] = x.get("oi") or 0
    ce, pe = sum(oi["CE"].values()), sum(oi["PE"].values())
    out = {"expiry": exp, "pcr": pe / ce if ce else None,
           "call_wall": max(oi["CE"], key=oi["CE"].get) if oi["CE"] else None,
           "put_wall": max(oi["PE"], key=oi["PE"].get) if oi["PE"] else None}
    pair = im.atm_pair(conn, "NFO", "NIFTY", exp, spot)
    if pair:
        strike, c_sym, p_sym = pair
        cp, _ = im.option_price(q.get(f"NFO:{c_sym}", {}))
        pp, _ = im.option_price(q.get(f"NFO:{p_sym}", {}))
        if cp and pp:
            out.update({"atm": strike, "straddle": cp + pp, "straddle_pct": (cp + pp) / spot * 100})
    return out


def options_block(conn, cfg: Config, kite, now: datetime, n_expiries: int = 3) -> dict:
    """ATM straddles on the nearest expiries of each index: the market's own expected move and implied vol.

    An ATM straddle is worth about 0.8 × σ√T × spot, so the 1-sd move to expiry ≈ straddle / 0.8 and
    σ ≈ straddle / spot / (0.8 √T). Approximate (no rates, no skew), but it is what the options cost.
    Each run is stored, so the history builds a percentile for today's implied vol."""
    if kite is None:
        return {}
    from ..desk import implied_move as im

    unders = cfg.get("implied_move.index_underlyings", {}) or {}
    today = now.date().isoformat()
    plan, keys = [], set(unders.values())
    for name in unders:
        exps = [r[0] for r in conn.execute(
            "SELECT DISTINCT expiry FROM instruments WHERE exchange='NFO' AND name=? AND instrument_type='CE' "
            "AND expiry >= ? ORDER BY expiry LIMIT ?", (name, today, n_expiries))]
        plan.append((name, exps))
    import time as _time

    _time.sleep(1.0)                      # Kite allows one quote request a second
    try:
        spots = kite.quote(list(keys))
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}
    legs = []
    for name, exps in plan:
        spot = (spots.get(unders[name]) or {}).get("last_price")
        if not spot:
            continue
        for e in exps:
            pair = im.atm_pair(conn, "NFO", name, e, spot)
            if pair:
                legs.append((name, e, spot, *pair))
    if not legs:
        return {}
    _time.sleep(1.0)
    try:
        q = kite.quote([f"NFO:{x}" for leg in legs for x in leg[4:6]])
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}
    rows, taken = [], now.isoformat()
    for name, e, spot, strike, ce, pe in legs:
        cp, _ = im.option_price(q.get(f"NFO:{ce}", {}))
        pp, _ = im.option_price(q.get(f"NFO:{pe}", {}))
        if not cp or not pp:
            continue
        dte = im.days_to_expiry(e, now)
        st = cp + pp
        iv = st / spot / (0.8 * math.sqrt(dte / 365)) * 100 if dte > 0.05 else None
        rows.append({"underlying": name, "expiry": e, "spot": spot, "strike": strike, "call": cp, "put": pp,
                     "straddle": st, "dte": dte, "iv": iv, "move_pts": st / 0.8, "move_pct": st / 0.8 / spot * 100})
        conn.execute("INSERT OR REPLACE INTO option_snapshots VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (taken, name, e, spot, strike, cp, pp, st, dte, iv))
    conn.commit()
    for r in rows:
        hist = [x[0] for x in conn.execute(
            "SELECT iv FROM option_snapshots WHERE underlying=? AND iv IS NOT NULL AND dte BETWEEN ? AND ? AND taken_at < ?",
            (r["underlying"], max(r["dte"] - 5, 0), r["dte"] + 5, taken))]
        r["iv_history"] = len(hist)
        r["iv_pctile"] = _pct_rank(hist, r["iv"]) if r["iv"] is not None and len(hist) >= 20 else None
    return {"rows": rows}


def regime_block(conn, india: dict, breadth: dict, research: dict) -> list[dict]:
    """Today's state on each dimension, with what followed the same state in our history."""
    rg = research.get("regimes", {})
    base = rg.get("baseline", {})
    today: dict[str, str | None] = {"trend": india.get("trend"),
                                    "breadth": studies.breadth_state((breadth.get("t0") or {}).get("above50")),
                                    "ivix": studies.ivix_state(india.get("ivix"))}
    usvix = macro.series(conn, "CBOE:VIX")
    today["usvix"] = studies.usvix_state(usvix[-1][1]) if usvix else None
    ust = macro.series(conn, "UST:10Y")
    today["ust10"] = studies.ust_state((ust[-1][1] - ust[-21][1]) * 100) if len(ust) > 21 else None
    for name, (small, big) in (("oil", (3, 10)), ("usdinr", (0.5, 2))):
        s = _price_series(conn, "MCX:CRUDEOIL" if name == "oil" else "CDS:USDINR")
        today[name] = studies.change_state(_chg(s, 20, "pct"), small, big) if len(s) > 21 else None
    out = []
    for name, state in today.items():
        if state is None:
            continue
        st = (rg.get(name) or {}).get(state)
        row = {"dimension": name, "label": studies.STATE_LABELS[name], "state": state}
        if st and base:
            n20, b20 = st["next20"], base["next20"]
            row.update({"n": n20["n"], "next5": st["next5"]["mean"], "next20": n20["mean"], "up20": n20["up"],
                        "sd20": n20["sd"], "base_up20": b20["up"], "base_next20": b20["mean"], "base_sd20": b20["sd"]})
            row["notable"] = n20["n"] >= 100 and abs(n20["up"] - b20["up"]) >= 8
        out.append(row)
    return out


def setups_block(conn, research: dict, symbols: list[str], fno: set[str], grades: dict, now: datetime,
                 limit: int = 8, min_price: float = 50.0, min_traded_cr: float = 20.0) -> dict:
    stats = research.get("setups", {})
    bench = studies.macro_series_or_prices(conn, "NIFTY 500")
    m5 = {bench[i][0]: studies.pct(bench[i][1], bench[i - 5][1]) for i in range(5, len(bench))}
    start = (now.date() - timedelta(days=500)).isoformat()
    hits: dict[str, list] = {k: [] for k in su.SETUPS}
    avoid = []
    for sym in symbols:
        s = su.load(conn, sym, start)
        if s is None or len(s.dates) < 260:
            continue
        i = len(s.dates) - 1
        if not su.tradable(s, i, min_price, min_traded_cr):      # no penny or thinly traded names on the screen
            continue
        g = grades.get(sym, {})
        hl = conn.execute("SELECT high, low, close FROM prices_daily WHERE symbol=? ORDER BY date DESC LIMIT 14", (sym,)).fetchall()
        atr = statistics.mean([(h - lw) / c * 100 for h, lw, c in hl if h and lw and c]) if hl else None
        info = {"symbol": sym, "close": s.close[i], "date": s.dates[i], "fno": sym in fno, "grade": g.get("composite"),
                "momentum": g.get("momentum"), "value": g.get("valuation"), "atr": atr,
                "r5": s.ret(i, 5), "r20": s.ret(i, 20),
                "vs20": studies.pct(s.close[i], s.sma(i, 20)), "vs200": studies.pct(s.close[i], s.sma(i, 200))}
        for k, (_, _, fn) in su.SETUPS.items():
            if fn(s, i, m5):
                hits[k].append(info)
        if su.weak_downtrend(s, i) and (g.get("composite") is not None and g["composite"] <= 35) and sym in fno:
            avoid.append(info)
    out = {"setups": [], "avoid": sorted(avoid, key=lambda x: x["grade"])[:limit]}
    for k, (name, rule, _) in su.SETUPS.items():
        st = stats.get(k) or {}
        ranked = sorted(hits[k], key=lambda x: -(x["grade"] if x["grade"] is not None else -1))
        out["setups"].append({"key": k, "name": name, "rule": rule, "validated": bool(st.get("validated")),
                              "edge20": st.get("edge20_mean"), "edge20_median": st.get("edge20_median"),
                              "h5": (st.get("h5") or {}).get("mean"), "h20": (st.get("h20") or {}).get("mean"),
                              "beat20": (st.get("h20") or {}).get("beat"), "n": st.get("n"),
                              "count": len(hits[k]), "stocks": ranked[:limit]})
    return out


def expectations(state: dict, research: dict, gift: float | None) -> dict:
    """Expected open (GIFT Nifty if given, else the US-move model) and expected range from India VIX."""
    india, glob = state.get("india", {}), state.get("global", {})
    out = {}
    gm = research.get("gap_model", {})
    model = gm.get("recent3y") or gm.get("all")
    close = india.get("close")
    if gift and close:
        out["gap"] = {"pct": studies.pct(gift, close), "source": "GIFT Nifty", "gift": gift}
    elif model and glob.get("us_move") is not None and glob.get("us_sessions", 0) == 0:
        out["gap"] = {"pending": True, "since": state.get("fresh", {}).get("expected")}
    elif model and glob.get("us_move") is not None:
        g = model["a"] + model["b"] * glob["us_move"]
        out["gap"] = {"pct": g, "source": "model", "sd": model["resid_sd"], "slope": model["b"], "us_move": glob["us_move"],
                      "us_sessions": glob.get("us_sessions")}
    if out.get("gap") is not None and not out["gap"].get("pending"):
        b = studies.gap_bucket(out["gap"]["pct"])
        out["gap"]["bucket"] = b
        out["gap"]["after_open"] = (research.get("gap_behaviour") or {}).get(b)
        if close:
            out["gap"]["points"] = close * out["gap"]["pct"] / 100
    vr = research.get("vix_range", {})
    if vr.get("model") and india.get("ivix") and close:
        m = vr["model"]
        rng = m["a"] + m["b"] * india["ivix"] / math.sqrt(252)
        band = vr.get(studies.ivix_state(india["ivix"]), {})
        out["range"] = {"pct": rng, "points": close * rng / 100, "move_median": band.get("move_median"),
                        "move_p80": band.get("move_p80"), "inside_1sd": m.get("inside_1sd"),
                        "vix_1sd": india["ivix"] / math.sqrt(252), "implied_vol": m.get("implied_vol"),
                        "realised_vol": m.get("realised_vol"), "premium_pts": m.get("premium_pts")}
    cal = research.get("calendar", {})
    ev = state.get("events", {})
    if cal:
        out["calendar"] = {"weekday": cal.get(ev.get("weekday")), "pre_holiday": cal.get("pre_holiday") if ev.get("pre_holiday") else None,
                           "other": cal.get("other")}
    return out


def freshness(conn, session: date, holidays: set[str]) -> dict:
    """Is the stored history up to the session before the one we are writing for?"""
    prev = session - timedelta(days=1)
    while prev.weekday() >= 5 or prev.isoformat() in holidays:
        prev -= timedelta(days=1)
    last = conn.execute("SELECT MAX(date) FROM prices_daily WHERE symbol='NIFTY 50'").fetchone()[0]
    missing = 0
    if last:
        d = date.fromisoformat(last)
        while d < prev:
            d += timedelta(days=1)
            missing += d.weekday() < 5 and d.isoformat() not in holidays
    return {"last_close": last, "expected": prev.isoformat(), "sessions_missing": missing}


def build(conn: sqlite3.Connection, cfg: Config, now: datetime | None = None, kind: str | None = None,
          gift: float | None = None, kite=None) -> dict:
    now = now or now_ist()
    from .. import sessions

    holidays = sessions.holidays(conn, cfg)
    session, auto_kind = target(now, holidays)
    research = studies.load_results(conn)
    from ..quant import grades as gr
    from .. import universe

    lists = list(cfg.get("outlook.universe", ["liquid500"]) or ["liquid500"])
    symbols = universe.members(conn, tuple(lists))
    fno = {r[0] for r in conn.execute("SELECT DISTINCT name FROM instruments WHERE exchange='NFO' AND instrument_type='FUT'")}
    _, gtable = gr.latest_table(conn)
    grades = {s: {f: r["score"] for f, r in facs.items()} for s, facs in gtable.items()}
    state: dict = {"run_at": now.isoformat(), "kind": kind or auto_kind, "session": session.isoformat(),
                   "fresh": freshness(conn, session, holidays), "has_research": bool(research),
                   "holiday_warning": sessions.coverage_warning(cfg, now.date())}
    state["india"] = india_block(conn)
    # the US move that matters is the one since the last Indian session that should exist,
    # even when our stored history is behind (stale data must not inflate the expected gap)
    state["global"] = global_block(conn, state["fresh"]["expected"])
    state["breadth"] = breadth_block(conn, symbols)
    state["flows"] = flows_block(conn)
    state["events"] = events_block(conn, cfg, session, now, holidays)
    state["news"] = news_block(conn, cfg, now)
    state["positioning"] = positioning_block(conn, kite, state["india"].get("close"), now)
    state["options"] = options_block(conn, cfg, kite, now)
    state["regime"] = regime_block(conn, state["india"], state["breadth"], research)
    state["setups"] = setups_block(conn, research, symbols, fno, grades, now,
                                   min_price=float(cfg.get("outlook.min_price", 50)),
                                   min_traded_cr=float(cfg.get("outlook.screen_min_traded_cr", 20)))
    state["expect"] = expectations(state, research, gift)
    return state
