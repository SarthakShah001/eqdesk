"""Balance sheet and cash flow from BSE's integrated XBRL filings."""

from __future__ import annotations

import pytest

from eqdesk.datalayer import bse_xbrl as bx
from eqdesk.datalayer import fundamentals as fund

from bse_fixture import HDFC_XBRL_FY26, INFY_XBRL_FY26, INTEGRATED, FakeBseApi


def _one(conn, sym, metric, ptype, end):
    return conn.execute("SELECT value, known_at FROM fundamentals WHERE symbol=? AND metric=? AND period_type=? "
                        "AND period_end=?", (sym, metric, ptype, end)).fetchone()


def test_parse_inline_xbrl():
    f = bx.parse(INFY_XBRL_FY26)
    assert f[("Assets", "BS", "2026-03-31")] == pytest.approx(158200.0)       # scale 7 = crore
    assert f[("Assets", "BS", "2025-03-31")] == pytest.approx(148000.0)
    assert f[("CashFlowsFromUsedInOperatingActivities", "FY", "2026-03-31")] == pytest.approx(35700.0)
    assert f[("CashFlowsFromUsedInInvestingActivities", "FY", "2026-03-31")] == pytest.approx(-5240.0)  # (..)
    assert f[("CashFlowsFromUsedInFinancingActivities", "FY", "2026-03-31")] == pytest.approx(-27000.0)  # sign
    assert f[("BorrowingsCurrent", "BS", "2026-03-31")] == 0.0                                         # "-"
    assert all(v != 99999.0 for v in f.values())                     # the segment (dimension) fact is ignored


def test_rows_derive_debt_capex_and_bank_equity():
    own, prior = bx.split_current(bx.parse(INFY_XBRL_FY26))
    assert {k[2] for k in own} == {"2026-03-31"} and "2025-03-31" in {k[2] for k in prior}
    rows = {(r.metric, r.period_type): r.value for r in bx.rows_from_facts("INFY", "consolidated", own, "x")}
    assert rows[("total_debt", "BS")] == 0.0
    assert rows[("capex", "FY")] == pytest.approx(2200.0)
    assert rows[("dividends_paid", "FY")] == pytest.approx(-17800.0)
    bank = {r.metric: r.value for r in bx.rows_from_facts("HDFCBANK", "standalone", bx.parse(HDFC_XBRL_FY26), "x")}
    assert bank["total_equity"] == pytest.approx(765 + 503200)
    assert bank["total_debt"] == pytest.approx(545000) and bank["deposits"] == pytest.approx(2714000)


def test_wanted_filings_picks_half_and_full_year_consolidated():
    got = bx.wanted_filings(INTEGRATED["500209"])
    assert [u for _, u, _ in got] == ["/XBRLFILES/a/INFY_H27.html", "/XBRLFILES/a/INFY_FY26.html"]
    assert got[1][2] == "2026-04-17T16:30:00+05:30"
    hd = bx.wanted_filings(INTEGRATED["500180"])
    assert hd == [("standalone", "/XBRLFILES/a/HDFC_FY26.html", "2026-04-21T10:00:00+05:30")]  # revision time


def test_sync_point_in_time_and_no_refetch(conn):
    api = FakeBseApi()
    st = bx.sync_stock(conn, api, "INFY", "500209")
    assert st["files"] == 2
    # the original March figure keeps its own value and date; the half-year file's restatement does not replace it
    r = _one(conn, "INFY", "total_assets", "BS", "2026-03-31")
    assert r["value"] == pytest.approx(158200.0) and r["known_at"] == "2026-04-17T16:30:00+05:30"
    # comparatives fill earlier periods, dated by the file that first showed them
    r = _one(conn, "INFY", "total_assets", "BS", "2025-03-31")
    assert r["value"] == pytest.approx(148000.0) and r["known_at"].startswith("2026-04-17")
    r = _one(conn, "INFY", "cfo", "H", "2025-09-30")
    assert r["value"] == pytest.approx(16800.0) and r["known_at"].startswith("2026-10-16")
    assert fund.latest(conn, "INFY", "total_assets", "BS", limit=1)[0]["value"] == pytest.approx(163480.0)
    files_before = len([c for c in api.calls if c[0] == "file"])
    assert bx.sync_stock(conn, api, "INFY", "500209")["skipped"] == 2
    assert len([c for c in api.calls if c[0] == "file"]) == files_before


def test_sync_all_reads_list_once_a_week(conn):
    api = FakeBseApi()
    out = bx.sync_all(conn, api, {"INFY": "500209", "HDFCBANK": "500180"}, progress=lambda m: None)
    assert out["stocks"] == 2 and out["files"] == 3 and not out["failed"]
    n = len(api.calls)
    assert bx.sync_all(conn, api, {"INFY": "500209", "HDFCBANK": "500180"})["stocks"] == 0
    assert len(api.calls) == n
