"""Headlines from the RSS feeds you list in settings, matched to your universe."""

from __future__ import annotations

import re
import sqlite3

from ..config import Config, now_ist
from ..sources import rss

_SUFFIX = re.compile(r"\b(limited|ltd\.?|india|the|corporation|corp\.?|company|co\.?)\b", re.I)


def _patterns(conn: sqlite3.Connection, symbols: list[str]) -> dict[str, re.Pattern]:
    pats = {}
    for sym in symbols:
        row = conn.execute("SELECT name FROM securities WHERE symbol=?", (sym,)).fetchone()
        alts = [re.escape(sym)]
        name = (row["name"] if row else None) or ""
        core = _SUFFIX.sub("", name).strip(" .,&-")
        if len(core) >= 4:
            alts.append(re.escape(core).replace(r"\ ", r"\s+"))
        pats[sym] = re.compile(r"\b(" + "|".join(alts) + r")\b", re.I)
    return pats


def sync_news(conn: sqlite3.Connection, cfg: Config, symbols: list[str], opener=None) -> dict[str, str]:
    from ..db import sync_run

    feeds = cfg.get("news.feeds", []) or []
    status = {}
    pats = _patterns(conn, symbols)
    for feed in feeds:
        name, url = feed.get("name") or feed.get("url"), feed.get("url")
        if not url:
            continue
        try:
            with sync_run(conn, f"news:{name}") as info:
                xml = rss.fetch(url, **({"opener": opener} if opener else {}))
                items = rss.parse(name, xml)
                now = now_ist().isoformat()
                new = 0
                for it in items:
                    matched = [s for s, p in pats.items() if p.search(it["title"])]
                    cur = conn.execute(
                        """INSERT OR IGNORE INTO news_items (id, feed, title, link, published_at, symbols, fetched_at)
                           VALUES (?,?,?,?,?,?,?)""",
                        (it["id"], it["feed"], it["title"], it["link"], it["published_at"] or now,
                         ",".join(matched) or None, now),
                    )
                    new += cur.rowcount
                info["message"] = f"{new} new"
            status[name] = "ok"
        except Exception as exc:
            status[name] = f"failed: {exc}"
    return status


def matched_headlines(conn: sqlite3.Connection, since_iso: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM news_items WHERE symbols IS NOT NULL AND published_at >= ? ORDER BY published_at DESC",
        (since_iso,),
    ).fetchall()
