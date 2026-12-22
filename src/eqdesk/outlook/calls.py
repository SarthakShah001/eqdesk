"""Log what each outlook run expected, score it when the session's data arrives, keep a running scorecard.

Calls, per run:
- gap: expected opening gap % (direction counts when over 0.1%)
- range: expected high-low range %
- band: the 80% move band for the close-to-close move
- setup:SYMBOL:key: a stock in a validated setup; scored at 5 and 20 sessions against the Nifty 500,
  entered at the session's open
"""

from __future__ import annotations

import json
import sqlite3
import statistics

from ..config import now_ist


def record(conn: sqlite3.Connection, run_id: int, state: dict, per_setup: int = 5) -> int:
    session = state["session"]
    ex = state.get("expect", {})
    calls = []
    if ex.get("gap") and not ex["gap"].get("pending"):
        calls.append(("gap", {"pct": ex["gap"]["pct"], "source": ex["gap"]["source"]}))
    if ex.get("range"):
        calls.append(("range", {"pct": ex["range"]["pct"]}))
        if ex["range"].get("move_p80") is not None:
            calls.append(("band", {"p80": ex["range"]["move_p80"]}))
    for r in (state.get("options") or {}).get("rows", []):
        calls.append((f"straddle:{r['underlying']}:{r['expiry']}", {"spot": r["spot"], "move_pts": r["move_pts"],
                                                                   "expiry": r["expiry"], "iv": r["iv"]}))
    for st in state.get("setups", {}).get("setups", []):
        if st.get("validated"):
            for s in st["stocks"][:per_setup]:
                calls.append((f"setup:{s['symbol']}:{st['key']}", {"close": s["close"], "grade": s["grade"],
                                                                 "edge20": st.get("edge20")}))
    conn.executemany("INSERT OR REPLACE INTO outlook_calls (run_id, call, session, predicted) VALUES (?,?,?,?)",
                     [(run_id, c, session, json.dumps(p)) for c, p in calls])
    conn.commit()
    return len(calls)


def _bar(conn, sym: str, d: str):
    return conn.execute("SELECT date, open, high, low, close FROM prices_daily WHERE symbol=? AND date=?", (sym, d)).fetchone()


def _prev_close(conn, sym: str, d: str):
    r = conn.execute("SELECT close FROM prices_daily WHERE symbol=? AND date<? ORDER BY date DESC LIMIT 1", (sym, d)).fetchone()
    return r[0] if r else None


def _close_after(conn, sym: str, d: str, n: int):
    """The close n sessions after session d (d itself is session 0)."""
    r = conn.execute("SELECT date, close FROM prices_daily WHERE symbol=? AND date>=? ORDER BY date LIMIT 1 OFFSET ?",
                     (sym, d, n)).fetchone()
    return (r[0], r[1]) if r else None


def score(conn: sqlite3.Connection) -> int:
    """Fill `actual` for calls whose outcome is now in the store. Returns calls scored or updated."""
    n = 0
    now = now_ist().isoformat()
    for r in conn.execute("SELECT * FROM outlook_calls WHERE scored_at IS NULL").fetchall():
        call, d, pred = r["call"], r["session"], json.loads(r["predicted"])
        actual = json.loads(r["actual"]) if r["actual"] else {}
        done = False
        if call in ("gap", "range", "band"):
            bar, pc = _bar(conn, "NIFTY 50", d), _prev_close(conn, "NIFTY 50", d)
            if not bar or not pc:
                continue
            if call == "gap":
                if not bar["open"] or bar["open"] == bar["close"]:
                    continue                                    # no usable open stored for that day
                g = (bar["open"] / pc - 1) * 100
                actual = {"pct": g, "error": g - pred["pct"],
                          "called": abs(pred["pct"]) > 0.1, "right": (g > 0) == (pred["pct"] > 0)}
            elif call == "range":
                rg = (bar["high"] / bar["low"] - 1) * 100
                actual = {"pct": rg, "error": rg - pred["pct"]}
            else:
                mv = abs(bar["close"] / pc - 1) * 100
                actual = {"move": mv, "inside": mv <= pred["p80"]}
            done = True
        elif call.startswith("straddle:"):
            _, und, exp = call.split(":", 2)
            sym = {"NIFTY": "NIFTY 50", "BANKNIFTY": "NIFTY BANK"}.get(und, und)
            bar = _bar(conn, sym, exp)
            if not bar:
                continue
            mv = abs(bar["close"] - pred["spot"])
            actual = {"move_pts": mv, "inside": mv <= pred["move_pts"], "ratio": mv / pred["move_pts"]}
            done = True
        elif call.startswith("setup:"):
            _, sym, _ = call.split(":", 2)
            bar, b0 = _bar(conn, sym, d), _prev_close(conn, "NIFTY 500", d)
            if not bar or not bar["open"] or not b0:
                continue
            for h in (5, 20):
                if f"x{h}" in actual:
                    continue
                s, b = _close_after(conn, sym, d, h - 1), _close_after(conn, "NIFTY 500", d, h - 1)
                if s and b and s[0] == b[0]:
                    actual[f"x{h}"] = ((s[1] / bar["open"] - 1) - (b[1] / b0 - 1)) * 100
            done = "x20" in actual
            if not actual:
                continue
        conn.execute("UPDATE outlook_calls SET actual=?, scored_at=? WHERE run_id=? AND call=?",
                     (json.dumps(actual), now if done else None, r["run_id"], call))
        n += 1
    conn.commit()
    return n


