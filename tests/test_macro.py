"""Outlook data sources: parsers on served shapes, sync into the store, failures as data gaps."""

from __future__ import annotations

import pytest

from eqdesk.datalayer import macro
from eqdesk.sources import globaldata as gd

from macro_fixture import CALENDAR, CBOE_SPX, CBOE_VIX, NSDL, TREASURY, FakeOpener


def test_parsers():
    assert gd.parse_cboe(CBOE_SPX)[-1] == ("2026-12-21", 7349.16)
    assert gd.parse_cboe(CBOE_VIX)[0] == ("2026-12-16", 23.77)            # OHLC file: the close
    with pytest.raises(ValueError):
        gd.parse_cboe("<html>error</html>")
    ty = gd.parse_treasury(TREASURY)
    assert ("2026-12-21", "10Y", 5.02) in ty and ("2026-12-18", "2Y", 4.81) in ty
    rep = gd.parse_nsdl(NSDL)
    assert rep["date"] == "2026-12-22"
    flows = {(s, r): (b, se, n, u) for s, r, b, se, n, u in rep["flows"]}
    assert flows[("Equity", "Stock Exchange")] == (15169.71, 23275.47, -8105.76, -877.69)
    assert flows[("Equity", "Primary market & others")][2] == 8.79          # merged cell: segment from the row above
    assert flows[("Equity", "Sub-total")][2] == -8096.97
    assert flows[("Mutual Funds", "Equity schemes")][2] == 1261.35
    assert flows[("Total", "Total")][2] == -7575.37
    der = {p: v for p, *v in rep["derivatives"]}
    assert der["Index Futures"][4] == 190547.0 and der["Index Options"][0] == 11956008.0
    cal = gd.parse_calendar(CALENDAR)
    assert len(cal) == 4 and cal[0]["impact"] == "High" and cal[0]["forecast"] == "0.2%"
    assert cal[2]["forecast"] is None and len({c["id"] for c in cal}) == 4


def test_sync_all_and_refresh_interval(conn, cfg):
    op = FakeOpener()
    st = macro.sync_all(conn, cfg, opener=op)
    assert st["macro:cboe"] == "ok" and st["macro:treasury"] == "ok" and st["macro:nsdl"] == "ok"
    assert st["macro:calendar"] == "ok" and st["macro:fred"].startswith("skipped")
    assert macro.series(conn, "CBOE:SPX")[-1] == ("2026-12-21", 7349.16)
    assert macro.series(conn, "UST:10Y") == [("2026-12-18", 4.98), ("2026-12-21", 5.02)]
    assert conn.execute("SELECT net_inr FROM fpi_daily WHERE segment='Equity' AND route='Sub-total'").fetchone()[0] == -8096.97
    assert conn.execute("SELECT oi_contracts FROM fpi_derivatives WHERE product='Index Futures'").fetchone()[0] == 190547
    assert conn.execute("SELECT COUNT(*) FROM econ_calendar").fetchone()[0] == 4
    n = len(op.urls)
    macro.sync_global(conn, cfg, opener=op)            # within refresh_hours: no Cboe or current-year Treasury refetch
    assert len(op.urls) == n
    macro.sync_global(conn, cfg, opener=op, force=True)
    assert len(op.urls) > n


def test_fred_with_key_and_failures(conn, cfg):
    cfg.secrets.fred_api_key = "k"
    cfg.settings.setdefault("macro", {})["fred"] = ["DCOILBRENTEU"]
    cfg.settings["macro"]["cboe"] = ["SPX", "OVX"]
    st = macro.sync_global(conn, cfg, opener=FakeOpener(fail=("/OVX_",)))
    assert st["fred"] == "ok" and macro.series(conn, "FRED:DCOILBRENTEU") == [("2026-12-18", 90.01), ("2026-12-21", 90.61)]
    assert st["cboe"].startswith("failed") and "OVX" in st["cboe"]
    assert macro.series(conn, "CBOE:SPX")                                     # the rest still stored
    assert macro.sync_fpi(conn, FakeOpener(fail=("nsdl",))).startswith("failed")


def test_doctor_checks_outlook_sources(cfg):
    from eqdesk import doctor

    res = {r.name: r for r in doctor.Doctor(cfg, opener=FakeOpener()).run()}
    assert res["outlook: NSDL FPI report"].status == "PASS" and "-8,097" in res["outlook: NSDL FPI report"].detail
    assert res["outlook: US Treasury yields"].status == "PASS" and "5.02%" in res["outlook: US Treasury yields"].detail
    assert res["outlook: world economic calendar"].status == "PASS"
    assert res["outlook: Cboe daily files"].status in ("PASS", "WARN")
    assert res["calendar: NSE holidays for the coming year"].status in ("PASS", "WARN")
    broken = {r.name: r for r in doctor.Doctor(cfg, opener=FakeOpener(fail=("nsdl",))).run()}
    assert broken["outlook: NSDL FPI report"].status == "FAIL"
