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
    assert "Stale data" in report.render(st)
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
