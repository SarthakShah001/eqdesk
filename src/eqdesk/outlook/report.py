"""The outlook as markdown: the call first, then the evidence, then the scorecard and data gaps.

`the_call()` turns the numbers into a few plain sentences by fixed rules, so it never says more than the
evidence does. The optional AI write-up (narrative.py) can replace it, from the same numbers.
"""

from __future__ import annotations

from datetime import date


def f(x, d=1, sign=True, unit="%"):
    if x is None:
        return "–"
    return (f"{x:+,.{d}f}" if sign else f"{x:,.{d}f}") + unit


def ordinal(x) -> str:
    if x is None:
        return "–"
    n = int(round(x))
    suf = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suf}"


def pts(x):
    return "–" if x is None else f"{x:,.0f}"


def flags(state: dict) -> tuple[list[str], list[str]]:
    """(cautions, supports): evidence-backed or plainly stated conditions behind the stance."""
    cautions, supports = [], []
    for r in state.get("regime", []):
        if not r.get("notable"):
            continue
        txt = (f"{r['label'].lower()}: {r['state']} (next 20 sessions up {r['up20']:.0f}% of the time vs "
               f"{r['base_up20']:.0f}% normally, {r['n']:,} days)")
        (cautions if r["up20"] < r["base_up20"] else supports).append(txt)
    b = state.get("breadth", {})
    if b.get("t0") and b.get("t20") and b["t0"]["above50"] - b["t20"]["above50"] <= -15:
        cautions.append(f"breadth falling: {b['t0']['above50']:.0f}% of liquid stocks above their 50-day, "
                        f"from {b['t20']['above50']:.0f}% 20 sessions ago")
    ind = state.get("india", {})
    if ind.get("trend") == "downtrend":
        cautions.append("the Nifty is in a downtrend (below a falling 50-day that is under the 200-day)")
    ev = state.get("events", {})
    cal = state.get("expect", {}).get("calendar") or {}
    if ev.get("pre_holiday") and cal.get("pre_holiday"):
        p = cal["pre_holiday"]
        supports.append(f"the session is the last before a holiday ({p['up']:.0f}% of such sessions rose, "
                        f"avg {f(p['mean'], 2)})")
    return cautions, supports


def context_notes(state: dict) -> list[str]:
    """Readings worth knowing that our research has NOT shown to predict anything: kept out of the lean."""
    out = []
    ra = state.get("global", {}).get("risk_appetite")
    if ra and abs(ra["score"]) >= 1:
        out.append(f"global risk appetite is {'strong' if ra['score'] > 0 else 'weak'} this week (gauge {ra['score']:+.1f})")
    fl = state.get("flows", {})
    if fl.get("fpi_equity") is not None and abs(fl["fpi_equity"]) >= 3000:
        out.append(f"foreign investors {'sold' if fl['fpi_equity'] < 0 else 'bought'} ₹{abs(fl['fpi_equity']):,.0f} cr of "
                   f"equity on {fl['date']} (flows mostly follow prices)")
    return out


