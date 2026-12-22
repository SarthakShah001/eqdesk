"""Publisher RSS/Atom feeds: headline and link only, parsed with defusedxml."""

from __future__ import annotations

import hashlib
import urllib.request
from email.utils import parsedate_to_datetime
from datetime import datetime

from defusedxml import ElementTree as ET

from ..config import IST

USER_AGENT = "eqdesk/0.1 (personal research tool)"
ATOM = "{http://www.w3.org/2005/Atom}"


def fetch(url: str, opener=urllib.request.urlopen) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with opener(req, timeout=20) as resp:
        return resp.read()


def _when(text: str | None) -> str | None:
    if not text:
        return None
    text = text.strip()
    try:
        return parsedate_to_datetime(text).astimezone(IST).isoformat()
    except (TypeError, ValueError):
        pass
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(IST).isoformat()
    except ValueError:
        return None


def _lenient(xml: bytes) -> bytes:
    """Escape bare '&' (a common publisher mistake) so the feed parses."""
    import re

    return re.sub(rb"&(?!#?\w+;)", b"&amp;", xml)


def parse(feed_name: str, xml: bytes) -> list[dict]:
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        root = ET.fromstring(_lenient(xml))
    items = []
    for it in root.iter("item"):
        items.append({
            "title": (it.findtext("title") or "").strip(),
            "link": (it.findtext("link") or "").strip() or None,
            "published_at": _when(it.findtext("pubDate")),
        })
    for it in root.iter(ATOM + "entry"):
        link_el = it.find(ATOM + "link")
        items.append({
            "title": (it.findtext(ATOM + "title") or "").strip(),
            "link": link_el.get("href") if link_el is not None else None,
            "published_at": _when(it.findtext(ATOM + "updated") or it.findtext(ATOM + "published")),
        })
    import html as _html

    out = []
    for i in items:
        i["title"] = _html.unescape(_html.unescape(i["title"]))     # feeds double-escape (&amp;amp;)
        if not i["title"]:
            continue
        key = hashlib.sha1(f"{feed_name}|{i['link'] or i['title']}".encode()).hexdigest()[:20]
        out.append({"id": f"rss:{key}", "feed": feed_name, **i})
    return out
