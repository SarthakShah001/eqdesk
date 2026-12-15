"""Stage 6: BSE results history, profile and peers; factor grades."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from eqdesk.datalayer import bse_results as br
from eqdesk.datalayer import fundamentals as fund

from bse_fixture import FakeBseApi


def test_quarter_ids():
    assert br.qid_for(date(2026, 9, 30)) == "131"
    assert br.qid_for(date(2018, 12, 31)) == "100"
    assert br.qid_for(date(2011, 6, 30)) == "70"
    assert br.qid_for(date(2026, 3, 31), fy=True) == "129.50"
    plan = br.wanted_periods(date(2026, 12, 15), 2)
    assert plan[0] == ("131", date(2026, 9, 30), "Q")
    assert ("129.50", date(2026, 3, 31), "FY") in plan
    assert len([p for p in plan if p[2] == "Q"]) == 8 and len([p for p in plan if p[2] == "FY"]) == 2


def test_deadline_known_at():
    assert br.deadline_known_at(date(2026, 9, 30), "Q") == date(2026, 11, 15)
    assert br.deadline_known_at(date(2026, 3, 31), "FY") == date(2026, 5, 31)
    assert br.deadline_known_at(date(2020, 3, 31), "Q") == date(2020, 8, 4)


def test_canonical_mapping_infy():
    api = FakeBseApi()
    p = br.parse_detailed(br.bse_api.results_detailed(api, "500209", "128"))
    assert br.period_type_of(p) == "Q" and p["end"] == date(2025, 12, 31)
    m = br.canonical(p, 10.0)
    assert m["revenue"] == pytest.approx(37996.0)
    assert m["expenses"] == pytest.approx(29456.0) and m["tax"] == pytest.approx(2308.0)
    assert m["exceptional"] == pytest.approx(-1146.0)
    assert m["net_profit"] == pytest.approx(7363.0) and m["eps"] == pytest.approx(17.85)
    # EBITDA = PBT + finance + depreciation - other income - exceptional
    assert m["ebitda"] == pytest.approx(9671.0 + 45 + 585 - 2277 + 1146)
    assert m["opm_pct"] == pytest.approx(m["ebitda"] / 37996 * 100)


def test_canonical_mapping_bank():
    api = FakeBseApi()
    p = br.parse_detailed(br.bse_api.results_detailed(api, "500180", "131"))
    m = br.canonical(p, 10.0)
    assert m["revenue"] == m["interest_earned"] == pytest.approx(83426.6)
    assert m["nii"] == pytest.approx(83426.6 - 48807.42)
    assert m["gnpa_pct"] == pytest.approx(1.11) and m["nnpa_pct"] == pytest.approx(0.37)
    assert m["provisions"] == pytest.approx(3573.62) and m["roa_pct"] == pytest.approx(0.45)
    assert m["eps"] == pytest.approx(12.66) and m["face_value"] == 1.0
    assert "opm_pct" not in m          # banks get no EBITDA margin


def test_consolidated_parse_and_unit():
    api = FakeBseApi()
    p = br.parse_consolidated(br.bse_api.results_consolidated(api, "500209", "131"))
    assert p["unit"] == "million"
    m = br.canonical(p, br.UNIT_FACTORS[p["unit"]])
    assert m["revenue"] == pytest.approx(49244.0)
    assert m["net_profit"] == pytest.approx(7838.0)       # after minority interest line wins
    assert m["eps"] is None


def test_calibrate_units():
    api = FakeBseApi()
    p = br.parse_detailed(br.bse_api.results_detailed(api, "500209", "131"))
    assert br.calibrate(br.bse_api.results_summary(api, "500209"), {p["end"]: p}) == "million"
    assert br.calibrate({}, {p["end"]: p}) is None


def test_sync_history_and_profile(conn):
    api = FakeBseApi()
    st = br.sync_history(conn, api, "INFY", "500209", "Infosys Ltd", years=2, today=date(2026, 12, 15))
    assert st["unit"] == "million"
    rev = fund.latest(conn, "INFY", "revenue", "Q", limit=8)
    assert len(rev) == 8 and rev[0]["period_end"] == "2026-09-30"
    assert rev[0]["basis"] == "consolidated" and rev[0]["value"] == pytest.approx(49244.0)
    std = conn.execute("SELECT value, known_at FROM fundamentals WHERE symbol='INFY' AND metric='revenue' "
                       "AND basis='standalone' AND period_end='2026-09-30'").fetchone()
    assert std["value"] == pytest.approx(40719.0) and std["known_at"].startswith("2026-11-15")
    fy = fund.latest(conn, "INFY", "eps", "FY", limit=1)
    assert fy[0]["value"] == pytest.approx(70.87)
    lines = conn.execute("SELECT COUNT(*) FROM results_lines WHERE symbol='INFY' AND basis='standalone' "
                         "AND period_end='2026-09-30' AND period_type='Q'").fetchone()[0]
    assert lines >= 15
    # second run asks only for the recent periods again, nothing old
    n_before = len(api.calls)
    br.sync_history(conn, api, "INFY", "500209", "Infosys Ltd", years=2, today=date(2026, 12, 15))
    detailed = [c for c in api.calls[n_before:] if c[0] == "Corp_detailedResult_Transpose_ng"]
    assert {c[1]["Qtr"] for c in detailed} <= {"131", "130", "129", "129.50"}

    br.sync_profile(conn, api, "INFY", "500209")
    prof = conn.execute("SELECT * FROM stock_profile WHERE symbol='INFY'").fetchone()
    assert prof["sector"] == "Information Technology" and prof["mcap_cr"] == pytest.approx(475056.28)
    assert prof["pe"] == pytest.approx(15.58)
    prom = fund.latest(conn, "INFY", "promoter_pct", "Q", limit=2)
    assert [r["value"] for r in prom] == [13.90, 13.82]
    fii = fund.latest(conn, "INFY", "fii_pct", "Q", limit=1)
    assert fii[0]["value"] == pytest.approx(1350 / 4150 * 100)
    peers = conn.execute("SELECT peer_name FROM peers WHERE symbol='INFY' ORDER BY pos").fetchall()
    assert [r[0] for r in peers] == ["INFY", "TCS"]


# ------------------------------------------------------------------ grades

from eqdesk.quant import backtest, grades, inputs  # noqa: E402

import synth  # noqa: E402

TODAY = date(2026, 12, 15)


def test_percentiles_ties_and_direction():
    p = grades.percentiles({"a": 1, "b": 2, "c": 2, "d": 3})
    assert p["a"] == 12.5 and p["b"] == p["c"] == 50.0 and p["d"] == 87.5
    q = grades.percentiles({"a": 1, "b": 3}, higher_better=False)
    assert q["a"] > q["b"]
    assert grades.letter(96) == "A+" and grades.letter(50) == "B-" and grades.letter(1) == "F"


@pytest.fixture
def synth_panel(conn):
    synth.build(conn, TODAY)
    syms = grades.universe_for(conn, ["nifty500"])
    return inputs.Panel(conn, syms), syms


def test_measures_point_in_time(conn, synth_panel):
    p, _ = synth_panel
    m = inputs.measures(p, "FASTGROW", TODAY)
    assert m["revenue_growth"] == pytest.approx(45.0, abs=1.0)
    assert m["pe"] == pytest.approx(45, rel=0.02)
    assert m["opm"] == pytest.approx(20.0)
    # before the Sep-26 quarter was known (deadline 15 Nov), the latest TTM ends Jun-26
    early = inputs.measures(p, "FASTGROW", date(2026, 11, 1))
    assert early["revenue_growth"] == pytest.approx(45.0, abs=1.0)
    assert p.ttm("FASTGROW", "revenue", "standalone", date(2026, 11, 1)) < p.ttm("FASTGROW", "revenue", "standalone", TODAY)
    assert inputs.measures(p, "GOODBANK", TODAY)["nii_growth"] is not None
    assert p.peer_group("GOODBANK", TODAY) == inputs.BANK


def test_grades_rank_the_obvious_leaders(conn, synth_panel):
    p, _ = synth_panel
    res = grades.compute(p, TODAY, live=False, min_peers=8)
    top = lambda f: max((s for s in res if res[s][f]["score"] is not None and res[s][f]["peer_group"] != inputs.BANK),
                        key=lambda s: res[s][f]["score"])
    assert top("growth") == "FASTGROW"
    assert top("valuation") == "CHEAPCO"
    assert top("profitability") == "RICHMARG"
    assert top("momentum") == "ROCKET"
    assert res["LAGGARD"]["composite"]["grade"] in ("D", "D+", "F", "C-")
    assert res["FASTGROW"]["growth"]["peer_group"] == "Information Technology"
    assert res["FASTGROW"]["growth"]["n_peers"] == 12
    # a 2-stock sector is ranked against all non-bank stocks
    assert res["TINYA"]["growth"]["peer_group"] == "All stocks"
    # banks on bank measures, among themselves
    assert res["GOODBANK"]["profitability"]["peer_group"] == inputs.BANK
    assert res["GOODBANK"]["profitability"]["score"] > res["BADBANK"]["profitability"]["score"]
    assert "gnpa_pct" in res["GOODBANK"]["profitability"]["detail"]


def test_grades_run_and_store(conn, cfg):
    synth.build(conn, TODAY)
    out = grades.run(conn, cfg, TODAY)
    assert out["graded"] >= 15
    g = grades.latest_for(conn, "ROCKET")
    assert g["momentum"]["grade"] in ("A+", "A") and g["composite"]["score"] is not None
    as_of, table = grades.latest_table(conn)
    assert as_of == TODAY.isoformat() and "CHEAPCO" in table


def test_backtest_runs_point_in_time(conn):
    synth.build(conn, TODAY)
    syms = grades.universe_for(conn, ["nifty500"])
    r = backtest.run(conn, syms, date(2026, 6, 1), date(2026, 11, 30))
    assert r["counts"] and all(n >= 10 for _, n in r["counts"])
    mom = r["summary"]["momentum"]
    assert mom and mom["months"] >= 4
    # ROCKET's steady climb puts it in the top momentum quintile; the synthetic trends persist
    assert mom["quintile_avg"][4] > mom["quintile_avg"][0]
    md = backtest.to_markdown(r)
    assert "| momentum |" in md and "survivorship" in md


# ------------------------------------------------------------------ whole market from Kite

from datetime import datetime  # noqa: E402

from eqdesk import universe  # noqa: E402
from eqdesk.config import IST  # noqa: E402
from eqdesk.datalayer import prices  # noqa: E402

from conftest import FakeKite  # noqa: E402


def _instruments(conn, rows):
    conn.executemany("INSERT INTO instruments (instrument_token, exchange_token, tradingsymbol, name, exchange, segment, "
                     "instrument_type, expiry, strike, lot_size, tick_size, synced_on) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     [(t, "", s, n, "NSE", seg, "EQ", "", 0, 1, 0.05, "2026-12-15") for t, s, n, seg in rows])
    conn.commit()


def test_nse_equities_filter(conn):
    _instruments(conn, [(1, "GRASIM", "GRASIM INDUSTRIES", "NSE"), (2, "HDFCSILVER", "HDFC SILVER ETF", "NSE"),
                        (3, "TOP100INAV", "ZERODHAAMC - TOP100INAV", "NSE"), (4, "ABC-SM", "ABC SME", "NSE"),
                        (5, "NIFTYBEES", "NIP IND ETF NIFTY BEES", "NSE"), (6, "NAZARA", "NAZARA TECHNOLOGIES", "NSE"),
                        (7, "NIFTY 50", "NIFTY 50", "INDICES")])
    assert [s for s, _, _ in universe.nse_equities(conn)] == ["GRASIM", "NAZARA"]
    assert universe.sync_nse_list(conn) == 2
    assert universe.members(conn, ("nse_all",)) == ["GRASIM", "NAZARA"]


class QuoteKite(FakeKite):
    def __init__(self, today, ts):
        super().__init__(today)
        self.ts = ts
        self.qcalls = []

    def quote(self, keys):
        keys = list(keys)
        self.qcalls.append(keys)
        return {k: {"last_price": 100.0 + i, "last_trade_time": self.ts, "volume": 5000,
                    "ohlc": {"open": 99.0, "high": 102.0, "low": 98.0, "close": 99.5}} for i, k in enumerate(keys)}


def test_quote_candles_batches_and_waits_for_close():
    ts = datetime(2026, 12, 15, 15, 29, 59, tzinfo=IST)
    k = QuoteKite(date(2026, 12, 15), ts)
    syms = [f"S{i}" for i in range(1203)]
    early = prices.quote_candles(k, syms, now=datetime(2026, 12, 15, 14, 0, tzinfo=IST), sleep=lambda s: None)
    assert early == {} and len(k.qcalls) == 3 and max(len(c) for c in k.qcalls) == 500
    late = prices.quote_candles(k, syms, now=datetime(2026, 12, 15, 16, 0, tzinfo=IST), sleep=lambda s: None)
    assert len(late) == 1203 and late["S0"] == {"date": "2026-12-15", "open": 99.0, "high": 102.0, "low": 98.0,
                                                 "close": 100.0, "volume": 5000}


def test_sync_prices_uses_quotes_only_without_a_gap(conn, cfg):
    today = date(2026, 12, 15)
    _instruments(conn, [(11, "AAA", "AAA LTD", "NSE"), (12, "BBB", "BBB LTD", "NSE"), (13, "CCC", "CCC LTD", "NSE"),
                        (99, "NIFTY 50", "NIFTY 50", "INDICES")])
    k = FakeKite(today)
    # index and AAA complete to Fri 11 Dec; BBB stops at Wed 9 Dec (a gap); CCC has no history yet
    for sym, last in (("NIFTY 50", date(2026, 12, 11)), ("AAA", date(2026, 12, 11)), ("BBB", date(2026, 12, 9))):
        prices.store_candles(conn, sym, [{"date": d.isoformat(), "close": 10.0, "volume": 1}
                                         for d in (date(2026, 12, 7) + timedelta(days=i) for i in range(5)) if d <= last])
        conn.execute("INSERT INTO price_sync_state (symbol, instrument_token, first_date, last_date, synced_at) "
                     "VALUES (?,?,?,?,?)", (sym, 1, "2026-12-07", last.isoformat(), "x"))
    conn.commit()
    q = {s: {"date": "2026-12-14", "open": 1, "high": 1, "low": 1, "close": 50.0, "volume": 9} for s in ("AAA", "BBB", "CCC")}
    st = prices.sync_prices(conn, cfg, k, ["AAA", "BBB", "CCC"], quotes=q, max_requests=1, sleep=lambda s: None)
    assert st["from_quotes"] == 1                       # AAA: Mon quote follows Fri, nothing missing
    src = conn.execute("SELECT source, close FROM prices_daily WHERE symbol='AAA' AND date='2026-12-14'").fetchone()
    assert tuple(src) == ("kite_quote", 50.0)
    assert st["requests"] == 1 and st["deferred"] == 1  # BBB fills its gap from history; CCC waits for the next run
    assert conn.execute("SELECT COUNT(*) FROM prices_daily WHERE symbol='CCC'").fetchone()[0] == 0


def test_liquid_list_by_traded_value(conn):
    from datetime import timedelta as td

    _instruments(conn, [(i, f"S{i}", f"S{i} LTD", "NSE") for i in range(1, 7)])
    universe.sync_nse_list(conn)
    start = date(2026, 9, 1)
    for i in range(1, 7):
        rows = []
        for k in range(60):
            d = start + td(days=k)
            rows.append({"date": d.isoformat(), "close": 100.0, "volume": 1000 * i if i != 6 else 10**7})
        prices.store_candles(conn, f"S{i}", rows[: (30 if i == 6 else 60)])   # S6 too few sessions
    conn.commit()
    chosen = universe.build_liquid_list(conn, top=3, sessions=60, list_name="liquid3", min_sessions=40)
    assert chosen == ["S5", "S4", "S3"]
    assert universe.members(conn, ("liquid3",)) == ["S3", "S4", "S5"]
    hist = conn.execute("SELECT COUNT(*) FROM universe_history WHERE list='liquid3' AND to_date IS NULL").fetchone()[0]
    assert hist == 3


def test_balance_sheet_measures(conn, synth_panel):
    p, _ = synth_panel
    m = inputs.measures(p, "LAGGARD", TODAY)
    assert m["debt_equity"] == pytest.approx(2.0)
    r = inputs.measures(p, "RICHMARG", TODAY)
    assert r["roce"] > 30 and r["roe"] == pytest.approx(r["roe_bs"])     # no live BSE ROE: from the balance sheet
    assert r["cash_conversion"] == pytest.approx(100.0) and r["fcf_yield"] > 0
    # TTM cash flow rolls the full year forward by the latest half: H26 + FY26 - H25
    h26 = p.periods("RICHMARG", "cfo", "H", "standalone", TODAY)[0].value
    fy26 = p.periods("RICHMARG", "cfo", "FY", "standalone", TODAY)[0].value
    h25 = p.periods("RICHMARG", "cfo", "H", "standalone", TODAY)[1].value
    assert p.flow_ttm("RICHMARG", "cfo", "standalone", TODAY) == pytest.approx(h26 + fy26 - h25)
    # before the first filing (Mar-25 balance sheet, filed May-25) there is none, and grades still form
    early = date(2025, 4, 30)
    assert inputs.measures(p, "RICHMARG", early).get("roce") is None
    res = grades.compute(p, early, live=False, min_peers=8)
    assert res["RICHMARG"]["profitability"]["score"] is not None


def test_failed_requests_leave_the_stock_for_a_retry(conn):
    from eqdesk import db

    class Flaky(FakeBseApi):
        def get(self, name, **p):
            if name == "Corp_detailedResult_Transpose_ng" and p.get("Qtr") == "131":
                raise ConnectionError("network down")
            return super().get(name, **p)

    st = br.sync_history(conn, Flaky(), "INFY", "500209", "Infosys Ltd", years=1, today=date(2026, 12, 15))
    assert st["problems"]
    assert not db.fetched_since(conn, br.SOURCE, "INFY", "0")          # retried on the next run
    br.sync_history(conn, FakeBseApi(), "INFY", "500209", "Infosys Ltd", years=1, today=date(2026, 12, 15))
    assert db.fetched_since(conn, br.SOURCE, "INFY", "0")