def the_call(state: dict) -> list[str]:
    ex, ind = state.get("expect", {}), state.get("india", {})
    out = []
    fr = state.get("fresh", {})
    if fr.get("sessions_missing"):
        out.append(f"**Data is {fr['sessions_missing']} session(s) old** (last stored close {fr['last_close']}): the range, "
                   "levels, breadth and setups below describe that day, not today, and no calls are logged for the "
                   "scorecard. Log in to Kite and run again.")
    g = ex.get("gap")
    if g and g.get("pending"):
        out.append(f"**Open:** no US session has closed since the last Indian session ({g['since']}), so there is no "
                   "model estimate yet. Run again before 9:15, ideally with GIFT Nifty (`eqdesk outlook --gift LEVEL`).")
    elif g:
        if g["source"] == "GIFT Nifty":
            s = f"**Open:** GIFT Nifty {g['gift']:,.0f} points to a gap of {f(g['pct'], 2)} (≈ {pts(g.get('points'))} points)."
        else:
            s = (f"**Open:** the S&P 500 moved {f(g['us_move'], 2)} since the last Indian close; our model "
                 f"(gap ≈ {g['slope']:.2f} × that) points to {f(g['pct'], 2)} (≈ {pts(g.get('points'))} points, typical error "
                 f"±{g['sd']:.2f}%). Check GIFT Nifty before the open; it carries more.")
        ao = g.get("after_open")
        if ao:
            s += (f" Opens {g['bucket']} closed their gap during the day {ao['filled']:.0f}% of the time; "
                  f"from the open the Nifty then averaged {f(ao['oc']['mean'], 2)} (up {ao['oc']['up']:.0f}% of days).")
        out.append(s)
    r = ex.get("range")
    if r:
        s = (f"**Range:** India VIX {ind.get('ivix', 0):.1f} implies a high-low range of about {f(r['pct'], 2, False)} "
             f"(≈ {pts(r['points'])} points).")
        if r.get("move_p80") is not None:
            s += (f" After similar VIX readings the median close-to-close move was {f(r['move_median'], 2, False)} and "
                  f"80% of days moved less than {f(r['move_p80'], 2, False)}.")
        near = next((x for x in (state.get("options") or {}).get("rows", []) if x["underlying"] == "NIFTY"), None)
        if near:
            s += (f" Options price a 1-sd Nifty move of ±{near['move_pts']:,.0f} points ({near['move_pct']:.2f}%) to the "
                  f"{near['expiry']} expiry.")
        if r.get("implied_vol"):
            s += (f" Since 2015 India VIX has averaged {r['implied_vol']:.1f}% against realised volatility of "
                  f"{r['realised_vol']:.1f}%: implied has carried a premium of about {r['premium_pts']:.1f} points. "
                  "Returns have fat tails, so most days are calmer than VIX implies and a few are far wilder.")
        out.append(s)
    cautions, supports = flags(state)
    if cautions or supports:
        lean = ("leans cautious" if len(cautions) > len(supports) else "leans supportive" if len(supports) > len(cautions)
                else "is mixed")
        s = f"**Backdrop:** the evidence {lean}."
        if cautions:
            s += " Against: " + "; ".join(cautions) + "."
        if supports:
            s += " For: " + "; ".join(supports) + "."
        out.append(s)
    else:
        out.append("**Backdrop:** no tested regime reading differs much from normal; expect an ordinary session.")
    ctx = context_notes(state)
    if ctx:
        out.append("**Context, not evidence** (untested as predictors): " + "; ".join(ctx) + ".")
    vs = [st for st in state.get("setups", {}).get("setups", []) if st.get("validated") and st.get("count")]
    if vs:
        out.append("**Stocks:** validated setups today: " + "; ".join(
            f"{st['name'].lower()} ({st['count']}: {', '.join(x['symbol'] for x in st['stocks'][:4])})" for st in vs) + ".")
    return out


