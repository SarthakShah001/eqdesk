"""BSE corporate data through the unofficial `bse` library (api.bseindia.com).

Used for: corporate announcements (filings), the results calendar and
corporate actions. Announcements are fetched per scrip code, since the
whole-market feed runs to 2,000+ items a day.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from typing import Any, Protocol

from ..config import IST

ATTACHMENT_BASE = "https://www.bseindia.com/xml-data/corpfiling/AttachLive/"


class BseLike(Protocol):
    def announcements(self, page_no: int = 1, from_date=None, to_date=None, segment="equity",
                      scripcode=None, category="-1", subcategory="-1") -> dict: ...
    def resultCalendar(self, from_date=None, to_date=None, scripcode=None) -> list[dict]: ...
    def actions(self, segment="equity", from_date=None, to_date=None, by_date="ex",
                scripcode=None, sector="", purpose_code=None) -> list[dict]: ...
    def getScripCode(self, scripname: str) -> str: ...


def open_client(download_dir: Path):
    from bse import BSE

    download_dir.mkdir(parents=True, exist_ok=True)
    return BSE(download_folder=str(download_dir))


# ---------------------------------------------------------------- announcements


def fetch_announcements(bse: BseLike, scrip_code: str, since: date, until: date,
                        max_pages: int = 10) -> list[dict]:
    items: list[dict] = []
    page = 1
    while page <= max_pages:
        data = bse.announcements(
            page_no=page,
            from_date=datetime.combine(since, datetime.min.time()),
            to_date=datetime.combine(until, datetime.min.time()),
            scripcode=str(scrip_code),
        )
        table = data.get("Table") or []
        items.extend(table)
        total = ((data.get("Table1") or [{}])[0] or {}).get("ROWCNT") or 0
        if not table or len(items) >= int(total):
            break
        page += 1
    return items


def _parse_bse_dt(v: str | None) -> datetime | None:
    if not v:
        return None
    v = v.strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%d %b %Y", "%Y%m%d"):
        try:
            return datetime.strptime(v, fmt).replace(tzinfo=IST)
        except ValueError:
            continue
    return None


def normalise_announcement(raw: dict) -> dict[str, Any]:
    """Map a BSE announcement row onto the filings table's columns."""
    published = (_parse_bse_dt(raw.get("DissemDT")) or _parse_bse_dt(raw.get("NEWS_DT"))
                 or _parse_bse_dt(raw.get("DT_TM")))
    attachment = (raw.get("ATTACHMENTNAME") or "").strip()
    return {
        "id": f"bse:{raw['NEWSID']}",
        "source": "bse",
        "bse_code": str(raw.get("SCRIP_CD") or "") or None,
        "company": (raw.get("SLONGNAME") or "").strip() or None,
        "published_at": published.isoformat() if published else None,
        "headline": (raw.get("HEADLINE") or "").strip() or None,
        "subject": (raw.get("NEWSSUB") or "").strip() or None,
        "category": (raw.get("CATEGORYNAME") or "").strip() or None,
        "subcategory": (raw.get("SUBCATNAME") or "").strip() or None,
        "body": (raw.get("MORE") or "").strip() or None,
        "url": raw.get("NSURL") or None,
        "attachment_url": ATTACHMENT_BASE + attachment if attachment else None,
        "critical": 1 if raw.get("CRITICALNEWS") in (1, "1", True) else 0,
        "raw_json": json.dumps(raw, ensure_ascii=False, default=str),
    }


# ---------------------------------------------------------------- calendar


def fetch_result_calendar(bse: BseLike, since: date, until: date) -> list[dict]:
    return bse.resultCalendar(
        from_date=datetime.combine(since, datetime.min.time()),
        to_date=datetime.combine(until, datetime.min.time()),
    ) or []


def fetch_actions(bse: BseLike, since: date, until: date) -> list[dict]:
    return bse.actions(
        from_date=datetime.combine(since, datetime.min.time()),
        to_date=datetime.combine(until, datetime.min.time()),
        by_date="ex",
    ) or []


def parse_day(v: str | None) -> date | None:
    dt = _parse_bse_dt(v)
    return dt.date() if dt else None
