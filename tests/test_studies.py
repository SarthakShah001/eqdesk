"""Research studies on a synthetic market with known properties."""

from __future__ import annotations

import random
from datetime import date, timedelta

import pytest

from eqdesk import universe
from eqdesk.datalayer import macro, prices
from eqdesk.quant import setups as su
from eqdesk.quant import studies


def _weekdays(start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def build_market(conn):
    """A synthetic market: Nifty opens 0.3 × the US move away from its close; 110 random-walk stocks."""
    rnd = random.Random(7)
    days = _weekdays(date(2018, 1, 1), 1300)
    # US session on the same calendar days; the Nifty opens 0.3 × the US move away from its last close
    spx, nifty, n500, vix = [], [], [], []
    us, px = 3000.0, 10000.0
    for d in days:
        r_us = rnd.gauss(0.04, 1.0)
        us *= 1 + r_us / 100
        spx.append((d.isoformat(), us))
    for k, d in enumerate(days):
        r_us = (spx[k - 1][1] / spx[k - 2][1] - 1) * 100 if k >= 2 else 0.0
        o = px * (1 + (0.3 * r_us + rnd.gauss(0, 0.2)) / 100)
        c = o * (1 + rnd.gauss(0.03, 0.7) / 100)
        hi, lo = max(o, c) * (1 + abs(rnd.gauss(0, 0.3)) / 100), min(o, c) * (1 - abs(rnd.gauss(0, 0.3)) / 100)
        nifty.append({"date": d.isoformat(), "open": o, "high": hi, "low": lo, "close": c, "volume": 1})
        n500.append({"date": d.isoformat(), "open": o * 0.9, "close": c * 0.9, "volume": 1})
        vix.append({"date": d.isoformat(), "close": 14 + 4 * abs(rnd.gauss(0, 1)), "volume": 1})
        px = c
    prices.store_candles(conn, "NIFTY 50", nifty)
    prices.store_candles(conn, "NIFTY 500", n500)
    prices.store_candles(conn, "INDIA VIX", vix)
    macro._store_series(conn, "CBOE:SPX", spx, "cboe")
    macro._store_series(conn, "CBOE:VIX", [(d, 18.0) for d, _ in spx], "cboe")
    macro._store_series(conn, "UST:10Y", [(d, 4 + k / 1000) for k, (d, _) in enumerate(spx)], "treasury")
    # 110 stocks: random walks; a few with sharp dips that then recover
    for j in range(110):
        sym = f"S{j:03d}"
        universe.upsert_security(conn, sym, name=sym)
        conn.execute("INSERT INTO universe_members (list, symbol, added_at) VALUES ('liquid500', ?, '2026-01-01')", (sym,))
        p, rows = 100.0, []
        for k, d in enumerate(days):
            drift = 0.08 if j % 2 == 0 else -0.02
            p *= 1 + rnd.gauss(drift, 1.5) / 100
            rows.append({"date": d.isoformat(), "open": p * (1 + rnd.gauss(0, 0.3) / 100), "high": p, "low": p,
                         "close": p, "volume": 2_000_000 + rnd.randint(0, 500_000)})
        prices.store_candles(conn, sym, rows)
    conn.commit()
    return days


def test_run_recovers_the_planted_gap_and_stores(conn, cfg, market):
    res = studies.run(conn, cfg, progress=lambda m: None)
    g = res["gap_model"]["all"]
    assert g["b"] == pytest.approx(0.3, abs=0.03) and g["r2"] > 0.5
    assert res["gap_model"]["out_of_sample"]["years"][-1]["right"] > 80
    assert "flat (within 0.2%)" in res["gap_behaviour"]
    vm = res["vix_range"]["model"]
    assert vm["n"] > 200 and vm["implied_vol"] > 0 and vm["realised_vol"] > 0 and vm["kurtosis"] > 0
    assert {"pre_holiday", "Monday"} <= set(res["calendar"])
    rg = res["regimes"]
    assert "baseline" in rg and "trend" in rg and "breadth" in rg and "ust10" in rg and "usvix" in rg
    st = res["setups"]
    assert st["baseline"]["n"] > 1000 and st["baseline"]["h20"] is not None
    assert all("validated" in v for k, v in st.items() if k != "baseline" and v.get("h20"))
    back = studies.load_results(conn)
    assert back["gap_model"]["all"]["b"] == pytest.approx(g["b"])
    md = studies.to_markdown(res, ("2018-01-01", "2022-12-30"))
    assert "## Opening gap" in md and "## Stock setups" in md and "Validated" in md


def test_states_and_setup_rules():
    assert studies.ivix_state(13.6) == "12-15" and studies.ust_state(30) == "up over 25 bp"
    assert studies.change_state(-12, 3, 10) == "down over 10%" and studies.breadth_state(37) == "25-45%"
    c = [100.0] * 260 + [91.0]
    assert studies.trend_state(c, 260) == "downtrend"      # 91 < 50-day 99.8 < 200-day 99.96
    s = su.Series("X", [f"d{i:04d}" for i in range(300)], [100 + i * 0.5 for i in range(295)] + [240, 236, 230, 226, 224],
                  [100.0] * 300, [1000.0] * 300)
    assert su.dip_in_uptrend(s, 299)           # down over 8% in 5 sessions, still above the 200-day
    assert not su.falling_knife(s, 299)
    s2 = su.Series("Y", [f"d{i:04d}" for i in range(300)], [100 + i * 0.1 for i in range(300)],
                   [100.0] * 300, [1000.0] * 290 + [5000.0] * 10)
    assert su.high_on_volume(s2, 299) and su.near_high(s2, 299)


def test_pre_holiday():
    assert studies.is_pre_holiday(date(2026, 12, 24), date(2026, 12, 28))      # Thu, then Mon: Christmas
    assert not studies.is_pre_holiday(date(2026, 12, 18), date(2026, 12, 21))  # Fri, then Mon: weekend
    assert not studies.is_pre_holiday(date(2026, 12, 22), date(2026, 12, 23))


def test_clean_history_drops_everything_before_an_impossible_jump():
    from eqdesk.datalayer import adjust

    s = [("d1", 0.5), ("d2", 0.5), ("d3", 995.0), ("d4", 1000.0), ("d5", 1010.0)]
    assert adjust.clean_history(s) == s[2:]
    ok = [("d1", 100.0), ("d2", 150.0), ("d3", 90.0)]          # +50% and -40%: real moves, kept
    assert adjust.clean_history(ok) == ok
    assert adjust.clean_history([("d1", 100.0), ("d2", 30.0), ("d3", 31.0)]) == [("d2", 30.0), ("d3", 31.0)]


def test_tradable_floor_and_holdout_rule(conn, cfg, market):
    from eqdesk.quant import setups as su_

    s = su_.Series("P", [f"d{i:03d}" for i in range(40)], [10.0] * 40, [10.0] * 40, [5_000_000.0] * 40, [10.0] * 40)
    assert not su_.tradable(s, 30, 50, 10)                   # ₹10 stock: under the price floor
    s2 = su_.Series("Q", [f"d{i:03d}" for i in range(40)], [200.0] * 40, [200.0] * 40, [10_000.0] * 40, [200.0] * 40)
    assert not su_.tradable(s2, 30, 50, 10)                  # ₹0.2 cr a day: under the liquidity floor
    s3 = su_.Series("R", [f"d{i:03d}" for i in range(40)], [200.0] * 40, [200.0] * 40, [1_000_000.0] * 40, [200.0] * 40)
    assert su_.tradable(s3, 30, 50, 10)                      # ₹20 cr a day
    res = studies.run(conn, cfg, progress=lambda m: None)
    for k, r in res["setups"].items():
        if k != "baseline" and r.get("h20"):
            assert "holdout" in r and r["holdout"]["n"] == 0   # synthetic history ends in 2022: no holdout yet
            assert r["validated"] is False                     # so nothing can be validated