def render(state: dict, card: dict | None = None, narrative: list[str] | None = None) -> str:
    sess = date.fromisoformat(state["session"])
    kind = {"premarket": "pre-market", "evening": "evening"}.get(state["kind"], state["kind"])
    L = [f"# Outlook for {sess:%A %d %B %Y}", "",
         f"_{kind.capitalize()} run, {state['run_at'][:16].replace('T', ' ')} IST. Numbers from code; expectations from "
         "studies on our own history (`eqdesk research`). Not advice._", ""]
    fr = state.get("fresh", {})
    if fr.get("sessions_missing"):
        L += [f"> **Stale data:** the stored Nifty history ends {fr['last_close']}, {fr['sessions_missing']} session(s) "
              f"short of {fr['expected']}. Log in to Kite (`eqdesk login`) and sync before trusting the levels and screens.", ""]
    if not state.get("has_research"):
        L += ["> No research results yet: run `eqdesk research` once (about 5 minutes) for the expectations below.", ""]
    L += ["## The call", ""] + [f"- {x}" for x in (narrative or the_call(state))] + [""]

    # global
    gl = state.get("global", {})
    if gl.get("rows"):
        L += ["## Overnight and global", "", "| Market | Last | Date | 1 day | 5 days | 20 days | 1-year percentile |",
              "|---|---:|---|---:|---:|---:|---:|"]
        for r in gl["rows"]:
            # yields and spreads change in basis points; prices and volatility levels in %
            def chg(x, bp=r["kind"] == "bp"):
                return f(x, 0, True, " bp") if bp else f(x, 1)

            last = f"{r['last']:,.2f}" + ("%" if r["kind"] == "bp" else "")
            L.append(f"| {r['label']} | {last} | {r['date']} | {chg(r['d1'])} | {chg(r['d5'])} | {chg(r['d20'])} | "
                     f"{f(r.get('pctile_1y'), 0, False, '')} |")
        extra = []
        if gl.get("vix_term"):
            extra.append(f"VIX / VIX 3-month {gl['vix_term']:.2f} ({'inverted: near-term stress' if gl['vix_term'] > 1 else 'normal upward slope'})")
        ra = gl.get("risk_appetite")
        if ra:
            extra.append(f"risk-appetite gauge {ra['score']:+.2f} (5-day moves of S&P 500, VIX, EM vol, credit, dollar as "
                         "z-scores; positive = risk-on; context only)")
        if extra:
            L += [""] + [f"- {x}" for x in extra]
        L.append("")

    # events
    ev = state.get("events", {})
    if ev and (ev.get("pre_holiday") or ev.get("world") or ev.get("india")):
        L += ["## Events", ""]
        if ev.get("pre_holiday"):
            L.append(f"- **{date.fromisoformat(ev['session']):%A} is the last session before a market holiday**; "
                     f"the next session is {date.fromisoformat(ev['next_session']):%A %d %B}.")
        if ev.get("world"):
            L += ["", "| When (IST) | Country | Event | Impact | Forecast | Previous |", "|---|---|---|---|---:|---:|"]
            for e in ev["world"]:
                L.append(f"| {e['at']}{' (past)' if e['past'] else ''} | {e['country']} | {e['title']} | {e['impact']} | "
                         f"{e['forecast'] or '–'} | {e['previous'] or '–'} |")
        if ev.get("india"):
            L += [""] + [f"- {e['date']}{' ' + e['time'] if e['time'] else ''}: {e['title']}" for e in ev["india"][:15]]
        L.append("")

    # flows and positioning
    fl, po = state.get("flows", {}), state.get("positioning", {})
    if fl or po:
        L += ["## Flows and positioning", ""]
        if fl:
            line = f"- FPI equity, {fl['date']}: {f(fl['fpi_equity'], 0, True, ' cr')}"
            if fl["days"] >= 5:
                line += f"; last 5 reporting days {f(fl['fpi_equity_5'], 0, True, ' cr')}"
            if fl["days"] >= 10:
                line += f"; last {fl['days']} {f(fl['fpi_equity_20'], 0, True, ' cr')}"
            L.append(line + (f" (history builds up from the first run: {fl['days']} day(s) stored)" if fl["days"] < 5 else "") + ".")
            if fl.get("mf_equity") is not None:
                L.append(f"- Mutual-fund equity schemes (NSDL): {f(fl['mf_equity'], 0, True, ' cr')} on the day; "
                         f"{f(fl['mf_equity_5'], 0, True, ' cr')} over 5 days.")
            if fl.get("fpi_index_fut_oi") is not None:
                L.append(f"- FPI index-futures open interest {fl['fpi_index_fut_oi']:,.0f} contracts"
                         + (f" ({fl['fpi_index_fut_oi_chg']:+,.0f} on the day)" if fl.get("fpi_index_fut_oi_chg") is not None else "")
                         + ". Research: flows mostly follow prices; context, not a signal.")
        if po.get("expiry"):
            L.append(f"- Nifty options, expiry {po['expiry']}: put/call OI ratio {f(po.get('pcr'), 2, False, '')}; "
                     f"largest call OI at {pts(po.get('call_wall'))}, largest put OI at {pts(po.get('put_wall'))}"
                     + (f"; ATM {pts(po['atm'])} straddle {po['straddle']:,.0f} ({po['straddle_pct']:.2f}% of spot)"
                        if po.get("straddle") else "") + ". Positioning only: no published evidence these predict.")
        L.append("")

    # options
    op = state.get("options", {})
    if op.get("rows"):
        L += ["## Index options", "", "| Index | Expiry | Days | ATM strike | Straddle | Implied 1-sd move to expiry | Implied vol | "
              "Vol percentile |", "|---|---|---:|---:|---:|---:|---:|---:|"]
        for r in op["rows"]:
            pct_txt = (ordinal(r["iv_pctile"]) if r.get("iv_pctile") is not None
                       else f"history building ({r.get('iv_history', 0)} runs)")
            L.append(f"| {r['underlying']} | {r['expiry']} | {r['dte']:.1f} | {r['strike']:,.0f} | {r['straddle']:,.1f} | "
                     f"±{r['move_pts']:,.0f} ({r['move_pct']:.2f}%) | {f(r['iv'], 1, False)} | {pct_txt} |")
        L += ["", "Approximate: an ATM straddle ≈ 0.8 × σ√T × spot (no rates or skew). Compare the near expiry's implied vol "
              "with India VIX (30-day) for the term structure; the scorecard will compare these implied moves with what "
              "happened.", ""]
    elif op.get("error"):
        L += ["## Index options", "", f"Option quotes failed: {op['error']}", ""]

    # India
    ind = state.get("india", {})
    if ind.get("close") is not None:
        lv = ind.get("levels", {})
        L += ["## India", "",
              f"- **Nifty 50** {ind['close']:,.0f} ({ind['date']}): {f(ind['d1'], 2)} on the day, {f(ind['d5'])} over 5 sessions, "
              f"{f(ind['d20'])} over 20. Trend: {ind['trend']}. 20-day {ind['sma20']:,.0f}, 50-day {ind['sma50']:,.0f}, "
              f"200-day {ind['sma200']:,.0f}. Realised volatility {ind['rv20']:.1f}% a year (1 sd ≈ {ind['sd1']:.2f}% a day).",
              "- Support (swing lows): " + (", ".join(f"{x['level']:,.0f} ({x['date']})" for x in lv.get("support", [])) or "none within 6%")
              + ". Resistance (swing highs): " + (", ".join(f"{x['level']:,.0f} ({x['date']})" for x in lv.get("resistance", []))
                                                   or "none within 6%") + "."]
        if ind.get("ivix") is not None:
            L.append(f"- India VIX {ind['ivix']:.2f} ({f(ind.get('ivix_d5'), 2, True, ' pt')} over 5 sessions; "
                     f"{ordinal(ind.get('ivix_pctile_1y'))} percentile of the past year).")
        if ind.get("bank"):
            b = ind["bank"]
            L.append(f"- Bank Nifty {b['close']:,.0f}: {f(b['d1'], 2)} on the day, {f(b['d5'])} over 5; "
                     f"{f(b['vs50'])} vs its 50-day, {f(b['vs200'])} vs its 200-day.")
        br = state.get("breadth", {})
        if br.get("t0"):
            t0, t5, t20 = br["t0"], br.get("t5", {}), br.get("t20", {})
            L.append(f"- Breadth ({t0['n']} liquid stocks): above the 50-day {t0['above50']:.0f}% (5 sessions ago "
                     f"{f(t5.get('above50'), 0, False)}, 20 ago {f(t20.get('above50'), 0, False)}); above the 20-day "
                     f"{t0['above20']:.0f}%; above the 200-day {t0['above200']:.0f}%. Last session {br['advancers']} up, "
                     f"{br['decliners']} down; {br['new_highs']} new 52-week highs, {br['new_lows']} new lows.")
        secs = [s for s in ind.get("sectors", []) if not s["style"]]
        if secs:
            top = sorted(secs, key=lambda s: -s["rs20"])
            L.append("- Sectors vs the Nifty over 20 sessions: leading " + ", ".join(f"{s['index'].replace('NIFTY ', '').title()} {f(s['rs20'])}" for s in top[:3])
                     + "; lagging " + ", ".join(f"{s['index'].replace('NIFTY ', '').title()} {f(s['rs20'])}" for s in top[-3:]) + ".")
        sty = [s for s in ind.get("sectors", []) if s["style"]]
        if sty:
            L.append("- Styles vs the Nifty over 20 sessions: " + ", ".join(f"{s['index'].replace('NIFTY', '').strip()} {f(s['rs20'])}" for s in sty) + ".")
        L.append("")

    # regime evidence
    rg = state.get("regime", [])
    if rg:
        L += ["## What history says about today's state", "",
              "| Dimension | Today | Days like it | Next 5 sessions avg | Next 20 avg | Next 20 up | Normally up | Next 20 sd |",
              "|---|---|---:|---:|---:|---:|---:|---:|"]
        for r in rg:
            if r.get("n"):
                L.append(f"| {r['label']} | {r['state']}{' **★**' if r.get('notable') else ''} | {r['n']:,} | {f(r['next5'], 2)} | "
                         f"{f(r['next20'], 2)} | {r['up20']:.0f}% | {r['base_up20']:.0f}% | {f(r['sd20'], 2, False)} |")
            else:
                L.append(f"| {r['label']} | {r['state']} | – | – | – | – | – | – |")
        L += ["", "★ differs from normal by 8 points or more on 100+ days. Windows overlap; treat as tendencies.", ""]

    # setups
    su_ = state.get("setups", {})
    if su_.get("setups"):
        L += ["## Stock setups (liquid list)", ""]
        others = [st for st in su_["setups"] if st.get("count") and not st["validated"]]
        for st in su_["setups"]:
            if not st.get("count") or not st["validated"]:
                continue
            tag = "validated"
            rec = (f"history: {f(st.get('h5'), 2)} over 5 sessions, {f(st.get('h20'), 2)} over 20 vs the Nifty 500, "
                   f"edge over a random stock {f(st.get('edge20'), 2, True, ' pts')}, {st['n']:,} cases") if st.get("n") else "no research yet"
            L += [f"**{st['name']}** ({tag}; {st['rule']}; {rec}): {st['count']} today.", "",
                  "| Stock | F&O | Close | Grade | Momentum | Value | 5 days | 20 days | vs 20-day | vs 200-day | ATR% |",
                  "|---|:-:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
            for x in st["stocks"]:
                L.append(f"| {x['symbol']} | {'F&O' if x['fno'] else ''} | {x['close']:,.1f} | {f(x['grade'], 0, False, '')} | "
                         f"{f(x['momentum'], 0, False, '')} | {f(x['value'], 0, False, '')} | {f(x['r5'])} | {f(x['r20'])} | "
                         f"{f(x['vs20'])} | {f(x['vs200'])} | {f(x['atr'], 1, False, '')} |")
            L.append("")
        if others:
            L += ["Also present today but **not validated** by the research (no edge over a random stock): "
                  + "; ".join(f"{st['name'].lower()} ({st['count']}"
                              + (f", edge {f(st.get('edge20'), 2, True, ' pts')}" if st.get("edge20") is not None else "") + ")"
                              for st in others) + ".", ""]
        if su_.get("avoid"):
            L += ["**Avoid on the long side** (F&O, grade 35 or lower, below a falling 50-day under the 200-day, down over a month): "
                  + ", ".join(f"{x['symbol']} ({f(x['r20'])} in 20 sessions)" for x in su_["avoid"]) + ".", ""]

    # news
    nw = state.get("news", {})
    if any(nw.get(k) for k in ("macro", "global", "market", "stocks")):
        L += ["## Headlines (last 20 hours)", ""]
        for k, lab in (("market", "Market"), ("macro", "India macro"), ("global", "Global"), ("stocks", "Stocks in the news")):
            if nw.get(k):
                L.append(f"**{lab}**")
                L += [f"- [{x['title'].replace('[', '(').replace(']', ')')}]({x['link']})" + (f" ({x['symbols']})" if k == "stocks" and x.get("symbols") else "")
                      for x in nw[k] if x.get("link")]
                L.append("")

    # scorecard
    if card:
        L += ["## Scorecard", ""]
        if card.get("gap"):
            g = card["gap"]
            L.append(f"- Opening gap: direction right on {f(g['right'], 0, False)} of {g['called']} called gaps; "
                     f"average miss {g['mae']:.2f} points of %.")
        if card.get("range"):
            r = card["range"]
            L.append(f"- Range: average miss {r['mae']:.2f}% ({'too wide' if r['bias'] < 0 else 'too narrow'} by {abs(r['bias']):.2f} on average).")
        if card.get("band"):
            L.append(f"- 80% move band: held on {card['band']['inside']:.0f}% of {card['band']['n']} sessions.")
        if card.get("straddle"):
            sd = card["straddle"]
            L.append(f"- Option-implied 1-sd moves to expiry: the index stayed inside on {sd['inside']:.0f}% of {sd['n']} "
                     f"expiries (68% if fairly priced); the median actual move was {sd['ratio']:.2f}× the implied one.")
        if card.get("setups"):
            s = card["setups"]
            L.append(f"- Setup picks: {f(s['avg5'], 2, True, ' pts')} vs the Nifty 500 after 5 sessions ({s['n5']} picks, "
                     f"{s['beat5']:.0f}% beat)" + (f"; {f(s['avg20'], 2, True, ' pts')} after 20 ({s['n20']})" if s.get("n20") else "") + ".")
        if card.get("last"):
            L.append(f"- Last scored session {card['last_session']}: " + "; ".join(
                _last_line(x) for x in card["last"] if not x["call"].startswith("setup:")) + ".")
        L += [f"- Over the last {card['sessions']} sessions with a scored call.", ""]

    gaps = state.get("gaps") or {}
    bad = {k: v for k, v in gaps.items() if v and v != "ok"}
    if bad:
        L += ["## Data gaps", ""] + [f"- {k}: {v}" for k, v in bad.items()] + [""]
    return "\n".join(L)


def _last_line(x: dict) -> str:
    p, a = x["predicted"], x["actual"]
    if x["call"] == "gap":
        return f"gap expected {f(p['pct'], 2)}, actual {f(a['pct'], 2)}"
    if x["call"] == "range":
        return f"range expected {f(p['pct'], 2, False)}, actual {f(a['pct'], 2, False)}"
    if x["call"] == "band":
        return f"move {f(a['move'], 2, False)} {'inside' if a['inside'] else 'outside'} the {f(p['p80'], 2, False)} band"
    return x["call"]
