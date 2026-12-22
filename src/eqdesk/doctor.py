"""`eqdesk doctor`: check the live data sources and the assumptions the code makes about them.

Run it on the machine that has your keys. Each check prints PASS, WARN, FAIL
or SKIP with what it saw. The report goes to reports/doctor.md. It contains
no keys or tokens, and holdings appear only as a count, so it can be shared
for debugging.
"""

from __future__ import annotations

import time
import traceback
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable

from . import db
from .config import Config, now_ist
from .sources import bse as bse_src
from .sources import kite as kite_src

# Well-known BSE scrip codes, used to test that Kite's BSE exchange_token is the scrip code.
KNOWN_BSE_CODES = {"RELIANCE": "500325", "HDFCBANK": "500180", "INFY": "500209", "TCS": "532540"}


@dataclass
class Result:
    name: str
    status: str      # PASS | WARN | FAIL | SKIP
    detail: str


class Doctor:
    def __init__(self, cfg: Config, kite=None, bse=None, http_head: Callable[[str], int] | None = None, opener=None):
        self.cfg = cfg
        self.opener = opener or urllib.request.urlopen
        self.kite = kite
        self.bse = bse
        self.http_head = http_head or _head
        self.results: list[Result] = []
        self.instruments: dict[str, list[dict]] = {}

    # ------------------------------------------------------------ runner

    def check(self, name: str, fn: Callable[[], tuple[str, str]], needs: str | None = None) -> None:
        if needs == "kite" and self.kite is None:
            self.results.append(Result(name, "SKIP", "no Kite session"))
            return
        if needs == "bse" and self.bse is None:
            self.results.append(Result(name, "SKIP", "BSE client unavailable"))
            return
        try:
            status, detail = fn()
        except Exception as exc:
            tb = traceback.extract_tb(exc.__traceback__)[-1]
            status, detail = "FAIL", f"{type(exc).__name__}: {exc} (at {tb.name}:{tb.lineno})"
        self.results.append(Result(name, status, detail))

    def run(self) -> list[Result]:
        c = self.cfg
        self.check("config: Kite keys in .env", lambda: (
            ("PASS", "KITE_API_KEY and KITE_API_SECRET set") if c.secrets.kite_api_key and c.secrets.kite_api_secret
            else ("FAIL", "set KITE_API_KEY and KITE_API_SECRET in .env")))
        self.check("config: watchlist", lambda: (
            ("PASS", f"{len(c.watchlist)} symbols") if c.watchlist else ("WARN", "config/watchlist.yaml is empty")))
        self.check("config: macro dates", lambda: (
            ("PASS", f"{len(c.macro_events)} events") if c.macro_events
            else ("WARN", "config/macro_events.yaml has no RBI/FOMC dates yet")))
        self.check("config: LLM", lambda: ("PASS", f"on, model {c.get('llm.model')}") if c.get("llm.enabled")
                   else ("PASS", "off (no API spend)"))
        self.check("kite: session", self._kite_session)
        self.check("kite: profile", self._kite_profile, "kite")
        self.check("kite: instruments", self._kite_instruments, "kite")
        self.check("kite: BSE exchange_token is the BSE scrip code", self._kite_bse_codes, "kite")
        self.check("kite: index quote", self._kite_quote, "kite")
        self.check("kite: option depth (needs market hours)", self._kite_option_depth, "kite")
        self.check("kite: historical candles", self._kite_history, "kite")
        self.check("kite: holdings", self._kite_holdings, "kite")
        self.check("kite: positions and cash", self._kite_positions, "kite")
        self.check("bse: announcements", self._bse_announcements, "bse")
        self.check("bse: attachment link opens", self._bse_attachment, "bse")
        self.check("bse: results calendar", self._bse_results, "bse")
        self.check("bse: corporate action history", self._bse_actions_history, "bse")
        self.check("bse: results snapshot", self._bse_snapshot, "bse")
        self.check("prices: split/bonus adjustment in stored candles", self._adjustments)
        self.check("fred: release dates", self._fred)
        self.check("calendar: NSE holidays for the coming year", self._holidays)
        self.check("outlook: Cboe daily files", self._cboe)
        self.check("outlook: US Treasury yields", self._treasury)
        self.check("outlook: NSDL FPI report", self._nsdl)
        self.check("outlook: world economic calendar", self._world_calendar)
        return self.results

    # ------------------------------------------------------------ outlook sources

    def _holidays(self):
        from . import sessions

        w = sessions.coverage_warning(self.cfg, now_ist().date())
        return ("WARN", w) if w else ("PASS", f"{len(self.cfg.market_holidays)} configured")

    def _cboe(self):
        from .sources import globaldata as gd

        rows = gd.parse_cboe(gd.get_text(gd.CBOE_URL.format(name="SPX"), self.opener))
        age = (now_ist().date() - datetime.fromisoformat(rows[-1][0]).date()).days
        return ("PASS" if age <= 5 else "WARN", f"S&P 500 {rows[-1][1]:,.2f} on {rows[-1][0]} ({len(rows):,} days)")

    def _treasury(self):
        from .sources import globaldata as gd

        y = now_ist().year
        rows = gd.parse_treasury(gd.get_text(gd.TREASURY_URL.format(year=y), self.opener))
        ten = [r for r in rows if r[1] == "10Y"]
        if not ten:
            return "FAIL", "no 10-year yields parsed: the Treasury file layout may have changed"
        last = max(ten)
        return "PASS", f"10-year {last[2]}% on {last[0]}"

    def _nsdl(self):
        from .sources import globaldata as gd

        rep = gd.parse_nsdl(gd.get_text(gd.NSDL_URL, self.opener))
        eq = next((r for r in rep["flows"] if r[0] == "Equity" and r[1] == "Sub-total"), None)
        if not rep["date"] or not eq:
            return "FAIL", "no equity rows parsed: the NSDL page layout may have changed"
        return "PASS", f"{rep['date']}: FPI equity net {eq[4]:,.0f} cr; {len(rep['derivatives'])} derivative rows"

    def _world_calendar(self):
        from .sources import globaldata as gd

        ev = gd.parse_calendar(gd.get_text(gd.CALENDAR_URL, self.opener))
        high = sum(1 for e in ev if e["impact"] == "High")
        return ("PASS" if ev else "WARN"), f"{len(ev)} events this week, {high} high-impact (forecasts only, no actuals)"

    # ------------------------------------------------------------ kite

    def _kite_session(self):
        s = kite_src.load_session(self.cfg)
        if not s:
            return "FAIL", "no valid session today: run `eqdesk login`"
        return "PASS", f"valid until {s['expires_at'][:16]}"

    def _kite_profile(self):
        p = self.kite.profile()
        uid = str(p.get("user_id") or "")
        return "PASS", f"user {uid[:2]}***, exchanges {','.join(p.get('exchanges') or [])}"

    def _inst(self, exch: str) -> list[dict]:
        if exch not in self.instruments:
            self.instruments[exch] = self.kite.instruments(exch)
        return self.instruments[exch]

    def _kite_instruments(self):
        counts = {e: len(self._inst(e)) for e in ("NSE", "BSE", "NFO")}
        nifty_idx = any(r["tradingsymbol"] == "NIFTY 50" for r in self._inst("NSE"))
        nifty_opts = sum(1 for r in self._inst("NFO") if r.get("name") == "NIFTY" and r.get("instrument_type") == "CE")
        status = "PASS" if nifty_idx and nifty_opts else "FAIL"
        return status, f"{counts}; NIFTY 50 index {'found' if nifty_idx else 'MISSING'}; {nifty_opts} NIFTY calls"

    def _kite_bse_codes(self):
        bse_rows = {r["tradingsymbol"]: str(r.get("exchange_token")) for r in self._inst("BSE")
                    if r["tradingsymbol"] in KNOWN_BSE_CODES}
        seen = {s: (bse_rows.get(s), code) for s, code in KNOWN_BSE_CODES.items()}
        ok = [s for s, (got, want) in seen.items() if got == want]
        detail = ", ".join(f"{s}: kite={got} bse={want}" for s, (got, want) in seen.items())
        if len(ok) == len(KNOWN_BSE_CODES):
            return "PASS", detail
        return ("WARN" if ok else "FAIL"), detail + " (codes will fall back to BSE search)"

    def _kite_quote(self):
        q = self.kite.quote(["NSE:NIFTY 50", "NSE:NIFTY BANK"])
        lp = {k: v.get("last_price") for k, v in q.items()}
        return ("PASS" if all(lp.values()) else "FAIL"), str(lp)

    def _kite_option_depth(self):
        spot = self.kite.quote(["NSE:NIFTY 50"])["NSE:NIFTY 50"]["last_price"]
        today = now_ist().date().isoformat()
        calls = [r for r in self._inst("NFO") if r.get("name") == "NIFTY" and r.get("instrument_type") == "CE"
                 and str(r.get("expiry"))[:10] >= today]
        exp = min(str(r["expiry"])[:10] for r in calls)
        atm = min((r for r in calls if str(r["expiry"])[:10] == exp), key=lambda r: abs(float(r["strike"]) - spot))
        time.sleep(1.0)
        q = self.kite.quote([f"NFO:{atm['tradingsymbol']}"])[f"NFO:{atm['tradingsymbol']}"]
        depth = q.get("depth") or {}
        bid = (depth.get("buy") or [{}])[0].get("price") or 0
        ask = (depth.get("sell") or [{}])[0].get("price") or 0
        detail = f"{atm['tradingsymbol']}: bid {bid}, ask {ask}, ltp {q.get('last_price')}"
        if bid > 0 and ask > 0:
            return "PASS", detail + " (implied moves use the mid)"
        return "WARN", detail + " (no live depth: outside market hours, implied moves fall back to LTP)"

    def _kite_history(self):
        token = next(r["instrument_token"] for r in self._inst("NSE") if r["tradingsymbol"] == "NIFTY 50")
        end = datetime.combine(now_ist().date(), datetime.max.time().replace(microsecond=0))
        candles = self.kite.historical_data(token, end - timedelta(days=14), end, "day")
        if not candles:
            return "FAIL", "no candles returned (is the historical data add-on part of your plan?)"
        last = candles[-1]
        return "PASS", f"{len(candles)} daily candles, last {str(last['date'])[:10]} close {last['close']}"

    def _kite_holdings(self):
        h = self.kite.holdings()
        fields = sorted({k for row in h for k in row})
        need = {"tradingsymbol", "quantity", "average_price", "last_price", "close_price", "isin"}
        missing = sorted(need - set(fields))
        # Which quantity does Kite's own P&L use? Tells whether T1 shares sit inside `quantity`.
        basis = "no T1 shares to tell"
        votes = {"quantity + t1_quantity": 0, "quantity": 0}
        for r in h:
            t1, q = float(r.get("t1_quantity") or 0), float(r.get("quantity") or 0)
            diff = float(r.get("last_price") or 0) - float(r.get("average_price") or 0)
            if t1 > 0 and abs(diff) > 0.01 and r.get("pnl") is not None:
                with_t1, without = diff * (q + t1), diff * q
                pnl = float(r["pnl"])
                votes["quantity + t1_quantity" if abs(pnl - with_t1) < abs(pnl - without) else "quantity"] += 1
        if any(votes.values()):
            basis = max(votes, key=votes.get) + f" ({sum(votes.values())} holdings with T1 shares)"
        detail = f"{len(h)} holdings (symbols not shown); Kite P&L basis: {basis}"
        if missing:
            return "WARN", detail + f"; missing fields {missing}"
        if basis.startswith("quantity ("):
            return "WARN", detail + "; eqdesk adds t1_quantity to quantity, so T1 shares may be counted twice"
        return "PASS", detail

    def _kite_positions(self):
        p = self.kite.positions()
        net = p.get("net", []) if isinstance(p, dict) else []
        m = self.kite.margins("equity")
        has_net = isinstance(m, dict) and "net" in m
        return ("PASS" if has_net else "WARN"), (f"{len(net)} net positions; equity margins "
                                                 + ("carry 'net'" if has_net else f"lack 'net' (keys {sorted(m)[:8]})"))

    # ------------------------------------------------------------ bse

    def _bse_announcements(self):
        today = now_ist().date()
        rows = bse_src.fetch_announcements(self.bse, "500180", today - timedelta(days=30), today, max_pages=2)
        if not rows:
            return "WARN", "no HDFCBANK announcements in 30 days (unusual; check the endpoint)"
        keys = sorted(rows[0].keys())
        need = {"NEWSID", "SCRIP_CD", "HEADLINE", "ATTACHMENTNAME", "DissemDT", "SUBCATNAME"}
        missing = need - set(keys)
        self._ann_rows = rows
        xbrl_keys = [k for k in keys if "xbrl" in k.lower() or "xml" in k.lower()]
        detail = f"{len(rows)} rows; fields: {', '.join(keys)}; xbrl/xml-looking fields: {xbrl_keys or 'none'}"
        return ("FAIL" if missing else "PASS"), (f"missing {sorted(missing)}; " if missing else "") + detail

    def _bse_attachment(self):
        rows = getattr(self, "_ann_rows", None)
        if not rows:
            return "SKIP", "no announcements to test"
        row = next((r for r in rows if (r.get("ATTACHMENTNAME") or "").strip()), None)
        if not row:
            return "WARN", "no announcement with an attachment"
        url = bse_src.normalise_announcement(row)["attachment_url"]
        code = self.http_head(url)
        if code == 200:
            return "PASS", f"{url} -> 200"
        alt = url.replace("/AttachLive/", "/AttachHis/")
        code2 = self.http_head(alt)
        return ("WARN" if code2 == 200 else "FAIL"), f"AttachLive -> {code}, AttachHis -> {code2}"

    def _bse_results(self):
        today = now_ist().date()
        rows = bse_src.fetch_result_calendar(self.bse, today, today + timedelta(days=14))
        keys = sorted(rows[0].keys()) if rows else []
        return ("PASS" if rows else "WARN"), f"{len(rows)} results dates in 14 days; fields: {', '.join(keys)}"

    def _bse_actions_history(self):
        rows = self.bse.actions(from_date=datetime(2015, 1, 1), to_date=datetime.combine(now_ist().date(), datetime.min.time()),
                                by_date="ex", scripcode="500180") or []
        dates = sorted(d for d in (bse_src.parse_day(r.get("exdate")) or bse_src.parse_day(r.get("Ex_date")) for r in rows) if d)
        if not dates:
            return "FAIL", "no past actions for HDFCBANK since 2015: the endpoint may only list forthcoming actions"
        old = dates[0] < now_ist().date() - timedelta(days=365)
        return ("PASS" if old else "WARN"), f"{len(rows)} actions, earliest ex-date {dates[0]}" + (
            "" if old else " (no history older than a year: corporate_actions will only fill going forward)")

    def _bse_snapshot(self):
        snap = self.bse.resultsSnapshot("500180")
        block = snap.get("results_in_crores") or {}
        titles = [r[0] for r in block.get("data") or []]
        return ("PASS" if titles else "FAIL"), f"unit {snap.get('currency_unit')!r}, periods {snap.get('periods')}, rows {titles}"

    # ------------------------------------------------------------ local data

    def _adjustments(self):
        conn = db.connect(self.cfg.db_path)
        rows = conn.execute("SELECT status, COUNT(*) n FROM price_adjustments GROUP BY status").fetchall()
        if not rows:
            return "SKIP", "no splits/bonuses checked yet (run `eqdesk sync prices` and `eqdesk sync actions` first)"
        counts = {r["status"]: r["n"] for r in rows}
        status = "WARN" if counts.get("unclear") else "PASS"
        return status, f"{counts} (applied = Kite candles were raw around the ex-date; already_adjusted = Kite had adjusted them)"

    def _fred(self):
        if not self.cfg.secrets.fred_api_key:
            return "SKIP", "FRED_API_KEY not set (optional)"
        from .sources import macro

        today = now_ist().date()
        d = macro.fred_release_dates(self.cfg.secrets.fred_api_key, 10, today, today + timedelta(days=60))
        return ("PASS" if d else "WARN"), f"US CPI dates next 60 days: {[x.isoformat() for x in d]}"


def _head(url: str) -> int:
    req = urllib.request.Request(url, method="HEAD", headers={
        "User-Agent": "Mozilla/5.0", "Referer": "https://www.bseindia.com/"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def report(results: list[Result]) -> str:
    lines = [f"# eqdesk doctor, {now_ist().strftime('%d %b %Y %H:%M')} IST", "",
             "| Check | Result | Detail |", "|---|---|---|"]
    for r in results:
        lines.append(f"| {r.name} | {r.status} | {r.detail.replace('|', '/')} |")
    counts = {s: sum(1 for r in results if r.status == s) for s in ("PASS", "WARN", "FAIL", "SKIP")}
    lines += ["", " · ".join(f"{k} {v}" for k, v in counts.items()), ""]
    return "\n".join(lines)