def scorecard(conn: sqlite3.Connection, last_n_sessions: int = 60) -> dict:
    """Running record over the last N sessions with a scored call, plus the most recent session's results."""
    rows = conn.execute("""SELECT c.*, o.kind FROM outlook_calls c JOIN outlook_runs o ON o.id=c.run_id
                           WHERE c.actual IS NOT NULL ORDER BY c.session DESC""").fetchall()
    if not rows:
        return {}
    sessions = sorted({r["session"] for r in rows}, reverse=True)[:last_n_sessions]
    keep = [r for r in rows if r["session"] in sessions]
    # one row per session and call: prefer the latest run (pre-market beats evening)
    best: dict[tuple[str, str], sqlite3.Row] = {}
    for r in keep:
        k = (r["session"], r["call"])
        if k not in best or r["run_id"] > best[k]["run_id"]:
            best[k] = r
    out: dict = {"sessions": len(sessions), "last_session": sessions[0], "last": []}
    gaps = [json.loads(r["actual"]) for (s, c), r in best.items() if c == "gap"]
    called = [g for g in gaps if g.get("called")]
    if gaps:
        out["gap"] = {"n": len(gaps), "called": len(called),
                      "right": sum(1 for g in called if g["right"]) / len(called) * 100 if called else None,
                      "mae": statistics.mean(abs(g["error"]) for g in gaps)}
        by_src: dict[str, list] = {}
        for (s_, c), r in best.items():
            if c == "gap":
                by_src.setdefault(json.loads(r["predicted"]).get("source", "model"), []).append(json.loads(r["actual"]))
        out["gap"]["by_source"] = {k: {"n": len(v), "mae": statistics.mean(abs(g["error"]) for g in v)}
                                   for k, v in by_src.items()}
    rng = [json.loads(r["actual"]) for (s, c), r in best.items() if c == "range"]
    if rng:
        out["range"] = {"n": len(rng), "mae": statistics.mean(abs(x["error"]) for x in rng),
                        "bias": statistics.mean(x["error"] for x in rng)}
    band = [json.loads(r["actual"]) for (s, c), r in best.items() if c == "band"]
    if band:
        out["band"] = {"n": len(band), "inside": sum(1 for b in band if b["inside"]) / len(band) * 100}
    st = [json.loads(r["actual"]) for (s, c), r in best.items() if c.startswith("setup:")]
    x5 = [a["x5"] for a in st if "x5" in a]
    x20 = [a["x20"] for a in st if "x20" in a]
    if x5:
        out["setups"] = {"n5": len(x5), "avg5": statistics.mean(x5), "beat5": sum(1 for v in x5 if v > 0) / len(x5) * 100,
                         "n20": len(x20), "avg20": statistics.mean(x20) if x20 else None}
    # one straddle call per underlying and expiry: the earliest run (the longest horizon priced)
    first: dict[str, dict] = {}
    for r in sorted(keep, key=lambda r: r["run_id"]):
        if r["call"].startswith("straddle:") and r["call"] not in first:
            first[r["call"]] = json.loads(r["actual"])
    if first:
        v = list(first.values())
        out["straddle"] = {"n": len(v), "inside": sum(1 for a in v if a["inside"]) / len(v) * 100,
                           "ratio": statistics.median(a["ratio"] for a in v)}
    for (s, c), r in sorted(best.items()):
        if s == sessions[0] and not c.startswith("straddle:"):
            out["last"].append({"call": c, "predicted": json.loads(r["predicted"]), "actual": json.loads(r["actual"])})
    return out
