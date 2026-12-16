"""Event study: abnormal returns around filings."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from eqdesk import universe
from eqdesk.datalayer import fundamentals as fund
from eqdesk.datalayer import prices
from eqdesk.desk import filings as fil
from eqdesk.quant import events as ev


def _days(n, start=date(2026, 2, 2)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _filing(fid, sym, when, headline):
    return {"id": fid, "source": "bse", "bse_code": "1", "symbol": sym, "company": sym, "published_at": when,
            "headline": headline, "subject": headline, "category": None, "subcategory": None, "body": None,
            "url": None, "attachment_url": None, "critical": 0, "raw_json": None}


@pytest.fixture
def market(conn):
    days = _days(110)
    jump = days[60]
    prices.store_candles(conn, "NIFTY 500", [{"date": d.isoformat(), "close": 100.0, "volume": 1} for d in days])
    prices.store_candles(conn, "ACME", [{"date": d.isoformat(), "close": 110.0 if d >= jump else 100.0,
                                         "volume": 5000 if d == jump else 1000} for d in days])
    universe.upsert_security(conn, "ACME", name="ACME LTD")
    fund.store_rows(conn, [fund.FundamentalRow("ACME", e, "Q", "standalone", "net_profit", v, "inr_cr", "bse_results", "x")
                           for e, v in (("2025-03-31", 10.0), ("2025-06-30", 10.0), ("2025-09-30", 10.0),
                                        ("2025-12-31", 10.0), ("2026-03-31", 15.0))])
    fil.store_filings(conn, [
        _filing("bse:a", "ACME", f"{jump.isoformat()}T10:00:00+05:30", "Financial results for the quarter ended March"),
        _filing("bse:b", "ACME", f"{days[59].isoformat()}T18:00:00+05:30", "Credit rating reaffirmed"),
        _filing("bse:c", "ACME", f"{jump.isoformat()}T16:10:00+05:30", "Closure of trading window"),
    ], None)
    fil.tag_with_rules(conn)
    return days


def test_reactions_by_timing(conn, market):
    days = market
    st = ev.compute(conn, progress=lambda m: None)
    assert st["filings"] == 3
    r = {x["filing_id"]: x for x in conn.execute("SELECT * FROM filing_reactions")}
    a, b, c = r["bse:a"], r["bse:b"], r["bse:c"]
    # during market hours: reacts the same day, against the previous close
    assert a["event_date"] == days[60].isoformat() and a["ref_date"] == days[59].isoformat()
    assert a["ar_0"] == pytest.approx(10.0) and a["car_20"] == pytest.approx(10.0) and a["pre_5"] == pytest.approx(0.0)
    assert a["vol_ratio"] == pytest.approx(5.0)
    assert a["tag"] == "results" and a["profit_growth"] == pytest.approx(50.0)     # Mar-26 15 vs Mar-25 10
    # after the close: the next session reacts
    assert b["event_date"] == days[60].isoformat() and b["ar_0"] == pytest.approx(10.0)
    assert c["event_date"] == days[61].isoformat() and c["ar_0"] == pytest.approx(0.0)
    assert c["car_60"] is None                                                   # window not complete yet


def test_summary_and_report(conn, market):
    ev.compute(conn, progress=lambda m: None)
    s = {d["tag"]: d for d in ev.summary(conn, min_n=1)}
    assert s["results"]["ar_0"]["mean"] == pytest.approx(10.0)
    assert s["routine_compliance"]["ar_0"]["mean"] == pytest.approx(0.0)
    md = ev.to_markdown(list(s.values()), [], None)
    assert "| results |" in md and "routine compliance" in md


def test_growth_lookup():
    p = {"2025-12-31": 8.0, "2026-03-31": 12.0, "2025-03-31": 10.0}
    assert ev._growth_for(p, "2026-05-10T10:00:00+05:30") == pytest.approx(20.0)
    assert ev._growth_for(p, "2026-09-10T10:00:00+05:30") is None          # no quarter within 90 days
