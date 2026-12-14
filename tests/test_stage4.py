"""Stage 4: snapshots, tradebook import, FIFO tax lots, XIRR, the portfolio page."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from xml.dom import minidom

import pytest

from eqdesk import cli, db, universe
from eqdesk.config import IST
from eqdesk.desk import brief
from eqdesk.pages import portfolio as page
from eqdesk.portfolio import lots, perf, snapshot, tax, trades
from conftest import FakeKite


def put_prices(conn, symbol, start: date, end: date, fn, high=None):
    d = start
    rows = []
    while d <= end:
        if d.weekday() < 5:
            c = fn(d)
            rows.append((symbol, d.isoformat(), c, (high or {}).get(d, c), c, c, 0))
        d += timedelta(days=1)
    conn.executemany("INSERT OR REPLACE INTO prices_daily (symbol, date, open, high, low, close, volume) VALUES (?,?,?,?,?,?,?)",
                     rows)
    conn.commit()


def add_action(conn, symbol, ex, kind, purpose, amount=None, rf=None, rt=None):
    conn.execute("""INSERT INTO corporate_actions (id, symbol, bse_code, ex_date, record_date, kind, purpose, amount,
                    ratio_from, ratio_to, source, fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                 (f"{symbol}-{ex}-{kind}", symbol, None, ex, None, kind, purpose, amount, rf, rt, "test", "now"))
    conn.commit()


def trade_rows(*rows):
    out = []
    for i, (sym, d, side, q, p) in enumerate(rows):
        out.append({"symbol": sym, "trade_date": d, "trade_type": side, "quantity": str(q), "price": str(p),
                    "exchange": "NSE", "segment": "EQ", "trade_id": f"t{i}"})
    return out


# ---------------------------------------------------------------- snapshots


def test_session_date(conn):
    wed_morning = datetime(2026, 12, 9, 7, 30, tzinfo=IST)
    assert snapshot.session_date(conn, wed_morning) == date(2026, 12, 8)
    assert snapshot.session_date(conn, wed_morning.replace(hour=16)) == date(2026, 12, 9)
    mon_morning = datetime(2026, 12, 7, 8, 0, tzinfo=IST)
    assert snapshot.session_date(conn, mon_morning) == date(2026, 12, 4)      # Friday
    sat = datetime(2026, 12, 12, 11, 0, tzinfo=IST)
    assert snapshot.session_date(conn, sat) == date(2026, 12, 11)
    # a stored holiday-aware session wins over the plain previous weekday
    conn.execute("INSERT INTO prices_daily (symbol, date, close) VALUES ('NIFTY 50', '2026-12-07', 1)")
    assert snapshot.session_date(conn, wed_morning) == date(2026, 12, 7)


def test_store_holdings_counts_t1_and_totals(conn, today):
    kite = FakeKite(today)
    tot = snapshot.store_holdings(conn, kite.holdings(), date(2026, 12, 8))
    row = conn.execute("SELECT * FROM holdings_snapshots").fetchone()
    assert row["quantity"] == 10 and row["kite_quantity"] == 8 and row["t1_quantity"] == 2
    assert tot == {"holdings": 1, "invested": 11000.0, "market_value": 12500.0, "day_change": 100.0}
    d = conn.execute("SELECT * FROM portfolio_daily").fetchone()
    assert d["invested"] == 11000.0 and d["n_holdings"] == 1
    snapshot.capture_extras(conn, kite, date(2026, 12, 8), gaps := {})
    assert gaps == {"kite_positions": "ok", "kite_margins": "ok"}
    assert conn.execute("SELECT cash FROM portfolio_daily").fetchone()[0] == 50000.0
    assert conn.execute("SELECT COUNT(*) FROM positions_snapshots").fetchone()[0] == 1
    # same session again replaces, not adds
    snapshot.store_holdings(conn, kite.holdings(), date(2026, 12, 8))
    assert conn.execute("SELECT quantity FROM holdings_snapshots").fetchone()[0] == 10


def test_holding_maps_bse_symbol_through_isin(conn):
    universe.upsert_security(conn, "BAJAJ-AUTO", isin="INE917I01010", nse_token=4267521)
    assert universe.canonical_symbol(conn, "BAJAJAUTO", "INE917I01010") == "BAJAJ-AUTO"
    assert universe.canonical_symbol(conn, "tcs", None) == "TCS"


