"""Whole-market announcements, continuous futures series."""

from __future__ import annotations

from datetime import timedelta

from eqdesk import universe
from eqdesk.datalayer import futures
from eqdesk.desk import filings as fil
from eqdesk.sources import kite as kite_src

from conftest import FakeBSE, FakeKite


def test_market_announcements_backfill_resumes(conn, today):
    bse = FakeBSE(today)
    universe.upsert_security(conn, "HDFCBANK", bse_code="500180")
    universe.upsert_security(conn, "ICICIBANK", bse_code="532174")
    st = fil.sync_market(conn, bse, today - timedelta(days=9), today, sleep=lambda s: None, progress=lambda m: None)
    assert st["days"] == 10 and not st["failed"]
    rows = conn.execute("SELECT id, symbol, bse_code, raw_json FROM filings").fetchall()
    assert len(rows) == 5                                     # ids dedupe across days
    by = {r["id"]: r for r in rows}
    assert by["bse:a1"]["symbol"] == "HDFCBANK" and by["bse:b1"]["symbol"] == "ICICIBANK"
    assert by["bse:z9"]["symbol"] is None and by["bse:z9"]["bse_code"] == "999999"   # BSE-only company kept
    assert all(r["raw_json"] is None for r in rows)
    assert conn.execute("SELECT COUNT(*) FROM filing_tags").fetchone()[0] == 5
    assert max(p for p, _ in bse.market_calls) == 3          # 5 rows, 2 a page
    # a rerun asks again only for the last 3 days (late filings)
    bse.market_calls.clear()
    fil.sync_market(conn, bse, today - timedelta(days=9), today, sleep=lambda s: None, progress=lambda m: None)
    assert len({d for _, d in bse.market_calls}) == 3


def test_continuous_futures_series(conn, cfg, today):
    kite = FakeKite(today)
    kite_src.sync_instruments(conn, kite, ("NSE", "MCX"))
    cfg.settings.setdefault("futures", {})["continuous"] = [{"exchange": "MCX", "name": "GOLD"},
                                                        {"exchange": "MCX", "name": "PLATINUM"}]
    cfg.settings["futures"]["history_start"] = (today - timedelta(days=30)).isoformat()
    st = futures.sync_continuous(conn, cfg, kite, sleep=lambda s: None)
    assert st["series"] == 1 and "MCX:PLATINUM" in st["problems"]
    assert kite.continuous_calls == [53505799]
    n = conn.execute("SELECT COUNT(*) FROM prices_daily WHERE symbol='MCX:GOLD' AND source='kite_cont'").fetchone()[0]
    assert n >= 15
    kite.continuous_calls.clear()
    futures.sync_continuous(conn, cfg, kite, sleep=lambda s: None)       # up to date: at most today again
    assert len(kite.continuous_calls) <= 1
