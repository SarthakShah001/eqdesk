"""The outlook end to end on the synthetic market: research, state, report, calls, scoring, the page."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

from eqdesk import web
from eqdesk.config import IST
from eqdesk.datalayer import macro, prices
from eqdesk.outlook import calls, report
from eqdesk.outlook import run as orun
from eqdesk.outlook import state as ost
from eqdesk.quant import studies

from macro_fixture import FakeOpener


def _now_after(days):
    d = days[-1]
    return datetime(d.year, d.month, d.day, 19, 30, tzinfo=IST)


def test_targets_and_levels():
    hol = {"2026-12-25"}
    assert ost.target(datetime(2026, 12, 24, 19, 0, tzinfo=IST), hol) == (datetime(2026, 12, 28).date(), "evening")
    assert ost.target(datetime(2026, 12, 23, 8, 30, tzinfo=IST), hol) == (datetime(2026, 12, 23).date(), "premarket")
    assert ost.target(datetime(2026, 12, 26, 10, 0, tzinfo=IST), hol)[0] == datetime(2026, 12, 28).date()
    bars = [(f"2026-01-{i:02d}", 0, 100 + (i % 7), 95 + (i % 7), 98 + (i % 7)) for i in range(1, 29)]
    lv = ost.levels(bars, k=2)
    assert all(x["level"] < bars[-1][4] for x in lv["support"]) and all(x["level"] > bars[-1][4] for x in lv["resistance"])


def test_outlook_end_to_end(conn, cfg, market):
    days = market
    macro.sync_fpi(conn, FakeOpener())
    macro.sync_world_calendar(conn, FakeOpener())
    studies.run(conn, cfg, progress=lambda m: None)
    now = _now_after(days)
    conn.execute("INSERT INTO news_items (id, feed, title, link, published_at, symbols, fetched_at) VALUES "
                 "('n1','News: oil','Oil [Brent] jumps on supply fears','https://example.com/a',?,NULL,?)",
                 ((now - timedelta(hours=2)).isoformat(), now.isoformat()))
    cfg.settings.setdefault("news", {})["feeds"] = [{"name": "News: oil", "url": "x", "topic": "macro"}]
    path, st, md = orun.run(conn, cfg, sync=False, now=now, gift=None)
    assert st["kind"] == "evening" and st["fresh"]["sessions_missing"] == 0
    assert st["expect"]["gap"]["source"] == "model" and "after_open" in st["expect"]["gap"]
    assert st["expect"]["range"]["pct"] > 0
    assert {r["dimension"] for r in st["regime"]} >= {"trend", "breadth", "ivix", "usvix", "ust10"}
    assert st["flows"]["fpi_equity"] == -8096.97 and st["breadth"]["t0"]["n"] >= 100
    for h in ("## The call", "## Overnight and global", "## India", "## What history says", "## Stock setups",
              "## Headlines", "**Open:**", "**Range:**"):
        assert h in md, h
    assert "(Brent)" in md and "[Brent]" not in md
    assert path.exists() and (path.parent / "latest.md").exists()
    run_id = conn.execute("SELECT MAX(id) FROM outlook_runs").fetchone()[0]
    called = {r[0] for r in conn.execute("SELECT call FROM outlook_calls WHERE run_id=?", (run_id,))}
    assert {"gap", "range", "band"} <= called
    stored = json.loads(conn.execute("SELECT state FROM outlook_runs WHERE id=?", (run_id,)).fetchone()[0])
    assert stored["session"] == st["session"]

    # the session happens: a bar 0.4% above the last close, then scoring
    last = conn.execute("SELECT close FROM prices_daily WHERE symbol='NIFTY 50' ORDER BY date DESC LIMIT 1").fetchone()[0]
    prices.store_candles(conn, "NIFTY 50", [{"date": st["session"], "open": last * 1.004, "high": last * 1.01,
                                             "low": last * 0.999, "close": last * 1.006, "volume": 1}])
    assert calls.score(conn) >= 3
    card = calls.scorecard(conn)
    assert card["last_session"] == st["session"] and card["range"]["n"] == 1 and card["band"]["n"] == 1
    gap = next(x for x in card["last"] if x["call"] == "gap")
    assert abs(gap["actual"]["pct"] - 0.4) < 1e-6
    md2 = report.render(st, card)
    assert "## Scorecard" in md2 and "Last scored session" in md2


def test_gift_overrides_model_and_stale_warning(conn, cfg, market):
    days = market
    studies.run(conn, cfg, progress=lambda m: None, setups=False)
    later = _now_after(days) + timedelta(days=7)
    st = ost.build(conn, cfg, now=later, gift=None)
    assert st["fresh"]["sessions_missing"] >= 4
    assert "session(s) old" in report.render(st)
    close = st["india"]["close"]
    st2 = ost.build(conn, cfg, now=_now_after(days), gift=close * 1.005)
    assert st2["expect"]["gap"]["source"] == "GIFT Nifty" and abs(st2["expect"]["gap"]["pct"] - 0.5) < 1e-6


def test_outlook_page(cfg, conn):
    site = web.Site(cfg, token="T")
    code, html = site.page("/outlook", {})
    assert code == 200 and "No outlook yet" in html
    (cfg.reports_dir / "outlook").mkdir(parents=True, exist_ok=True)
    (cfg.reports_dir / "outlook" / "latest.md").write_text("# Outlook for Wednesday\n\n## The call\n\n- **Open:** flat\n")
    code, html = site.page("/outlook", {})
    assert "The call" in html and 'href="/outlook"' in html


def test_ai_write_up_is_checked_against_the_numbers(conn, cfg, market):
    import pytest as _pytest
    from types import SimpleNamespace

    from eqdesk import llm
    from eqdesk.outlook import narrative

    days = market
    studies.run(conn, cfg, progress=lambda m: None, setups=False)
    st = ost.build(conn, cfg, now=_now_after(days))
    close = round(st["india"]["close"])

    class Fake:
        def __init__(self, reply):
            self.reply, self.calls = reply, []
            self.messages = self

        def create(self, **kw):
            self.calls.append(kw)
            return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=json.dumps(self.reply))],
                                   usage=SimpleNamespace(input_tokens=5000, output_tokens=300), _request_id="r")

    good = Fake({"call": [f"The Nifty closed at {close:,}; expect an ordinary range."], "change_my_mind": ["A gap over 1%."]})
    cfg.settings["llm"]["enabled"] = True
    lines = narrative.write(conn, cfg, st, client=good)
    assert lines[0].startswith("The Nifty closed") and "What would change this view" in lines[-1]
    assert good.calls[0]["model"] == "claude-opus-5-6" and good.calls[0]["output_config"]["effort"] == "high"
    bad = Fake({"call": ["The Nifty will hit 31,337.5 tomorrow."], "change_my_mind": []})
    with _pytest.raises(llm.LLMUnavailable):
        narrative.write(conn, cfg, st, client=bad)


def test_llm_uses_fallbacks_and_retries_a_schema_failure(cfg):
    from types import SimpleNamespace

    from eqdesk import llm

    class Beta:
        def __init__(self):
            self.calls, self.n = [], 0
            self.beta = SimpleNamespace(messages=self)

        def create(self, **kw):
            self.calls.append(kw)
            self.n += 1
            stop = "schema_enforcement_failed" if self.n == 1 else "end_turn"
            return SimpleNamespace(stop_reason=stop, content=[SimpleNamespace(type="text", text='{"ok": true}')],
                                   usage=SimpleNamespace(input_tokens=1, output_tokens=1), _request_id="r")

    c = Beta()
    out = llm.structured_call(c, cfg, None, "t", "sys", "user", {"type": "object"})
    assert out == {"ok": True} and len(c.calls) == 2
    assert c.calls[0]["betas"] == ["server-side-fallback-2026-07-01"] and c.calls[0]["fallbacks"] == "default"


def test_stale_data_does_not_inflate_the_gap(conn, cfg, market):
    days = market
    studies.run(conn, cfg, progress=lambda m: None, setups=False)
    st = ost.build(conn, cfg, now=_now_after(days) + timedelta(days=7))
    assert st["expect"]["gap"].get("pending")              # no US close since the last session that should exist
    md = report.render(st)
    assert "no US session has closed" in md and "session(s) old" in md


def test_headline_matching_ignores_publishers_and_group_names(conn):
    from eqdesk import universe as uv
    from eqdesk.desk import news as nw
    from eqdesk.sources import rss

    uv.upsert_security(conn, "BIRLACORPN", name="BIRLA CORPORATION LTD")
    uv.upsert_security(conn, "NDTV", name="NEW DELHI TELEVISION LTD")
    pats = nw._patterns(conn, ["BIRLACORPN", "NDTV"])
    assert nw.match(pats, "Aditya Birla Group completes acquisition") == []
    t = nw.headline_text("Experts back Urjit Patel to lead RBI - NDTV Profit", "News: RBI, rupee, inflation")
    assert nw.match(pats, t) == []
    items = rss.parse("x", b"<rss><channel><item><title>M&M and Tata & Sons</title><link>https://a.b/c?x=1&y=2</link>"
                           b"</item></channel></rss>")
    assert items[0]["title"] == "M&M and Tata & Sons" and items[0]["link"] == "https://a.b/c?x=1&y=2"


def test_lean_counts_only_tested_evidence():
    st = {"global": {"risk_appetite": {"score": 2.0}}, "flows": {"fpi_equity": -8000.0, "fpi_equity_5": -20000.0,
                                                                  "date": "2026-12-22"},
          "regime": [], "breadth": {}, "india": {}, "events": {}, "expect": {}}
    cautions, supports = report.flags(st)
    assert cautions == [] and supports == []                  # neither reading has a tested record
    call = " ".join(report.the_call(st))
    assert "Context, not evidence" in call and "risk appetite" in call and "flows mostly follow prices" in call


def test_ai_guard_rejects_small_unsupported_levels():
    from eqdesk.outlook import narrative

    data = {"india": {"close": 25446.3, "d1": -0.45}}
    assert narrative.unsupported_numbers("The Nifty closed at 25,446 on 22 December, down 0.45% in 5 sessions.", data) == []
    assert narrative.unsupported_numbers("Expect a fall of 25% tomorrow.", data) == ["25"]


def test_news_block_drops_junk_and_repeats(conn, cfg):
    from datetime import datetime as _dt

    from eqdesk.config import IST

    now = _dt(2026, 12, 22, 20, 0, tzinfo=IST)
    cfg.settings["news"]["feeds"] = [{"name": "News: Indian market", "url": "x", "topic": "market"}]
    rows = [("a", "Sensex falls 446 points as oil rises - Mint"), ("b", "Sensex falls 446 points as oil rises - ET"),
            ("c", "Nifty 19750 CE 22 DEC 2026: Option Premium, OI & Price - Kotak Neo"),
            ("d", "Top Gainers and Losers today - Upstox")]
    for i, t in rows:
        conn.execute("INSERT INTO news_items (id, feed, title, link, published_at, symbols, fetched_at) VALUES (?,?,?,?,?,?,?)",
                     (i, "News: Indian market", t, "https://e.x/" + i, "2026-12-22T15:00:00+05:30", None, now.isoformat()))
    nb = ost.news_block(conn, cfg, now)
    assert [x["title"] for x in nb["market"]] == ["Sensex falls 446 points as oil rises"]


def test_options_block_straddles_and_history(conn, cfg):
    from conftest import FakeKite
    from eqdesk.sources import kite as kite_src

    today = datetime(2026, 12, 22, 19, 0, tzinfo=IST)
    kite = FakeKite(today.date())
    kite_src.sync_instruments(conn, kite, ("NSE", "NFO"))
    ob = ost.options_block(conn, cfg, kite, today)
    rows = {(r["underlying"], r["expiry"]): r for r in ob["rows"]}
    assert rows and all(r["straddle"] > 0 and r["iv"] > 0 for r in rows.values())
    r = next(iter(rows.values()))
    assert abs(r["move_pts"] - r["straddle"] / 0.8) < 1e-9 and r["iv_pctile"] is None      # no history yet
    n = conn.execute("SELECT COUNT(*) FROM option_snapshots").fetchone()[0]
    assert n == len(rows)
    md = report.render({"session": "2026-12-23", "kind": "evening", "run_at": today.isoformat(), "options": ob,
                        "expect": {"range": {"pct": 1.0, "points": 250}}, "india": {"ivix": 14}})
    assert "## Index options" in md and "history building" in md and "Options price a 1-sd Nifty move" in md
    assert ost.options_block(conn, cfg, None, today) == {}


def test_straddle_calls_scored_at_expiry(conn):
    conn.execute("INSERT INTO outlook_runs (id, run_at, session, kind, state) VALUES (1,'2026-12-22T19:00','2026-12-23','evening','{}')")
    st = {"session": "2026-12-23", "expect": {}, "options": {"rows": [
        {"underlying": "NIFTY", "expiry": "2026-12-29", "spot": 25000.0, "move_pts": 300.0, "iv": 14.0}]}}
    calls.record(conn, 1, st)
    prices.store_candles(conn, "NIFTY 50", [{"date": "2026-12-28", "close": 25100.0},
                                            {"date": "2026-12-29", "open": 25100.0, "high": 25300, "low": 25000,
                                             "close": 25210.0}])
    calls.score(conn)
    card = calls.scorecard(conn)
    assert card["straddle"]["n"] == 1 and card["straddle"]["inside"] == 100.0
    assert abs(card["straddle"]["ratio"] - 0.7) < 1e-9
    assert "Option-implied 1-sd moves" in report.render({"session": "2026-12-23", "kind": "evening",
                                                          "run_at": "2026-12-22T19:00"}, card)


def test_news_block_rechecks_stored_matches_and_drops_tips(conn, cfg):
    from datetime import datetime as _dt

    from eqdesk import universe as uv
    from eqdesk.config import IST
    from eqdesk.sources import rss

    now = _dt(2026, 12, 22, 20, 0, tzinfo=IST)
    uv.upsert_security(conn, "BIRLACORPN", name="BIRLA CORPORATION LTD")
    uv.upsert_security(conn, "HDFCBANK", name="HDFC BANK LTD")
    cfg.settings["news"]["feeds"] = []
    for i, t, sym in (("a", "Aditya Birla Group completes acquisition", "BIRLACORPN"),
                      ("b", "HDFC Bank shares slip as sellers dominate", "HDFCBANK"),
                      ("c", "Market Trading Guide: Cyient, BEML among 4 stocks to buy on Wednesday", "BEML")):
        conn.execute("INSERT INTO news_items (id, feed, title, link, published_at, symbols, fetched_at) VALUES (?,?,?,?,?,?,?)",
                     (i, "BusinessLine", t, "https://e.x/" + i, "2026-12-22T15:00:00+05:30", sym, now.isoformat()))
    nb = ost.news_block(conn, cfg, now)
    assert [(x["title"], x["symbols"]) for x in nb["stocks"]] == [("HDFC Bank shares slip as sellers dominate", "HDFCBANK")]
    items = rss.parse("x", b"<rss><channel><item><title>M&amp;amp;M rallies</title><link>https://a.b</link></item></channel></rss>")
    assert items[0]["title"] == "M&M rallies"


def test_gap_scorecard_by_source(conn):
    for rid, src, pred in ((1, "model", 0.3), (2, "GIFT Nifty", 0.5)):
        sess = "2026-12-23" if rid == 1 else "2026-12-24"
        conn.execute("INSERT INTO outlook_runs (id, run_at, session, kind, state) VALUES (?,?,?,?, '{}')",
                     (rid, f"{sess}T08:40", sess, "premarket"))
        conn.execute("INSERT INTO outlook_calls (run_id, call, session, predicted) VALUES (?,?,?,?)",
                     (rid, "gap", sess, json.dumps({"pct": pred, "source": src})))
    prices.store_candles(conn, "NIFTY 50", [{"date": "2026-12-22", "close": 100.0},
                                            {"date": "2026-12-23", "open": 100.5, "high": 101, "low": 100, "close": 100.8},
                                            {"date": "2026-12-24", "open": 101.3, "high": 102, "low": 101, "close": 101.5}])
    calls.score(conn)
    g = calls.scorecard(conn)["gap"]
    assert set(g["by_source"]) == {"model", "GIFT Nifty"} and g["n"] == 2
