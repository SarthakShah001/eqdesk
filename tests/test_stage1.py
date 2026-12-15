from __future__ import annotations

import io
import json
from datetime import date, timedelta
from types import SimpleNamespace

import yaml

from eqdesk import cli, db, universe
from eqdesk.config import load_config, now_ist
from eqdesk.desk import calendar as cal, filings as fil, implied_move as im
from eqdesk.sources import bse as bse_src, kite as kite_src, macro, rss

from conftest import FakeBSE, FakeKite


# ---------------------------------------------------------------- store


def test_migrations_apply_once(conn):
    latest = max(n for n, _, _ in db._migrations())
    assert conn.execute("PRAGMA user_version").fetchone()[0] == latest
    assert db.migrate(conn) == latest  # idempotent
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"securities", "events", "filings", "filing_tags", "implied_moves", "instruments"} <= tables


def test_secrets_never_in_repr(monkeypatch, project):
    monkeypatch.setenv("KITE_API_SECRET", "supersecretvalue")
    cfg = load_config(project)
    assert "supersecretvalue" not in repr(cfg.secrets)
    assert "kite_api_secret': True" in repr(cfg.secrets)


def test_kite_session_file_is_private_and_expires_at_6am(cfg):
    kite_src.save_session(cfg, "tok", "AB1234")
    path = cfg.secrets_dir / "kite_session.json"
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    s = kite_src.load_session(cfg)
    exp = date.fromisoformat(s["expires_at"][:10])
    assert s["expires_at"][11:16] == "06:00" and exp >= now_ist().date()


def test_request_token_from_pasted_redirect():
    url = "http://127.0.0.1:5678/kite/callback?action=login&type=login&status=success&request_token=abc123"
    assert kite_src._extract_request_token(url) == "abc123"
    assert kite_src._extract_request_token("  xyz ") == "xyz"


# ---------------------------------------------------------------- macro calendar


def test_cpi_rule_rolls_past_weekend_and_holiday():
    # 12 Dec 2026 is a Saturday -> Monday 14th; mark the 14th a holiday -> Tuesday 15th
    evs = macro.estimated_cpi_india(date(2026, 12, 1), date(2027, 1, 31), 12, "16:00", ["2026-12-14"])
    assert [e["event_date"] for e in evs] == [date(2026, 12, 15), date(2027, 1, 12)]
    assert all(e["estimated"] == 1 for e in evs)
    assert evs[0]["title"] == "India CPI (Nov)"


def test_us_release_time_converted_to_ist():
    assert macro.et_to_ist(date(2027, 1, 13), "08:30") == (date(2027, 1, 13), "19:00")  # EST
    assert macro.et_to_ist(date(2027, 7, 14), "08:30") == (date(2027, 7, 14), "18:00")  # EDT


def test_fred_release_dates_parsed_with_fake_opener():
    payload = {"release_dates": [{"release_id": 10, "date": "2027-01-13"}, {"release_id": 10, "date": "2027-03-11"}]}
    seen = {}

    def opener(req, timeout):
        seen["url"] = req.full_url
        return io.BytesIO(json.dumps(payload).encode())

    out = macro.fred_release_dates("k", 10, date(2027, 1, 1), date(2027, 1, 31), opener=opener)
    assert out == [date(2027, 1, 13)]
    assert "include_release_dates_with_no_data=true" in seen["url"]


# ---------------------------------------------------------------- filings triage


def _f(**kw):
    base = {"subcategory": None, "category": None, "headline": None, "subject": None, "critical": 0}
    return {**base, **kw}


def test_rule_tags():
    assert fil.rule_tag(_f(headline="Financial results for the quarter ended Dec 31", critical=1)) == ("results", 5)
    assert fil.rule_tag(_f(headline="Intimation of board meeting to consider financial results")) == ("board_meeting", 3)
    assert fil.rule_tag(_f(subcategory="Trading Window", headline="Closure of trading window")) == ("routine_compliance", 1)
    assert fil.rule_tag(_f(headline="Issuance of duplicate share certificate"))[0] == "routine_compliance"
    assert fil.rule_tag(_f(headline="Credit rating reaffirmed by CRISIL")) == ("credit_rating", 3)
    assert fil.rule_tag(_f(headline="Research report on sector"))[0] != "litigation_regulatory"
    assert fil.rule_tag(_f(headline="Resignation of Chief Financial Officer"))[0] == "management_change"


def test_normalise_bse_announcement():
    raw = FakeBSE(date(2026, 12, 14)).ann["500180"][0]
    f = bse_src.normalise_announcement(raw)
    assert f["id"] == "bse:a1" and f["bse_code"] == "500180" and f["critical"] == 1
    assert f["attachment_url"].endswith("/AttachLive/a1.pdf")
    assert f["published_at"].endswith("+05:30")