# ---------------------------------------------------------------- tradebook import


CONSOLE_CSV = """Client ID,AB1234
Tradebook for Equity from 2023-04-01 to 2024-03-31

symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,trade_id,order_id,order_execution_time
INFY,INE009A01021,2023-04-03,NSE,EQ,EQ,buy,false,10.000000,1400.000000,1001,2001,2023-04-03T09:20:33
INFY,INE009A01021,2023-04-03,NSE,EQ,EQ,buy,false,5.000000,1402.000000,1002,2001,2023-04-03T09:20:34
NIFTY23APR17500CE,,2023-04-05,NFO,FO,,buy,false,50,100,1003,2002,2023-04-05T10:00:00
TCS,INE467B01029,05-06-2023,BSE,EQ,A,sell,false,2,3300.5,1004,2003,2023-06-05T11:00:00
"""


def test_import_console_tradebook(conn, tmp_path):
    universe.upsert_security(conn, "TCS", isin="INE467B01029", nse_token=2953217)
    f = tmp_path / "tradebook.csv"
    f.write_text(CONSOLE_CSV)
    st = trades.import_file(conn, f)
    assert st["added"] == 3 and st["skipped_segment"] == 1 and st["bad"] == 0
    assert (st["first"], st["last"]) == ("2023-04-03", "2023-06-05")
    tcs = conn.execute("SELECT * FROM trades WHERE symbol='TCS'").fetchone()
    assert tcs["side"] == "sell" and tcs["trade_date"] == "2023-06-05" and tcs["exchange"] == "BSE"
    again = trades.import_file(conn, f)
    assert again["added"] == 0 and again["duplicates"] == 3
    assert trades.coverage(conn)["trades"] == 3


def test_import_manual_rows_get_stable_ids(conn, tmp_path):
    f = tmp_path / "manual.csv"
    f.write_text("Symbol,Trade Date,Trade Type,Quantity,Price\nNEWIPO,2024-01-10,BUY,100,500\nNEWIPO,2024-01-10,BUY,100,500\n"
                 "NEWIPO,2024-13-40,BUY,1,1\n")
    st = trades.import_file(conn, f, source="manual")
    assert st["added"] == 2 and st["bad"] == 1      # two identical fills, one bad date
    assert trades.import_file(conn, f, source="manual")["added"] == 0


def test_import_rejects_file_without_header(tmp_path, conn):
    f = tmp_path / "x.csv"
    f.write_text("a,b,c\n1,2,3\n")
    with pytest.raises(ValueError):
        trades.import_file(conn, f)


# ---------------------------------------------------------------- lots


def test_fifo_long_short_and_intraday(conn, cfg):
    trades.import_rows(conn, trade_rows(
        ("ABC", "2022-01-10", "buy", 10, 100),
        ("ABC", "2022-06-10", "buy", 10, 150),
        ("ABC", "2023-03-01", "sell", 15, 200),     # 10 long-term from Jan 22, 5 short-term from Jun 22
        ("ABC", "2023-03-02", "buy", 4, 210),       # intraday: buy 4, sell 6 the same day
        ("ABC", "2023-03-02", "sell", 6, 220),
    ), "console_tradebook")
    book = lots.replay(conn, cfg, date(2023, 12, 31))
    kinds = [(r.kind, r.quantity, r.acquired) for r in book.realised]
    assert kinds == [("LTCG", 10, date(2022, 1, 10)), ("STCG", 5, date(2022, 6, 10)),
                     ("intraday", 4, date(2023, 3, 2)), ("STCG", 2, date(2022, 6, 10))]
    assert book.realised[0].gain == 1000 and book.realised[1].gain == 250
    assert book.realised[2].gain == pytest.approx(40)
    assert book.held("ABC") == 3 and book.lots["ABC"][0].cost == 150
    assert sum(a for _, a in book.flows) == pytest.approx(-1000 - 1500 + 3000 - 840 + 1320)


def test_exactly_one_year_is_short_term():
    assert not lots.is_long_term(date(2023, 3, 1), date(2024, 3, 1))
    assert lots.is_long_term(date(2023, 3, 1), date(2024, 3, 2))
    assert lots.long_term_from(date(2024, 2, 29)) == date(2025, 3, 1)


