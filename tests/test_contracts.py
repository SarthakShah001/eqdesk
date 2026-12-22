"""Parsers against real responses captured from each source (tests/fixtures/live). A format change upstream
shows up here when the fixtures are refreshed, instead of as a silent gap in the brief."""

from __future__ import annotations

from pathlib import Path

from eqdesk.sources import globaldata as gd

LIVE = Path(__file__).parent / "fixtures" / "live"


def _t(name: str) -> str:
    return (LIVE / name).read_text(encoding="utf-8")


def test_nsdl_real_page():
    rep = gd.parse_nsdl(_t("nsdl_tables.html"))
    assert rep["date"] == "2026-12-22"
    f = {(s, r): (b, se, n, u) for s, r, b, se, n, u in rep["flows"]}
    assert f[("Equity", "Sub-total")][2] == -8096.97
    assert f[("Debt-VRR", "Primary market & others")][2] == -272.39
    assert f[("Mutual Funds", "Equity schemes")][2] == 1261.35
    assert f[("AIFs", "Sub-total")][2] == 0.0
    assert f[("Total", "Total")] == (17028.17, 24603.54, -7575.37, -820.25)
    d = {p: v for p, *v in rep["derivatives"]}
    assert set(d) >= {"Index Futures", "Index Options", "Stock Futures", "Commodity Options"}
    assert d["Index Futures"][4] == 190547.0 and d["Commodity Options"][5] == 10171.28


def test_treasury_real_csv():
    rows = gd.parse_treasury(_t("treasury_2026.csv"))
    got = {(d, t): v for d, t, v in rows}
    assert got[("2026-12-21", "10Y")] == 5.02 and got[("2026-11-20", "2Y")] == 4.63 and got[("2026-12-15", "3M")] == 4.39


def test_cboe_real_csv():
    rows = gd.parse_cboe(_t("cboe_vix.csv"))
    assert rows[1] == ("2026-11-20", 35.89) and rows[-1] == ("2026-12-21", 17.0)


def test_calendar_real_feed():
    ev = gd.parse_calendar(_t("ff_calendar.json"))
    pce = next(e for e in ev if e["title"] == "Core PCE Price Index m/m")
    assert pce["at"] == "2026-12-23T08:30:00-05:00" and pce["impact"] == "High" and pce["forecast"] == "0.2%"
    assert next(e for e in ev if e["title"] == "BOJ Gov Ueda Speaks")["forecast"] is None
