"""Macro event dates: your macro_events.yaml, an estimated India CPI rule, and FRED release dates."""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from ..config import IST

FRED_URL = "https://api.stlouisfed.org/fred/release/dates"
USER_AGENT = "eqdesk/0.1 (personal research tool)"


def configured_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for e in events:
        d = e.get("date")
        if isinstance(d, str):
            d = date.fromisoformat(d)
        if not isinstance(d, date):
            continue
        kind = str(e.get("kind") or "other")
        out.append({
            "event_date": d,
            "event_time": str(e["time"]) if e.get("time") else None,
            "kind": kind,
            "title": str(e.get("title") or kind),
            "detail": e.get("detail"),
            "source": "macro_events.yaml",
            "estimated": 1 if e.get("estimated") else 0,
        })
    return out


def _roll_to_working_day(d: date, holidays: set[date]) -> date:
    while d.weekday() >= 5 or d in holidays:
        d += timedelta(days=1)
    return d


def estimated_cpi_india(since: date, until: date, release_day: int, release_time: str,
                        holidays: list[str]) -> list[dict[str, Any]]:
    """India CPI on `release_day` of each month (rolled past weekends/holidays), marked estimated."""
    hol = {date.fromisoformat(h) for h in holidays}
    out = []
    y, m = since.year, since.month
    while True:
        d = _roll_to_working_day(date(y, m, release_day), hol)
        if date(y, m, 1) > until:
            break
        if since <= d <= until:
            prev = (date(y, m, 1) - timedelta(days=1)).strftime("%b")
            out.append({
                "event_date": d,
                "event_time": release_time,
                "kind": "cpi_in",
                "title": f"India CPI ({prev})",
                "detail": "Estimated from the 12th-of-month rule; confirm against MoSPI's release calendar.",
                "source": "rule",
                "estimated": 1,
            })
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def et_to_ist(d: date, hhmm: str) -> tuple[date, str]:
    h, mi = (int(x) for x in hhmm.split(":"))
    et = datetime(d.year, d.month, d.day, h, mi, tzinfo=ZoneInfo("America/New_York"))
    ist = et.astimezone(IST)
    return ist.date(), ist.strftime("%H:%M")


def fred_release_dates(api_key: str, release_id: int, since: date, until: date,
                       opener=urllib.request.urlopen) -> list[date]:
    params = {
        "release_id": release_id,
        "api_key": api_key,
        "file_type": "json",
        "realtime_start": since.isoformat(),
        "realtime_end": "9999-12-31",
        "include_release_dates_with_no_data": "true",
        "sort_order": "asc",
        "limit": 100,
    }
    req = urllib.request.Request(FRED_URL + "?" + urllib.parse.urlencode(params),
                                 headers={"User-Agent": USER_AGENT})
    with opener(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    out = []
    for row in data.get("release_dates", []):
        d = date.fromisoformat(row["date"])
        if since <= d <= until:
            out.append(d)
    return sorted(set(out))


def fred_events(api_key: str, releases: list[dict], since: date, until: date,
                opener=urllib.request.urlopen) -> list[dict[str, Any]]:
    out = []
    for rel in releases:
        for d in fred_release_dates(api_key, int(rel["release_id"]), since, until, opener=opener):
            ist_date, ist_time = et_to_ist(d, rel.get("time_et", "08:30"))
            out.append({
                "event_date": ist_date,
                "event_time": ist_time,
                "kind": rel["kind"],
                "title": rel["title"],
                "detail": f"FRED release {rel['release_id']}",
                "source": "fred",
                "estimated": 0,
            })
    return out