def test_split_bonus_and_dividends_in_lots(conn, cfg):
    trades.import_rows(conn, trade_rows(("XYZ", "2020-01-06", "buy", 10, 1000)), "console_tradebook")
    add_action(conn, "XYZ", "2020-06-01", "dividend", "Dividend - Rs. - 10.0000", amount=10)
    add_action(conn, "XYZ", "2021-01-04", "split", "Stock Split From Rs.10/- to Rs.2/-", rf=10, rt=2)
    add_action(conn, "XYZ", "2021-06-01", "bonus", "Bonus issue 1:1", rf=1, rt=1)
    add_action(conn, "XYZ", "2021-07-01", "dividend", "Dividend - Rs. - 2.0000", amount=2)
    book = lots.replay(conn, cfg, date(2022, 1, 1))
    ls = book.lots["XYZ"]
    assert [(l.quantity, l.cost, l.origin, l.acquired) for l in ls] == [
        (50, 200, "buy", date(2020, 1, 6)), (50, 0, "bonus", date(2021, 6, 1))]
    assert [(d, q, a) for d, _, q, a in book.dividends] == [(date(2020, 6, 1), 10, 10), (date(2021, 7, 1), 100, 2)]


def test_oversell_is_flagged_not_crashing(conn, cfg):
    trades.import_rows(conn, trade_rows(("OLD", "2023-05-01", "buy", 5, 100), ("OLD", "2023-06-01", "sell", 8, 120)),
                       "console_tradebook")
    book = lots.replay(conn, cfg, date(2023, 12, 31))
    assert book.realised[-1].kind == "unmatched" and book.realised[-1].quantity == 3
    assert book.realised[-1].gain is None and "OLD" in book.notes[0]


def test_grandfathering_uses_31_jan_2018_high(conn, cfg):
    trades.import_rows(conn, trade_rows(("GF", "2016-05-02", "buy", 10, 100), ("GF", "2020-05-04", "sell", 10, 400)),
                       "console_tradebook")
    conn.execute("INSERT INTO prices_daily (symbol, date, high, close) VALUES ('GF', '2018-01-31', 300, 290)")
    book = lots.replay(conn, cfg, date(2020, 12, 31))
    r = book.realised[0]
    assert r.kind == "LTCG" and r.tax_cost == 300 and r.gain == 1000 and "grandfathered" in r.note


def test_grandfathering_refuses_when_split_adjustment_is_unknown(conn, cfg):
    trades.import_rows(conn, trade_rows(("GF2", "2016-05-02", "buy", 10, 100), ("GF2", "2020-05-04", "sell", 20, 200)),
                       "console_tradebook")
    conn.execute("INSERT INTO prices_daily (symbol, date, high, close) VALUES ('GF2', '2018-01-31', 300, 290)")
    add_action(conn, "GF2", "2019-01-07", "split", "Stock Split From Rs.10/- to Rs.5/-", rf=10, rt=5)
    book = lots.replay(conn, cfg, date(2020, 12, 31))
    r = book.realised[0]
    assert r.quantity == 20 and r.cost == 50 and r.tax_cost == 50 and "not applied" in r.note
    # once the stored candles are known to carry the raw (pre-split) price, it scales: 300 x 5/10
    conn.execute("INSERT INTO price_adjustments (action_id, symbol, ex_date, factor, observed_ratio, status, checked_at) "
                 "VALUES ('GF2-2019-01-07-split', 'GF2', '2019-01-07', 0.5, 0.5, 'applied', 'now')")
    r = lots.replay(conn, cfg, date(2020, 12, 31)).realised[0]
    assert r.tax_cost == 150 and r.gain == 1000


def test_reconcile():
    book = lots.Book()
    book.lots["A"].append(lots.Lot("A", date(2024, 1, 1), 10, 1))
    diffs = lots.reconcile(book, {"A": 12, "B": 5})
    assert [(d["symbol"], d["diff"]) for d in diffs] == [("A", 2), ("B", 5)]


# ---------------------------------------------------------------- performance and tax


