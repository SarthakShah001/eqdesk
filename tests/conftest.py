"""Fakes for Kite and BSE, shaped like the real responses, so tests run offline."""

from __future__ import annotations

import shutil
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from eqdesk import db
from eqdesk.config import IST, load_config, now_ist

REPO = Path(__file__).resolve().parents[1]


def next_weekday(d: date, weekday: int) -> date:
    return d + timedelta(days=(weekday - d.weekday()) % 7 or 7)


class FakeKite:
    """Instruments for NIFTY, BANKNIFTY and HDFCBANK options plus equities; quotes priced off spot."""

    def __init__(self, today: date):
        self.today = today
        self.quote_calls: list[list[str]] = []
        self.history_calls: list[tuple] = []
        self.continuous_calls: list[int] = []
        e1 = next_weekday(today, 1)            # next Tuesday
        e2 = e1 + timedelta(days=7)
        self.expiries = [e1, e2]
        self.monthly = next_weekday(today, 3) + timedelta(days=14)  # a Thursday
        self.spots = {"NSE:NIFTY 50": 24012.0, "NSE:NIFTY BANK": 52480.0, "NSE:HDFCBANK": 1712.0}
        tok = iter(range(1000, 100000))
        rows = []
        rows.append(dict(instrument_token=341249, exchange_token="1333", tradingsymbol="HDFCBANK", name="HDFC BANK",
                         exchange="NSE", segment="NSE", instrument_type="EQ", expiry="", strike=0.0, lot_size=1, tick_size=0.05))
        rows.append(dict(instrument_token=500180 * 256 + 4, exchange_token="500180", tradingsymbol="HDFCBANK", name="HDFC BANK",
                         exchange="BSE", segment="BSE", instrument_type="EQ", expiry="", strike=0.0, lot_size=1, tick_size=0.05))
        rows.append(dict(instrument_token=256265, exchange_token="1001", tradingsymbol="NIFTY 50", name="NIFTY 50",
                         exchange="NSE", segment="INDICES", instrument_type="EQ", expiry="", strike=0.0, lot_size=0, tick_size=0.0))
        rows.append(dict(instrument_token=260105, exchange_token="1016", tradingsymbol="NIFTY BANK", name="NIFTY BANK",
                         exchange="NSE", segment="INDICES", instrument_type="EQ", expiry="", strike=0.0, lot_size=0, tick_size=0.0))
        rows.append(dict(instrument_token=1270529, exchange_token="4963", tradingsymbol="ICICIBANK", name="ICICI BANK",
                         exchange="NSE", segment="NSE", instrument_type="EQ", expiry="", strike=0.0, lot_size=1, tick_size=0.05))
        rows.append(dict(instrument_token=532174 * 256 + 4, exchange_token="532174", tradingsymbol="ICICIBANK", name="ICICI BANK",
                         exchange="BSE", segment="BSE", instrument_type="EQ", expiry="", strike=0.0, lot_size=1, tick_size=0.05))

        def chain(name, expiries, strikes, step):
            for exp in expiries:
                for k in strikes:
                    for typ in ("CE", "PE"):
                        sym = f"{name}{exp:%y%b}{int(k)}{typ}".upper()
                        rows.append(dict(instrument_token=next(tok), exchange_token="", tradingsymbol=sym, name=name,
                                         exchange="NFO", segment="NFO-OPT", instrument_type=typ, expiry=exp,
                                         strike=float(k), lot_size=75, tick_size=0.05))

        rows.append(dict(instrument_token=53505799, exchange_token="", tradingsymbol=f"GOLD{self.monthly:%y%b}FUT".upper(),
                         name="GOLD", exchange="MCX", segment="MCX-FUT", instrument_type="FUT", expiry=self.monthly,
                         strike=0.0, lot_size=1, tick_size=1.0))
        chain("NIFTY", self.expiries, range(23500, 24550, 50), 50)
        chain("BANKNIFTY", [self.monthly], range(51500, 53600, 100), 100)
        chain("HDFCBANK", [self.monthly], range(1600, 1820, 20), 20)
        self.rows = rows

    def instruments(self, exchange=None):
        return [r for r in self.rows if exchange is None or r["exchange"] == exchange]

    def quote(self, keys):
        keys = list(keys)
        self.quote_calls.append(keys)
        out = {}
        for k in keys:
            if k in self.spots:
                out[k] = {"last_price": self.spots[k], "depth": {}}
                continue
            exch, sym = k.split(":", 1)
            row = next(r for r in self.rows if r["exchange"] == exch and r["tradingsymbol"] == sym)
            spot = {"NIFTY": 24012.0, "BANKNIFTY": 52480.0, "HDFCBANK": 1712.0}[row["name"]]
            intrinsic = max(spot - row["strike"], 0) if row["instrument_type"] == "CE" else max(row["strike"] - spot, 0)
            px = round(intrinsic + spot * 0.006, 1)
            out[k] = {"last_price": px, "depth": {"buy": [{"price": px - 0.5}], "sell": [{"price": px + 0.5}]}}
        return out

    def historical_data(self, instrument_token, from_date, to_date, interval, continuous=False, oi=False):
        """Weekday candles; close drifts by token so symbols differ. Mirrors kiteconnect's parsed output."""
        assert interval == "day" and isinstance(from_date, datetime) and (to_date - from_date).days < 2000
        self.history_calls.append((instrument_token, from_date.date(), to_date.date()))
        if continuous:
            self.continuous_calls.append(instrument_token)
        base = 100.0 + (instrument_token % 97)
        out = []
        d = from_date.date()
        while d <= min(to_date.date(), self.today):
            if d.weekday() < 5:
                c = base * (1 + ((d - date(2010, 1, 1)).days % 30) / 1000)
                out.append({"date": datetime(d.year, d.month, d.day, tzinfo=IST), "open": c, "high": c * 1.01,
                            "low": c * 0.99, "close": c, "volume": 1000})
            d += timedelta(days=1)
        return out

    def profile(self):
        return {"user_id": "AB1234", "exchanges": ["NSE", "BSE", "NFO"]}

    def holdings(self):
        return [{"tradingsymbol": "ICICIBANK", "exchange": "NSE", "isin": "INE090A01021", "quantity": 8,
                 "t1_quantity": 2, "collateral_quantity": 0, "average_price": 1100.0, "last_price": 1250.0,
                 "close_price": 1240.0, "pnl": 1500.0, "day_change_percentage": 0.806}]

    def positions(self):
        return {"net": [{"tradingsymbol": "NIFTY24DEC24000CE", "exchange": "NFO", "product": "NRML", "quantity": 75,
                         "average_price": 120.0, "last_price": 131.0, "pnl": 825.0, "realised": 0.0,
                         "unrealised": 825.0, "m2m": 825.0}], "day": []}

    def margins(self, segment=None):
        return {"net": 50000.0, "available": {"cash": 50000.0}}


