"""Free, published daily data for the outlook: Cboe index files, US Treasury yields, FRED (with a key),
NSDL's daily FPI report and the Fair Economy world calendar feed. Fetchers take an `opener` so tests
pass canned answers; parsers are pure functions of the text."""

from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import re
import urllib.parse
import urllib.request
from datetime import datetime

USER_AGENT = "eqdesk/0.1 (personal research tool)"
CBOE_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/{name}_History.csv"
TREASURY_URL = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/"
                "{year}/all?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv")
FRED_URL = "https://api.stlouisfed.org/fred/series/observations"
NSDL_URL = "https://www.fpi.nsdl.co.in/web/Reports/Latest.aspx"
CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"


def get_text(url: str, opener=urllib.request.urlopen, timeout: float = 60) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with opener(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def _us_date(s: str) -> str:
    return datetime.strptime(s.strip(), "%m/%d/%Y").date().isoformat()


# ---------------------------------------------------------------- Cboe


def parse_cboe(text: str) -> list[tuple[str, float]]:
    """(date, close) from a Cboe daily index file: 'DATE,CLOSE' or 'DATE,OPEN,HIGH,LOW,CLOSE'."""
    rows = list(csv.reader(io.StringIO(text.strip())))
    if not rows or rows[0][0].strip().upper() != "DATE":
        raise ValueError("not a Cboe daily file")
    out = []
    for r in rows[1:]:
        if len(r) < 2 or not r[-1].strip():
            continue
        try:
            out.append((_us_date(r[0]), float(r[-1])))
        except ValueError:
            continue
    return out


# ---------------------------------------------------------------- US Treasury

TENORS = {"3 Mo": "3M", "2 Yr": "2Y", "5 Yr": "5Y", "10 Yr": "10Y", "30 Yr": "30Y"}


def parse_treasury(text: str) -> list[tuple[str, str, float]]:
    """(date, tenor, yield %) from the Treasury's daily par yield curve CSV."""
    out = []
    for r in csv.DictReader(io.StringIO(text.strip())):
        d = r.get("Date")
        if not d:
            continue
        for col, tenor in TENORS.items():
            v = (r.get(col) or "").strip()
            if v:
                out.append((_us_date(d), tenor, float(v)))
    return out


# ---------------------------------------------------------------- FRED (needs a free key)


def fred_observations(series: str, api_key: str, start: str, opener=urllib.request.urlopen) -> list[tuple[str, float]]:
    q = urllib.parse.urlencode({"series_id": series, "api_key": api_key, "file_type": "json",
                                "observation_start": start})
    data = json.loads(get_text(f"{FRED_URL}?{q}", opener=opener, timeout=30))
    return [(o["date"], float(o["value"])) for o in data.get("observations", []) if o.get("value") not in (None, ".", "")]


# ---------------------------------------------------------------- NSDL FPI daily report


def _num(s: str) -> float | None:
    s = s.replace(",", "").replace("Rs.", "").strip()
    if not s:
        return None
    neg = s.startswith("(") and s.endswith(")")
    try:
        v = float(s.strip("()"))
    except ValueError:
        return None
    return -v if neg else v


def _cells(row: str) -> list[str]:
    return [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", c))).strip()
            for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)]


def parse_nsdl(text: str) -> dict:
    """{'date', 'flows': [(segment, route, buy, sell, net_inr, net_usd)], 'derivatives': [(product, 6 numbers)]}.

    Rows carry fewer cells when the date or segment repeats from the row above (merged cells)."""
    rows = [_cells(r) for r in re.findall(r"<tr[^>]*>(.*?)</tr>", text, re.S)]
    out = {"date": None, "flows": [], "derivatives": []}
    date_re = re.compile(r"^\d{2}-[A-Za-z]{3}-\d{4}$")
    section, segment = None, None
    for c in rows:
        if not c or not any(c):
            continue
        if c[0].startswith("Reporting Date"):
            section = "derivatives" if any("Derivative" in x for x in c) else "flows"
            continue
        if c[0].startswith("No. of Contracts"):
            continue
        if date_re.match(c[0]):
            d = datetime.strptime(c[0], "%d-%b-%Y").date().isoformat()
            out["date"] = out["date"] or d
            c = c[1:]
        if section == "flows":
            nums = [_num(x) for x in c]
            k = next((i for i, v in enumerate(nums) if v is not None), None)
            if k is None or k == 0 and c[0] != "Total":
                continue
            labels = c[:k]
            vals = nums[k:k + 4]
            if c[0] == "Total":
                segment, route = "Total", "Total"
            elif len(labels) >= 2:
                segment, route = labels[0], labels[1]
            elif len(labels) == 1 and segment:
                route = labels[0]
            else:
                continue
            if len(vals) == 4:
                out["flows"].append((segment, route, *vals))
        elif section == "derivatives" and c:
            nums = [_num(x) for x in c[1:7]]
            if len(nums) == 6 and all(v is not None for v in nums):
                out["derivatives"].append((c[0], *nums))
    return out


# ---------------------------------------------------------------- world economic calendar


def parse_calendar(text: str, source: str = "fair_economy") -> list[dict]:
    out = []
    for e in json.loads(text):
        at, title = e.get("date"), (e.get("title") or "").strip()
        if not at or not title:
            continue
        cid = hashlib.sha1(f"{e.get('country')}|{title}|{at}".encode()).hexdigest()[:16]
        out.append({"id": f"{source}:{cid}", "at": at, "country": e.get("country"), "title": title,
                    "impact": e.get("impact"), "forecast": e.get("forecast") or None,
                    "previous": e.get("previous") or None, "source": source})
    return out