class FakeLLM:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(
            stop_reason="end_turn",
            content=[SimpleNamespace(type="text", text=json.dumps(self.reply))],
            usage=SimpleNamespace(input_tokens=1200, output_tokens=150),
            _request_id="req_test",
        )


def test_llm_tagging_overrides_rules_and_ignores_unknown_ids(conn, cfg):
    fil.store_filings(conn, [bse_src.normalise_announcement(r) for r in FakeBSE(date.today()).ann["500180"]], "HDFCBANK")
    fil.tag_with_rules(conn)
    reply = {"items": [
        {"id": "bse:a2", "tag": "routine_compliance", "importance": 1, "summary": "Trading window closed."},
        {"id": "bse:zzz", "tag": "results", "importance": 5, "summary": "invented"},
    ]}
    client = FakeLLM(reply)
    cfg.settings["llm"]["enabled"] = True
    n = fil.tag_with_llm(conn, cfg, client)
    assert n == 1
    row = conn.execute("SELECT * FROM filing_tags WHERE filing_id='bse:a2'").fetchone()
    assert row["tagger"] == cfg.get("llm.model") and row["summary"] == "Trading window closed."
    assert conn.execute("SELECT COUNT(*) FROM filing_tags WHERE filing_id='bse:zzz'").fetchone()[0] == 0
    call = client.calls[0]
    assert call["output_config"]["format"]["type"] == "json_schema"
    assert call["thinking"] == {"type": "adaptive"}
    assert conn.execute("SELECT input_tokens FROM llm_usage").fetchone()[0] == 1200


# ---------------------------------------------------------------- implied move


def _load_instruments(conn, kite):
    kite_src.sync_instruments(conn, kite, ("NSE", "BSE", "NFO"))


def test_expiry_choice_depends_on_event_time(conn, today):
    kite = FakeKite(today)
    _load_instruments(conn, kite)
    e1, e2 = (d.isoformat() for d in kite.expiries)
    assert im.pick_expiry(conn, "NFO", "NIFTY", e1, "10:00") == e1   # before close: same-day expiry counts
    assert im.pick_expiry(conn, "NFO", "NIFTY", e1, "16:00") == e2   # after close: next expiry
    assert im.pick_expiry(conn, "NFO", "NIFTY", e1, None) == e2      # unknown time: assume after close


def test_atm_and_price_basis(conn, today):
    kite = FakeKite(today)
    _load_instruments(conn, kite)
    strike, ce, pe = im.atm_pair(conn, "NFO", "NIFTY", kite.expiries[0].isoformat(), 24012.0)
    assert strike == 24000.0 and ce.endswith("24000CE") and pe.endswith("24000PE")
    assert im.option_price({"last_price": 10, "depth": {"buy": [{"price": 99}], "sell": [{"price": 101}]}}) == (100, "mid")
    assert im.option_price({"last_price": 10, "depth": {"buy": [{"price": 0}], "sell": [{"price": 0}]}}) == (10.0, "ltp")


def test_capture_prices_macro_and_results_events(conn, cfg, today, monkeypatch):
    monkeypatch.setattr(im.time, "sleep", lambda s: None)
    kite = FakeKite(today)
    _load_instruments(conn, kite)
    universe.set_members(conn, "watchlist", ["HDFCBANK"])
    universe.resolve_codes(conn, ["HDFCBANK"])
    d = (today + timedelta(days=2)).isoformat()
    cal.upsert_events(conn, [
        {"event_date": d, "event_time": "10:00", "kind": "rbi_policy", "title": "RBI MPC decision", "source": "macro_events.yaml"},
        {"event_date": d, "kind": "results", "symbol": "HDFCBANK", "bse_code": "500180", "title": "HDFCBANK results", "source": "bse"},
    ])
    events = cal.upcoming(conn, today, today + timedelta(days=7), ["HDFCBANK"])
    snaps = im.capture(conn, cfg, kite, events)
    assert {s["underlying"] for s in snaps} == {"NIFTY", "BANKNIFTY", "HDFCBANK"}
    nifty = next(s for s in snaps if s["underlying"] == "NIFTY")
    # ATM straddle = 2 * 0.6% of spot plus intrinsic on the 24000 call
    assert abs(nifty["straddle"] - (nifty["ce_price"] + nifty["pe_price"])) < 1e-9
    assert 1.0 < nifty["move_pct"] < 1.4 and nifty["price_basis"] == "mid"
    assert len(kite.quote_calls) == 2  # one batch for spots, one for options


# ---------------------------------------------------------------- rss


