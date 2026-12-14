from __future__ import annotations

from datetime import date, timedelta

import pytest

from eqdesk import db, doctor
from eqdesk.datalayer import actions, adjust, prices
from eqdesk.sources import kite as kite_src

from conftest import FakeBSE, FakeKite


# ---------------------------------------------------------------- split / bonus adjustment


def _action(conn, sym, ex, purpose):
    actions.store_actions(conn, actions.rows_to_actions(
        [{"scrip_code": abs(hash(sym)) % 900000 + 100000, "Ex_date": ex, "Purpose": purpose, "exdate": ex.replace("-", "")}], sym))


def test_factors():
    assert adjust.factor_for({"kind": "split", "ratio_from": 10.0, "ratio_to": 2.0}) == pytest.approx(0.2)
    assert adjust.factor_for({"kind": "bonus", "ratio_from": 1.0, "ratio_to": 1.0}) == pytest.approx(0.5)
    assert adjust.factor_for({"kind": "bonus", "ratio_from": 1.0, "ratio_to": 2.0}) == pytest.approx(2 / 3)
    assert adjust.factor_for({"kind": "dividend", "ratio_from": None, "ratio_to": None}) is None


@pytest.mark.parametrize("observed,expected", [
    (0.205, "applied"), (0.98, "already_adjusted"), (0.6, "unclear"), (None, "no_data")])
def test_classify(observed, expected):
    assert adjust.classify(observed, 0.2) == expected


def test_raw_split_is_adjusted_and_adjusted_one_left_alone(conn):
    # RAW: unadjusted 1:1 bonus (price halves). ADJ: source already adjusted (no jump).
    for d, raw, adj in [("2026-03-02", 1000, 500), ("2026-03-03", 1010, 505), ("2026-03-04", 506, 506), ("2026-03-05", 510, 510)]:
        prices.store_candles(conn, "RAW", [{"date": d, "close": raw}])
        prices.store_candles(conn, "ADJ", [{"date": d, "close": adj}])
    _action(conn, "RAW", "2026-03-04", "Bonus issue 1:1")
    _action(conn, "ADJ", "2026-03-04", "Bonus issue 1:1")
    assert adjust.check_all(conn) == {"applied": 1, "already_adjusted": 1}
    raw = dict(adjust.adjusted_closes(conn, "RAW"))
    assert raw["2026-03-03"] == pytest.approx(505) and raw["2026-03-05"] == 510
    assert dict(adjust.adjusted_closes(conn, "ADJ")) == dict(prices.closes(conn, "ADJ"))


# ---------------------------------------------------------------- doctor


class BrokenBSE(FakeBSE):
    def actions(self, **kw):
        raise ConnectionError("503: Service Unavailable")


def test_doctor_reports_without_crashing(cfg, conn, today):
    kite_src.save_session(cfg, "SECRETTOKEN123", "AB1234")
    cfg.secrets.kite_api_key = cfg.secrets.kite_api_secret = "set"
    kite = FakeKite(today)
    kite_src.sync_instruments(conn, kite, ("NSE", "BSE", "NFO"))
    d = doctor.Doctor(cfg, kite=kite, bse=BrokenBSE(today), http_head=lambda url: 200)
    doctor.time.sleep = lambda s: None
    res = {r.name: r for r in d.run()}
    assert res["kite: session"].status == "PASS"
    assert res["kite: instruments"].status == "PASS"
    # the fake only lists HDFCBANK and ICICIBANK on BSE: partial match is a WARN, not a crash
    assert res["kite: BSE exchange_token is the BSE scrip code"].status == "WARN"
    assert "kite=500180 bse=500180" in res["kite: BSE exchange_token is the BSE scrip code"].detail
    assert res["kite: option depth (needs market hours)"].status == "PASS"
    assert res["bse: announcements"].status == "PASS"
    assert res["bse: attachment link opens"].status == "PASS"
    assert res["bse: corporate action history"].status == "FAIL" and "503" in res["bse: corporate action history"].detail
    assert res["fred: release dates"].status == "SKIP"
    text = doctor.report(list(res.values()))
    assert "SECRETTOKEN123" not in text and "AB1234" not in text  # no token, user id masked
    assert "| kite: holdings | PASS | 1 holdings" in text


def test_doctor_without_kite_skips_kite_checks(cfg):
    res = {r.name: r for r in doctor.Doctor(cfg, kite=None, bse=None).run()}
    assert res["config: Kite keys in .env"].status == "FAIL"
    assert res["kite: quote".replace("quote", "index quote")].status == "SKIP"
    assert res["bse: announcements"].status == "SKIP"


# ---------------------------------------------------------------- metrics and pages

from eqdesk import metrics, universe
from eqdesk.datalayer import fundamentals as fund
from eqdesk.pages import chart, stock


def _daily(conn, sym, start: date, end: date, f):
    rows, d = [], start
    while d <= end:
        if d.weekday() < 5:
            rows.append({"date": d.isoformat(), "close": f(d)})
        d += timedelta(days=1)
    prices.store_candles(conn, sym, rows)