def test_xirr_known_values():
    d0 = date(2023, 1, 1)
    assert perf.xirr([(d0, -1000), (date(2024, 1, 1), 1100)]) == pytest.approx(0.10, abs=1e-5)
    assert perf.xirr([(d0, -1000), (date(2025, 1, 1), 1000)]) == pytest.approx(0.0, abs=1e-6)
    assert perf.xirr([(d0, -1000), (date(2024, 1, 1), 500)]) == pytest.approx(-0.5, abs=1e-5)
    assert perf.xirr([(d0, -1000)]) is None


def test_mirror_on_benchmark(conn):
    put_prices(conn, "NIFTY 50", date(2023, 1, 2), date(2024, 1, 5), lambda d: 100 + (d - date(2023, 1, 2)).days * 0.1)
    flows = [(date(2023, 1, 2), -1000.0)]
    m = perf.mirror(conn, flows, "NIFTY 50", date(2024, 1, 2))
    assert m["value"] == pytest.approx(1000 * 136.5 / 100)
    assert m["xirr"] == pytest.approx(0.365, abs=0.01)
    assert perf.mirror(conn, [(date(2020, 1, 1), -5.0)], "NIFTY 50", date(2024, 1, 2)) is None


def test_tax_estimate_setoff_and_exemption(cfg):
    g = tax.FYGains("FY25-26", stcg=-20000, ltcg=200000)
    e = tax.estimate(g, cfg)
    assert e["tax"] == pytest.approx((180000 - 125000) * 0.125)
    assert e["exemption_left"] == 0
    e2 = tax.estimate(tax.FYGains("FY25-26", stcg=10000, ltcg=25000), cfg)
    assert e2["tax"] == pytest.approx(2000) and e2["exemption_left"] == 100000


def test_harvest_room_and_turning_long_term():
    on = date(2026, 12, 14)
    old = lots.Lot("A", date(2023, 1, 2), 100, 100)
    young = lots.Lot("B", date(2026, 1, 20), 10, 50)
    rows = [{"lot": old, "price": 1100, "gain": 100000, "long_term": True, "lt_from": lots.long_term_from(old.acquired)},
            {"lot": young, "price": 80, "gain": 300, "long_term": False, "lt_from": lots.long_term_from(young.acquired)}]
    h = tax.harvest_room(rows, 25000)
    assert h[0]["qty"] == 25 and h[0]["gain_used"] == 25000
    soon = tax.turning_long_term(rows, on, 60)
    assert [r["lot"].symbol for r in soon] == ["B"] and soon[0]["lt_from"] == date(2027, 1, 21)


def test_harvest_respects_fifo():
    def row(sym, acq, qty, cost, price, lt):
        l = lots.Lot(sym, acq, qty, cost)
        return {"lot": l, "price": price, "gain": (price - cost) * qty, "long_term": lt,
                "lt_from": lots.long_term_from(acq)}

    rows = [row("A", date(2022, 1, 3), 10, 100, 200, True), row("A", date(2026, 6, 1), 10, 100, 300, False),
            row("B", date(2026, 3, 2), 5, 100, 150, False), row("B", date(2021, 1, 4), 50, 10, 500, True)]
    h = tax.harvest_room(rows, 100000)
    assert [(r["lot"].symbol, r["qty"]) for r in h] == [("A", 10)]      # B's oldest lot is short-term: blocked
    # a partly used lot stops that stock
    rows = [row("C", date(2020, 1, 1), 10, 100, 1100, True), row("C", date(2021, 1, 1), 10, 100, 1100, True)]
    assert [(r["qty"]) for r in tax.harvest_room(rows, 5000)] == [5]


def test_inr_grouping():
    assert page.inr(1234567) == "₹12,34,567"
    assert page.inr(-999.5, 2) == "-₹999.50"
    assert page.inr(100000) == "₹1,00,000"
    assert page.inr(None) == "n/a"


# ---------------------------------------------------------------- page, brief and CLI


