from __future__ import annotations

from datetime import date, timedelta

import pytest

from eqdesk import cli, db, universe
from eqdesk.config import now_ist
from eqdesk.datalayer import actions, fundamentals as fund, outcomes, prices, universe_import
from eqdesk.desk import calendar as cal
from eqdesk.desk import filings as fil
from eqdesk.sources import bse as bse_src, kite as kite_src

from conftest import FakeBSE, FakeKite


# ---------------------------------------------------------------- universe snapshots


def _csv(path, symbols):
    lines = ["Company Name,Industry,Symbol,Series,ISIN Code"]
    lines += [f"{s} Ltd.,Financial Services,{s},EQ,INE{i:06d}01" for i, s in enumerate(symbols)]
    path.write_text("\n".join(lines) + "\n")
    return path


def test_index_import_keeps_history(conn, tmp_path):
    f1 = _csv(tmp_path / "a.csv", ["AAA", "BBB", "CCC"])
    f2 = _csv(tmp_path / "b.csv", ["AAA", "CCC", "DDD"])
    r1 = universe_import.import_constituents(conn, "nifty500", f1, date(2026, 3, 31))
    r2 = universe_import.import_constituents(conn, "nifty500", f2, date(2026, 9, 30))
    assert r1 == {"members": 3, "added": 3, "removed": 0}
    assert r2 == {"members": 3, "added": 1, "removed": 1}
    assert universe.members(conn, ("nifty500",)) == ["AAA", "CCC", "DDD"]
    assert universe_import.members_on(conn, "nifty500", date(2026, 6, 1)) == ["AAA", "BBB", "CCC"]  # BBB still in then
    assert universe_import.members_on(conn, "nifty500", date(2026, 10, 1)) == ["AAA", "CCC", "DDD"]
    row = conn.execute("SELECT sector, isin FROM securities WHERE symbol='BBB'").fetchone()
    assert row["sector"] == "Financial Services" and row["isin"].startswith("INE")


def test_index_import_rejects_wrong_file(conn, tmp_path):
    bad = tmp_path / "bad.csv"
    bad.write_text("Name,Price\nX,1\n")
    with pytest.raises(ValueError, match="Symbol"):
        universe_import.import_constituents(conn, "nifty500", bad, date(2026, 1, 1))


# ---------------------------------------------------------------- prices


