"""BSE's own JSON API (api.bseindia.com/BseIndiaAPI/api/<Name>/w), for data the
`bse` library has no method for: full results history, company header stats,
shareholding summary and peer tables.

Requests go through the `bse` library's HTTP session, which carries the
headers BSE expects (plain requests get 403). This is BSE, not NSE.

Endpoints and parameters were read from BSE's own site scripts in Dec 2026.
BSE changes them without notice: every caller treats an error or an empty
answer as a data gap, never as zero.
"""

from __future__ import annotations

import json
import time
from typing import Any, Protocol

BASE = "https://api.bseindia.com/BseIndiaAPI/api/"
SITE = "https://www.bseindia.com"


class BseApiLike(Protocol):
    def get(self, name: str, **params) -> Any: ...

    def get_file(self, path: str) -> str | None: ...


class BseApi:
    def __init__(self, bse, pause: float = 0.35, timeout: float = 30.0):
        self.session = bse.session
        self.pause = pause if hasattr(bse.session, "headers") else 0.0
        self.timeout = timeout
        self._last = 0.0

    def get(self, name: str, **params) -> Any:
        wait = self.pause - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        r = self.session.get(BASE + name + "/w", params=params, timeout=self.timeout)
        self._last = time.monotonic()
        r.raise_for_status()
        text = r.text.strip()
        if not text:
            return None
        d = json.loads(text)
        if isinstance(d, str):          # some endpoints return JSON inside a JSON string
            try:
                d = json.loads(d)
            except ValueError:
                pass
        return d

    def get_file(self, path: str) -> str | None:
        """A filing document on BSE's site (XBRL files are served from www.bseindia.com)."""
        if not path.startswith(("/", SITE + "/")):
            raise ValueError("only BSE paths")
        url = path if path.startswith("http") else SITE + path
        wait = self.pause - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        r = self.session.get(url, timeout=max(self.timeout, 90))
        self._last = time.monotonic()
        r.raise_for_status()
        return r.text or None


# ------------------------------------------------------------------ endpoint wrappers


def results_detailed(api: BseApiLike, code: str, qid: str) -> list[dict]:
    """Standalone results for one period, one line item per row (values in Rs million)."""
    d = api.get("Corp_detailedResult_Transpose_ng", Scrip_cd=code, Qtr=qid)
    return (d or {}).get("table1") or [] if isinstance(d, dict) else []


def results_consolidated(api: BseApiLike, code: str, qid: str, name: str = "") -> list[dict]:
    d = api.get("Corp_BSEDnBResults_SEBI_Consolidated_Res_ng", type1="c", strtype=qid, strscripcd=code,
                strscripname=name, strresultType="", action="show")
    return d if isinstance(d, list) else []


def results_summary(api: BseApiLike, code: str) -> dict:
    """Last two quarters and last FY in crore (BSE's own summary). Used to check units."""
    d = api.get("TabResults_PAR", scripcode=code, tabtype="RESULTS")
    return d if isinstance(d, dict) else {}


def header(api: BseApiLike, code: str) -> dict:
    """Industry, sector, face value and BSE's P/E, P/B, ROE."""
    d = api.get("ComHeadernew", quotetype="", scripcode=code, seriesid="")
    return d if isinstance(d, dict) else {}


def trading(api: BseApiLike, code: str) -> dict:
    """Market cap (full and free float, Rs crore) and turnover."""
    d = api.get("StockTrading", flag="", quotetype="EQ", scripcode=code)
    return d if isinstance(d, dict) else {}


def shareholding(api: BseApiLike, code: str) -> list[dict]:
    """Promoter / public split for the last three quarters."""
    d = api.get("TabResults_SHP", scripcode=code)
    return d if isinstance(d, list) else []


def peers(api: BseApiLike, code: str) -> list[dict]:
    """BSE's peer group for the stock (itself first), with latest-quarter figures and holdings."""
    d = api.get("EQPeerGp", scripcode=code, scripcomare="")
    return (d or {}).get("Table") or [] if isinstance(d, dict) else []


def integrated_filings(api: BseApiLike, code: str) -> list[dict]:
    """The company's integrated financial filings (SEBI XBRL, Mar 2025 on): one row per period and basis,
    with Quarter_Name ('Consolidated-Sep-Hly-2026'), filing_date_time, revised_date_time and xbrlurl."""
    d = api.get("Integratedfinancedata", scripcode=code)
    return (d or {}).get("Table") or [] if isinstance(d, dict) else []