class _FakeResponse:
    def __init__(self, data):
        import json

        self.text = json.dumps(data) if data is not None else ""

    def raise_for_status(self):
        pass


class FakeSession:
    """Stands in for the bse library's requests session: answers BSE API calls from tests/bse_fixture."""

    def __init__(self):
        from bse_fixture import FakeBseApi

        self.api = FakeBseApi()

    def get(self, url, params=None, timeout=None):
        if "/XBRLFILES/" in url:
            r = _FakeResponse(None)
            r.text = self.api.get_file(url.split("bseindia.com", 1)[1]) or ""
            return r
        name = url.rstrip("/").split("/")[-2]
        return _FakeResponse(self.api.get(name, **(params or {})))


class FakeBSE:
    def __init__(self, today: date):
        self.today = today
        self.market_calls: list = []
        self.session = FakeSession()
        ts = datetime.combine(today, datetime.min.time()).replace(hour=now_ist().hour) - timedelta(hours=2)
        stamp = ts.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-4]

        def ann(newsid, code, name, headline, subcat, critical=0, more=""):
            return {"NEWSID": newsid, "SCRIP_CD": code, "NEWSSUB": f"{name} - {code} - {subcat}", "DT_TM": stamp,
                    "NEWS_DT": stamp, "CRITICALNEWS": critical, "ATTACHMENTNAME": f"{newsid}.pdf", "MORE": more,
                    "HEADLINE": headline, "CATEGORYNAME": None, "NSURL": f"https://www.bseindia.com/x/{code}/",
                    "SLONGNAME": name, "DissemDT": stamp, "SUBCATNAME": subcat}

        self.ann = {
            "500180": [
                ann("a1", 500180, "HDFC BANK LTD.", "Financial results for the quarter ended December 31", "Financial Results", 1),
                ann("a2", 500180, "HDFC BANK LTD.", "Closure of trading window", "Trading Window"),
                ann("a3", 500180, "HDFC BANK LTD.", "Intimation of board meeting to consider financial results",
                    "Board Meeting Intimation"),
            ],
            "532174": [
                ann("b1", 532174, "ICICI BANK LTD.", "Credit rating reaffirmed by CRISIL", "Credit Rating"),
            ],
        }
        rdate = (today + timedelta(days=3)).strftime("%d %b %Y")
        self.results = [
            {"scrip_Code": "500180", "short_name": "HDFCBANK", "Long_Name": "HDFC BANK LTD.", "meeting_date": rdate, "URL": ""},
            {"scrip_Code": "521070", "short_name": "ALOKTEXT", "Long_Name": "ALOK INDUSTRIES LTD.", "meeting_date": rdate, "URL": ""},
        ]
        exd = today + timedelta(days=5)
        self.snapshot_calls: list[str] = []
        self.actions_rows = [
            {"scrip_code": 532174, "short_name": "ICICIBANK", "Ex_date": exd.strftime("%d %b %Y"),
             "Purpose": "Interim Dividend - Rs. - 5.0000", "RD_Date": exd.strftime("%d %b %Y"), "exdate": exd.strftime("%Y%m%d"),
             "long_name": "ICICI BANK LTD."},
        ]

    def announcements(self, page_no=1, from_date=None, to_date=None, segment="equity", scripcode=None,
                      category="-1", subcategory="-1"):
        if scripcode is None:      # whole market, 2 rows a page so paging is exercised
            self.market_calls.append((page_no, from_date))
            rows = [r for v in self.ann.values() for r in v] + [
                {**self.ann["500180"][1], "NEWSID": "z9", "SCRIP_CD": 999999, "SLONGNAME": "BSE ONLY LTD"}]
            return {"Table": rows[(page_no - 1) * 2: page_no * 2], "Table1": [{"ROWCNT": len(rows)}]}
        rows = self.ann.get(str(scripcode), [])
        return {"Table": rows if page_no == 1 else [], "Table1": [{"ROWCNT": len(rows)}]}

    def resultCalendar(self, from_date=None, to_date=None, scripcode=None):
        return self.results

    def actions(self, segment="equity", from_date=None, to_date=None, by_date="ex", scripcode=None, sector="", purpose_code=None):
        if scripcode is None:
            return self.actions_rows
        return self.history_actions.get(str(scripcode), [])

    def resultsSnapshot(self, scripcode):
        self.snapshot_calls.append(str(scripcode))
        return {
            "currency_unit": "in Cr.", "periods": ["Sep-26", "Jun-26", "FY25-26"],
            "results_in_crores": {"fields": ["title", "Sep-26", "Jun-26", "FY25-26"], "data": [
                ["Revenue", "2,883.00", "2,650.00", "8,617.00"],
                ["Net Profit", "657.00", "691.00", "1,960.00"],
                ["EPS", "0.72", "0.76", "2.22"],
                ["OPM %", "27.89", "31.17", "--"],
                ["P/E", "97.09", "103.05", "--"]]},
            "results_in_millions": {"fields": [], "data": []},
            "period_links": [],
        }

    history_actions = {
        "500180": [
            {"scrip_code": 500180, "short_name": "HDFCBANK", "Ex_date": "17 May 2019", "Purpose": "Dividend - Rs. - 15.0000",
             "RD_Date": "", "exdate": "20190517", "long_name": "HDFC BANK LTD."},
            {"scrip_code": 500180, "short_name": "HDFCBANK", "Ex_date": "19 Sep 2019", "Purpose": "Stock  Split From Rs.2/- to Rs.1/-",
             "RD_Date": "20 Sep 2019", "exdate": "20190919", "long_name": "HDFC BANK LTD."},
        ],
    }

    def getScripCode(self, name):
        raise ValueError(f"Could not find scrip code for {name}")


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A throwaway project root with the real settings and example configs, no secrets."""
    root = tmp_path / "proj"
    (root / "config").mkdir(parents=True)
    shutil.copy(REPO / "config" / "settings.yaml", root / "config" / "settings.yaml")
    shutil.copy(REPO / "config" / "watchlist.example.yaml", root / "config" / "watchlist.yaml")
    (root / "config" / "watchlist.yaml").write_text("watchlist:\n  - symbol: HDFCBANK\n  - symbol: INFY\n")
    shutil.copy(REPO / "config" / "macro_events.example.yaml", root / "config" / "macro_events.yaml")
    shutil.copy(REPO / ".env.example", root / ".env.example")
    for var in ("KITE_API_KEY", "KITE_API_SECRET", "ANTHROPIC_API_KEY", "FRED_API_KEY", "KITE_REDIRECT_URL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("EQDESK_ROOT", str(root))
    return root


@pytest.fixture
def cfg(project):
    return load_config(project)


@pytest.fixture
def conn(cfg):
    c = db.connect(cfg.db_path)
    yield c
    c.close()


@pytest.fixture
def today():
    return now_ist().date()


@pytest.fixture(autouse=True)
def no_network_feeds(monkeypatch):
    """The default settings list real RSS feeds: tests never fetch them (a test may pass its own opener)."""
    from eqdesk.sources import rss

    real = rss.fetch

    def fetch(url, opener=None):
        if opener is not None:
            return real(url, opener=opener)
        return b"<rss><channel></channel></rss>"

    monkeypatch.setattr(rss, "fetch", fetch)


@pytest.fixture(autouse=True)
def no_network_globaldata(monkeypatch):
    """Outlook sources never go to the network in tests unless a test passes its own opener."""
    import urllib.request

    from eqdesk.sources import globaldata

    real = globaldata.get_text

    def get_text(url, opener=None, timeout=60):
        if opener is None or opener is urllib.request.urlopen:
            raise OSError("network disabled in tests")
        return real(url, opener, timeout)

    monkeypatch.setattr(globaldata, "get_text", get_text)


@pytest.fixture
def market(conn):
    """The synthetic market of tests/test_studies.py (research and outlook tests)."""
    from test_studies import build_market

    return build_market(conn)