def test_rss_parse_rss_and_atom():
    rss_xml = b"""<rss><channel><item><title>HDFC Bank Q3 profit rises</title><link>https://x/1</link>
    <pubDate>Mon, 14 Dec 2026 10:00:00 +0000</pubDate></item></channel></rss>"""
    atom_xml = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>ICICI update</title>
    <link href="https://y/2"/><updated>2026-12-14T09:00:00Z</updated></entry></feed>"""
    a = rss.parse("A", rss_xml)
    b = rss.parse("B", atom_xml)
    assert a[0]["title"].startswith("HDFC") and a[0]["published_at"].startswith("2026-12-14T15:30")
    assert b[0]["link"] == "https://y/2"


# ---------------------------------------------------------------- end to end


def test_daily_run_end_to_end(project, today, monkeypatch, capsys):
    kite = FakeKite(today)
    bse = FakeBSE(today)
    monkeypatch.setattr(kite_src, "client", lambda cfg: kite)
    monkeypatch.setattr(bse_src, "open_client", lambda d: bse)
    monkeypatch.setattr(im.time, "sleep", lambda s: None)
    rbi_day = today + timedelta(days=2)
    (project / "config" / "macro_events.yaml").write_text(yaml.safe_dump({"events": [
        {"date": rbi_day.isoformat(), "time": "10:00", "kind": "rbi_policy", "title": "RBI MPC decision"}]}))

    assert cli.main(["init"]) == 0
    assert cli.main(["daily"]) == 0
    text = (project / "reports" / "briefs" / "latest.md").read_text()

    assert "# Daily brief:" in text
    assert "RBI MPC decision" in text and "NIFTY ±" in text and "BANKNIFTY ±" in text
    assert "HDFCBANK results" in text and "watchlist" in text
    assert "ICICIBANK ex-date: Interim Dividend" in text and "holdings" in text   # holding from Kite
    assert "ALOKTEXT" not in text.split("## Results season")[0]                   # not in universe
    assert "Financial results for the quarter" in text and "### High" in text
    assert "Closure of trading window" not in text and "1 routine filing hidden" in text
    assert "Credit rating reaffirmed" in text
    assert "INFY" in text  # INFY has no BSE code in the fake: reported as a data gap
    assert "## Data gaps" in text and "FRED_API_KEY not set" in text

    # a second run adds no duplicate filings or events
    conn = db.connect(project / "data" / "eqdesk.db")
    n_f = conn.execute("SELECT COUNT(*) FROM filings").fetchone()[0]
    n_e = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    assert cli.main(["daily"]) == 0
    assert conn.execute("SELECT COUNT(*) FROM filings").fetchone()[0] == n_f
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == n_e
    # implied-move history grows with each capture
    assert conn.execute("SELECT COUNT(*) FROM implied_moves").fetchone()[0] >= 6


def test_daily_run_without_kite_still_writes_brief(project, today, monkeypatch):
    monkeypatch.setattr(bse_src, "open_client", lambda d: FakeBSE(today))
    assert cli.main(["init"]) == 0
    assert cli.main(["daily"]) == 0
    text = (project / "reports" / "briefs" / "latest.md").read_text()
    assert "KITE_API_KEY is not set" in text and "implied_move: skipped" in text
    # without the Kite instrument list, codes come from BSE search; the fake finds none
    assert "no BSE scrip code for HDFCBANK, INFY" in text


def test_headline_matching_across_the_market(conn):
    from eqdesk import universe as uv
    from eqdesk.desk import news as nw

    for sym, name in (("TATAMOTORS", "TATA MOTORS LTD"), ("ITC", "ITC LTD"), ("INDIANB", "INDIAN BANK"),
                      ("TRENT", "TRENT LTD"), ("CAPITAL", "CAPITAL LTD"), ("IDEA", "VODAFONE IDEA LTD")):
        uv.upsert_security(conn, sym, name=name)
    pats = nw._patterns(conn, ["TATAMOTORS", "ITC", "INDIANB", "TRENT", "CAPITAL", "IDEA"])
    assert nw.match(pats, "Tata Motors Q3 profit jumps") == ["TATAMOTORS"]
    assert nw.match(pats, "ITC shares hit record high") == ["ITC"]
    assert nw.match(pats, "Itc of the market") == []                       # ticker only as an uppercase word
    assert nw.match(pats, "Indian Bank raises rates") == ["INDIANB"]
    assert nw.match(pats, "Why every indian bank is raising rates") == []  # generic words: as written only
    assert nw.match(pats, "Trent opens 50 stores") == ["TRENT"]
    assert nw.match(pats, "Capital markets regulator acts") == []          # one generic word: not matched
    assert nw.match(pats, "A bright idea for investors") == []
    assert nw.match(pats, "Vodafone Idea gets relief") == ["IDEA"]