def test_returns_and_annualisation(conn):
    end = date(2026, 12, 11)
    # doubles over exactly 3 years -> ~26% a year
    _daily(conn, "X", end - timedelta(days=365 * 3), end,
           lambda d: 100 * 2 ** ((d - (end - timedelta(days=365 * 3))).days / (365 * 3)))
    r = metrics.returns(prices.closes(conn, "X"))
    assert r["3Y"] == pytest.approx((2 ** (1 / 3) - 1) * 100, abs=0.3)
    assert r["5Y"] is None
    assert r["1Y"] == pytest.approx((2 ** (1 / 3) - 1) * 100, abs=1.0)


def test_eps_ttm_needs_four_consecutive_quarters(conn):
    fund.ensure_ranks(conn)
    R = fund.FundamentalRow
    rows = [R("X", pe, "Q", "unknown", "eps", 2.0, "inr", "bse_snapshot", "2026-01-01T00:00:00+05:30")
            for pe in ("2025-12-31", "2025-09-30", "2025-06-30")]
    rows.append(R("X", "2025-03-31", "FY", "unknown", "eps", 7.0, "inr", "bse_snapshot", "2025-05-01T00:00:00+05:30"))
    fund.store_rows(conn, rows)
    assert metrics.eps_ttm(conn, "X") == (7.0, "fy 2025-03")
    fund.store_rows(conn, [R("X", "2025-03-31", "Q", "unknown", "eps", 1.5, "inr", "bse_snapshot", "2025-05-01T00:00:00+05:30")])
    assert metrics.eps_ttm(conn, "X") == (7.5, "ttm")
    # point in time: on 1 Dec 2025 the Dec quarter wasn't known, and Q4 FY25 -> Q1 FY24 gap breaks the run
    assert metrics.eps_ttm(conn, "X", date(2025, 6, 1)) == (7.0, "fy 2025-03")


def test_dividends_grouped_by_indian_financial_year(conn):
    actions.store_actions(conn, actions.rows_to_actions([
        {"scrip_code": 5, "Ex_date": "10 Mar 2025", "Purpose": "Interim Dividend - Rs. - 2.0000", "exdate": "20250310"},
        {"scrip_code": 5, "Ex_date": "10 Jul 2025", "Purpose": "Final Dividend - Rs. - 3.0000", "exdate": "20250710"},
        {"scrip_code": 5, "Ex_date": "10 Jan 2026", "Purpose": "Interim Dividend - Rs. - 1.0000", "exdate": "20260110"},
    ], "X"))
    assert metrics.dividends_by_fy(conn, "X") == [("FY24-25", 2.0), ("FY25-26", 4.0)]


def test_chart_svg_is_well_formed():
    from xml.etree import ElementTree as ET

    s = [(f"2026-01-{d:02d}", 100 + d) for d in range(1, 29)]
    svg = chart.price_chart(s, s[5:], "X: test")
    root = ET.fromstring(svg)
    assert root.tag.endswith("svg") and "Close (split-adjusted)" in svg and "200-day average" in svg
    assert chart.price_chart(s[:1], None, "x") == ""


def test_stock_page_end_to_end(conn, cfg):
    today = date(2026, 12, 11)
    _daily(conn, "AAA", date(2024, 1, 1), today, lambda d: 100 + (d - date(2024, 1, 1)).days * 0.1)
    _daily(conn, "NIFTY 50", date(2024, 1, 1), today, lambda d: 20000.0)
    universe.upsert_security(conn, "AAA", name="AAA LTD.", sector="IT", bse_code="511111")
    universe.set_members(conn, "watchlist", ["AAA"])
    fund.ensure_ranks(conn)
    R = fund.FundamentalRow
    fund.store_rows(conn, [R("AAA", pe, "Q", "unknown", m, v, fund.METRICS[m], "bse_snapshot", "2026-11-01T00:00:00+05:30")
                           for pe in ("2026-09-30", "2026-06-30", "2026-03-31", "2025-12-31")
                           for m, v in (("eps", 2.0), ("revenue", 500.0), ("net_profit", 80.0))])
    md, svg = stock.build(conn, cfg, "AAA", today=today)
    assert md.startswith("# AAA LTD. (AAA)")
    assert "Sector: IT" in md and "In: watchlist" in md
    assert "![AAA price chart](AAA.svg)" in md and svg.startswith("<svg")
    close = prices.close_on_or_before(conn, "AAA", today)[1]
    assert f"**P/E {close / 8.0:.1f}**" in md and "trailing four quarters" in md
    assert "| Sep 26 | 500 | 80 | 2.00 |" in md
    path = stock.write(cfg, "AAA", md, svg)
    assert path.exists() and (path.parent / "AAA.svg").exists()
    idx = stock.write_index(cfg, conn, ["AAA"])
    assert "[AAA](AAA.md)" in idx.read_text()


def test_stock_page_with_no_data_is_helpful(conn, cfg):
    universe.upsert_security(conn, "EMPTY")
    md, svg = stock.build(conn, cfg, "EMPTY")
    assert svg == "" and "eqdesk sync prices" in md and "eqdesk sync fundamentals" in md