def test_price_backfill_chunks_then_increments(conn, cfg, today):
    kite = FakeKite(today)
    kite_src.sync_instruments(conn, kite, ("NSE", "BSE", "NFO"))
    cfg.settings["prices"]["history_start"] = "2015-01-01"
    stats = prices.sync_prices(conn, cfg, kite, ["HDFCBANK", "NIFTY 50", "NOPE"], sleep=lambda s: None)
    days = (today - date(2015, 1, 1)).days + 1
    per_symbol = -(-days // prices.MAX_DAYS_PER_REQUEST)
    assert stats["requests"] == 2 * per_symbol
    assert "NOPE" in stats["problems"]
    n = conn.execute("SELECT COUNT(*) FROM prices_daily WHERE symbol='NIFTY 50'").fetchone()[0]
    assert n > 2000
    # second run: nothing new to fetch until tomorrow
    kite.history_calls.clear()
    stats = prices.sync_prices(conn, cfg, kite, ["HDFCBANK", "NIFTY 50"], sleep=lambda s: None)
    assert stats["requests"] == 0 and kite.history_calls == []
    # drop the last week: the next run asks only for those days
    cutoff = (today - timedelta(days=7)).isoformat()
    conn.execute("DELETE FROM prices_daily WHERE symbol='HDFCBANK' AND date>?", (cutoff,))
    conn.execute("UPDATE price_sync_state SET last_date=? WHERE symbol='HDFCBANK'", (cutoff,))
    prices.sync_prices(conn, cfg, kite, ["HDFCBANK"], sleep=lambda s: None)
    assert kite.history_calls[0][1] == date.fromisoformat(cutoff) + timedelta(days=1)


def test_close_lookups(conn):
    prices.store_candles(conn, "X", [{"date": "2026-01-05", "close": 100.0}, {"date": "2026-01-06", "close": 102.0}])
    assert prices.close_on_or_before(conn, "X", date(2026, 1, 6)) == ("2026-01-06", 102.0)
    assert prices.close_on_or_before(conn, "X", date(2026, 1, 6), strict=True) == ("2026-01-05", 100.0)
    assert prices.close_on_or_after(conn, "X", date(2026, 1, 4)) == ("2026-01-05", 100.0)


# ---------------------------------------------------------------- corporate actions


@pytest.mark.parametrize("text,expected", [
    ("Interim Dividend - Rs. - 18.0000", {"kind": "dividend", "amount": 18.0}),
    ("Final Dividend - Re. - 0.5000", {"kind": "dividend", "amount": 0.5}),
    ("Stock  Split From Rs.10/- to Rs.2/-", {"kind": "split", "ratio_from": 10.0, "ratio_to": 2.0}),
    ("Stock Split From Rs.2/- to Re.1/-", {"kind": "split", "ratio_from": 2.0, "ratio_to": 1.0}),
    ("Bonus issue 1:1", {"kind": "bonus", "ratio_from": 1.0, "ratio_to": 1.0}),
    ("Buy Back of Shares", {"kind": "buyback"}),
    ("Right Issue of Equity Shares 1:5", {"kind": "rights", "ratio_from": 1.0, "ratio_to": 5.0}),
    ("Amalgamation", {"kind": "other"}),
])
def test_parse_purpose(text, expected):
    got = actions.parse_purpose(text)
    for k, v in expected.items():
        assert got[k] == v


def test_action_sync_respects_refresh_interval(conn, today):
    bse = FakeBSE(today)
    calls = []
    real = bse.actions

    def counting(**kw):
        calls.append(kw.get("scripcode"))
        return real(**kw)

    bse.actions = counting
    stats = actions.sync_actions(conn, bse, {"HDFCBANK": "500180", "X": None}, date(2010, 1, 1), today, sleep=lambda s: None)
    assert stats["actions"] == 2 and calls == ["500180"]
    split = conn.execute("SELECT * FROM corporate_actions WHERE kind='split'").fetchone()
    assert (split["ratio_from"], split["ratio_to"], split["symbol"]) == (2.0, 1.0, "HDFCBANK")
    stats = actions.sync_actions(conn, bse, {"HDFCBANK": "500180"}, date(2010, 1, 1), today, sleep=lambda s: None)
    assert stats["skipped"] == 1 and len(calls) == 1
    assert [r["amount"] for r in actions.dividends(conn, "HDFCBANK")] == [15.0]


# ---------------------------------------------------------------- fundamentals


def test_parse_period():
    assert fund.parse_period("Dec-25") == ("2025-12-31", "Q")
    assert fund.parse_period("Feb-24") == ("2024-02-29", "Q")
    assert fund.parse_period("FY24-25") == ("2025-03-31", "FY")
    assert fund.parse_period("junk") is None


def test_bse_snapshot_source_parses_and_skips_unknown_titles(conn, today):
    src = fund.BseSnapshotSource(FakeBSE(today))
    rows = src.fetch("HDFCBANK", "500180")
    metrics = {(r.metric, r.period_end, r.period_type): r.value for r in rows}
    assert metrics[("revenue", "2026-09-30", "Q")] == 2883.0
    assert metrics[("net_profit", "2026-03-31", "FY")] == 1960.0
    assert metrics[("opm_pct", "2026-03-31", "FY")] is None          # "--"
    assert not any(r.metric == "pe" for r in rows)                    # market-derived; we compute our own
    assert src.fetch("X", None) == []
    assert src.parse("X", {"currency_unit": "in M.", "results_in_crores": {"fields": ["t", "Dec-25"], "data": [["Revenue", "1"]]}}) == []


def test_source_ranking_and_point_in_time(conn):
    fund.ensure_ranks(conn)
    R = fund.FundamentalRow
    fund.store_rows(conn, [
        R("AAA", "2026-06-30", "Q", "unknown", "revenue", 100.0, "inr_cr", "bse_snapshot", "2026-08-20T10:00:00+05:30"),
        R("AAA", "2026-06-30", "Q", "consolidated", "revenue", 101.0, "inr_cr", "manual_csv", "2026-08-10T18:00:00+05:30"),
        R("AAA", "2026-09-30", "Q", "unknown", "revenue", 120.0, "inr_cr", "bse_snapshot", "2026-11-05T10:00:00+05:30"),
    ])
    latest = fund.latest(conn, "AAA", "revenue")
    assert [(r["period_end"], r["value"], r["source"]) for r in latest] == [
        ("2026-09-30", 120.0, "bse_snapshot"), ("2026-06-30", 101.0, "manual_csv")]
    # as known on 1 Nov, the September quarter wasn't public yet
    assert [r["period_end"] for r in fund.latest(conn, "AAA", "revenue", as_of=date(2026, 11, 1))] == ["2026-06-30"]
    # a re-fetch never moves known_at later
    fund.store_rows(conn, [R("AAA", "2026-09-30", "Q", "unknown", "revenue", 120.0, "inr_cr", "bse_snapshot",
                             "2026-12-01T10:00:00+05:30")])
    assert fund.latest(conn, "AAA", "revenue")[0]["known_at"].startswith("2026-11-05")
    with pytest.raises(ValueError, match="unknown metric"):
        fund.store_rows(conn, [R("AAA", "2026-09-30", "Q", "unknown", "pe", 1.0, "ratio", "x", "2026-01-01")])


def test_known_at_tightened_to_results_filing(conn, today):
    fil.store_filings(conn, [bse_src.normalise_announcement({
        "NEWSID": "r1", "SCRIP_CD": 500180, "DissemDT": "2026-10-18T17:05:00.00", "HEADLINE": "Financial results for the quarter ended September 30",
        "SUBCATNAME": "Financial Results", "CRITICALNEWS": 0, "SLONGNAME": "HDFC BANK LTD."})], "HDFCBANK")
    fil.tag_with_rules(conn)
    fund.store_rows(conn, [fund.FundamentalRow("HDFCBANK", "2026-09-30", "Q", "unknown", "revenue", 1.0, "inr_cr",
                                               "bse_snapshot", "2026-12-14T20:00:00+05:30")])
    assert fund.tighten_known_at(conn) == 1
    assert fund.latest(conn, "HDFCBANK", "revenue")[0]["known_at"] == "2026-10-18T17:05:00+05:30"


def test_csv_import_validates(conn, tmp_path):
    good = tmp_path / "f.csv"
    good.write_text("symbol,period_end,period_type,basis,metric,value,known_at\n"
                    "infy,2026-09-30,Q,consolidated,revenue,\"44,490\",2026-10-16T16:30:00+05:30\n"
                    "INFY,2026-09-30,Q,consolidated,gnpa_pct,--,\n")
    assert fund.import_csv(conn, good) == 2
    r = fund.latest(conn, "INFY", "revenue")[0]
    assert r["value"] == 44490.0 and r["source"] == "manual_csv"
    bad = tmp_path / "bad.csv"
    bad.write_text("symbol,period_end,period_type,basis,metric,value\nINFY,2026-09-30,Q,x,ebitda_margin,1\n")
    with pytest.raises(ValueError, match="unknown metric"):
        fund.import_csv(conn, bad)


# ---------------------------------------------------------------- outcomes


def test_outcome_for_before_and_after_close_events(conn, cfg):
    for d, c in [("2026-11-30", 100.0), ("2026-12-01", 101.0), ("2026-12-02", 98.0), ("2026-12-08", 103.0)]:
        prices.store_candles(conn, "NIFTY 50", [{"date": d, "close": c}])
    cal.upsert_events(conn, [
        {"id": "e-am", "event_date": "2026-12-01", "event_time": "10:00", "kind": "rbi_policy", "title": "RBI", "source": "t"},
        {"id": "e-pm", "event_date": "2026-12-01", "event_time": "16:00", "kind": "cpi_in", "title": "CPI", "source": "t"},
    ])
    for eid, captured in (("e-am", "2026-11-30T15:00:00+05:30"), ("e-pm", "2026-12-01T15:00:00+05:30")):
        conn.execute(
            """INSERT INTO implied_moves (captured_at, underlying, event_id, event_kind, event_date, expiry, spot, strike,
                 ce_symbol, pe_symbol, ce_price, pe_price, straddle, move_pct, days_to_expiry, price_basis)
               VALUES (?, 'NIFTY', ?, 'x', '2026-12-01', '2026-12-08', 100, 100, 'c', 'p', 1, 1, 2, 2.0, 7, 'mid')""",
            (captured, eid))
    assert outcomes.compute(conn, cfg, until=date(2026, 12, 14)) == 2
    am = conn.execute("SELECT * FROM event_outcomes WHERE event_id='e-am'").fetchone()
    pm = conn.execute("SELECT * FROM event_outcomes WHERE event_id='e-pm'").fetchone()
    # 10:00 event: from the 30 Nov close to the 1 Dec close
    assert (am["ref_date"], am["next_date"]) == ("2026-11-30", "2026-12-01") and am["move_1d_pct"] == pytest.approx(1.0)
    # 16:00 event: from the 1 Dec close to the 2 Dec close
    assert (pm["ref_date"], pm["next_date"]) == ("2026-12-01", "2026-12-02")
    assert pm["move_to_expiry_pct"] == pytest.approx((103 / 101 - 1) * 100) and pm["implied_pct"] == 2.0


# ---------------------------------------------------------------- daily run with stage 2


def test_daily_runs_stage2_steps(project, today, monkeypatch, tmp_path):
    kite, bse = FakeKite(today), FakeBSE(today)
    monkeypatch.setattr(kite_src, "client", lambda cfg: kite)
    monkeypatch.setattr(bse_src, "open_client", lambda d: bse)
    from eqdesk.desk import implied_move as im
    monkeypatch.setattr(im.time, "sleep", lambda s: None)
    monkeypatch.setattr(prices.time, "sleep", lambda s: None)
    monkeypatch.setattr(actions.time, "sleep", lambda s: None)
    (project / "config" / "local.yaml").write_text('prices: {history_start: "2025-01-01"}\n')
    assert cli.main(["init"]) == 0
    assert cli.main(["universe", "import", "nifty500", str(_csv(tmp_path / "n.csv", ["HDFCBANK", "ICICIBANK"]))]) == 0
    assert cli.main(["daily"]) == 0
    conn = db.connect(project / "data" / "eqdesk.db")
    syms = {r[0] for r in conn.execute("SELECT DISTINCT symbol FROM prices_daily")}
    assert {"HDFCBANK", "ICICIBANK", "NIFTY 50", "NIFTY BANK"} <= syms
    assert conn.execute("SELECT COUNT(*) FROM fundamentals WHERE symbol='HDFCBANK'").fetchone()[0] > 0
    assert conn.execute("SELECT COUNT(*) FROM corporate_actions WHERE symbol='HDFCBANK'").fetchone()[0] == 2
    calls_before = len(bse.snapshot_calls)
    assert cli.main(["daily"]) == 0
    assert len(bse.snapshot_calls) == calls_before  # weekly refresh: no refetch the same day
    assert cli.main(["fundamentals", "HDFCBANK"]) == 0