def _setup_book(conn, cfg, today):
    kite = FakeKite(today)
    universe.upsert_security(conn, "ICICIBANK", isin="INE090A01021", sector="Banks")
    snapshot.store_holdings(conn, kite.holdings(), today - timedelta(days=1))
    snapshot.store_holdings(conn, kite.holdings(), today)
    trades.import_rows(conn, trade_rows(
        ("ICICIBANK", (today - timedelta(days=700)).isoformat(), "buy", 6, 900),
        ("ICICIBANK", (today - timedelta(days=330)).isoformat(), "buy", 4, 1100),
        ("SOLD", (today - timedelta(days=500)).isoformat(), "buy", 10, 100),
        ("SOLD", (today - timedelta(days=30)).isoformat(), "sell", 10, 130),
    ), "console_tradebook")
    start = today - timedelta(days=800)
    put_prices(conn, "NIFTY 50", start, today, lambda d: 20000 + (d - start).days * 5)
    put_prices(conn, "ICICIBANK", start, today, lambda d: 900 + (d - start).days * 0.4 + (d.toordinal() % 7))
    return kite


def test_portfolio_page_end_to_end(conn, cfg, today):
    _setup_book(conn, cfg, today)
    md, charts = page.build(conn, cfg, today)
    for heading in ("## Summary", "## Holdings", "## Exposure", "## Risk", "## Capital gains and tax lots",
                    "### Realised by financial year"):
        assert heading in md, heading
    assert "XIRR" in md and "NIFTY 50 price index" in md
    assert "[ICICIBANK](../stocks/ICICIBANK.md)" in md and "Banks" in charts["sectors.svg"]
    assert "Lots turning long-term" in md            # the 330-day-old lot
    assert "Long-term gains that fit" in md          # the 700-day-old lot is in profit
    for svg in charts.values():
        minidom.parseString(svg)
    g = page.gather(conn, cfg, today)
    assert g["reconcile"] == []                      # lots 10 = Kite 10
    sold_fy = g["fy"][tax.current_fy(today - timedelta(days=30))]
    assert sold_fy.ltcg == pytest.approx(300) and sold_fy.stcg == 0     # held 470 days


def test_stock_page_shows_position_and_lots(conn, cfg, today):
    from eqdesk.pages import stock

    _setup_book(conn, cfg, today)
    md, _ = stock.build(conn, cfg, "ICICIBANK", today)
    assert "## Your position" in md and "10 shares" in md
    assert md.count("| yes |") == 1 and "| from " in md
    md2, _ = stock.build(conn, cfg, "SOLD", today)
    assert "## Your position" not in md2


def test_page_without_anything(conn, cfg):
    md, charts = page.build(conn, cfg)
    assert "No holdings stored yet" in md and charts == {}


def test_page_without_tradebook_suggests_import(conn, cfg, today):
    snapshot.store_holdings(conn, FakeKite(today).holdings(), today)
    md, _ = page.build(conn, cfg, today)
    assert "eqdesk import-tradebook" in md and "Capital gains" not in md


def test_brief_has_portfolio_section(conn, cfg, today):
    _setup_book(conn, cfg, today)
    text = brief.build(conn, cfg, gaps={})
    assert "## Portfolio" in text and "Biggest moves: ICICIBANK" in text


def test_cli_import_and_portfolio(project, cfg, tmp_path, capsys, today):
    f = tmp_path / "tb.csv"
    f.write_text(CONSOLE_CSV)
    assert cli.main(["import-tradebook", str(f)]) == 0
    out = capsys.readouterr().out
    assert "3 trades added" in out and "1 non-equity rows skipped" in out
    assert cli.main(["portfolio", "--no-sync"]) == 0
    assert (cfg.reports_dir / "portfolio" / "README.md").exists()


def test_daily_symbols_include_traded(conn, cfg):
    from eqdesk.datalayer import run

    trades.import_rows(conn, trade_rows(("GONE", "2020-01-06", "buy", 1, 1)), "console_tradebook")
    assert "GONE" in run.data_symbols(conn, cfg)


def test_doctor_reads_t1_basis(cfg, today):
    from eqdesk import doctor

    d = doctor.Doctor(cfg, kite=FakeKite(today), bse=None)
    status, detail = d._kite_holdings()
    assert status == "PASS" and "quantity + t1_quantity" in detail and "ICICIBANK" not in detail
    assert d._kite_positions()[0] == "PASS"


def test_migration_applied(conn):
    assert conn.execute("PRAGMA user_version").fetchone()[0] == max(db._migrations())[0]
    assert conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 0
