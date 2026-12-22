"""Headlines from the RSS feeds you list in settings, matched to your universe."""

from __future__ import annotations

import re
import sqlite3

from ..config import Config, now_ist
from ..sources import rss

_SUFFIX = re.compile(r"\b(limited|ltd\.?|india|the|corporation|corp\.?|company|co\.?)\b", re.I)


# Uppercase words in headlines that are not about one company, and one-word names too generic to match.
_NOT_TICKERS = {"RBI", "GDP", "IPO", "FII", "FPI", "DII", "SEBI", "NSE", "BSE", "CEO", "CFO", "MD", "USA", "IMF",
                "GST", "EPS", "FMCG", "PSU", "NBFC", "MSCI", "ETF", "SIP", "AUM", "NAV", "CPI", "WPI", "OPEC", "FED",
                "US", "UK", "EU", "AI", "IT", "EV", "PM", "FY", "Q1", "Q2", "Q3", "Q4", "YOY", "QOQ", "BJP", "NDA"}
_GENERIC = {"india", "indian", "national", "capital", "finance", "financial", "power", "steel", "energy", "global",
            "general", "united", "star", "sun", "bharat", "hindustan", "infra", "pharma", "bank", "gold", "silver",
            "metal", "metals", "industries", "international", "technologies", "systems", "solutions", "services",
            "enterprises", "holdings", "investments", "motors", "foods", "chemicals", "textiles", "cement", "sugar",
            "paper", "tea", "oil", "gas", "data", "digital", "media", "network", "auto", "home", "life", "health",
            "royal", "premier", "supreme", "prime", "future", "first", "alpha", "omega", "delta", "ideal", "modern",
            # business-group names: "Birla" or "Tata" alone does not say which listed company
            "birla", "tata", "adani", "bajaj", "mahindra", "jindal", "godrej", "hinduja", "kirloskar", "piramal",
            "murugappa", "essar", "ruia", "wadia", "shapoorji", "torrent", "dalmia", "goenka"}


def _patterns(conn: sqlite3.Connection, symbols: list[str]) -> dict[str, tuple[re.Pattern | None, re.Pattern | None]]:
    """Per symbol: the ticker as an uppercase word (case-sensitive) and the company's name (any case).

    Built to run over the whole market without flooding: short or acronym-like
    tickers and one-word generic names are left out."""
    names = {r[0]: r[1] for r in conn.execute("SELECT symbol, name FROM securities")}
    pats = {}
    for sym in symbols:
        tick = (re.compile(r"(?<![\w&-])" + re.escape(sym) + r"(?![\w&-])")
                if len(sym) >= 3 and sym.isalnum() and not sym.isdigit() and sym not in _NOT_TICKERS else None)
        core = _SUFFIX.sub("", names.get(sym) or "").strip(" .,&-")
        core = re.sub(r"\s+", " ", core)
        words = core.split()
        ok = len(core) >= 4 and (len(words) >= 2 or (len(core) >= 5 and core.lower() not in _GENERIC))
        # a name made only of common words ("Indian Bank") must match as written, capitals included
        flags = 0 if all(w.lower() in _GENERIC or w.lower() in ("of", "and", "the") for w in words) else re.I
        text = core if flags else " ".join(w if w.lower() in ("of", "and", "the") else w.capitalize() for w in words)
        name = re.compile(r"\b" + re.escape(text).replace(r"\ ", r"\s+") + r"\b", flags) if ok else None
        if tick or name:
            pats[sym] = (tick, name)
    return pats


def headline_text(title: str, feed: str | None = None) -> str:
    """The headline without the ' - Publisher' suffix Google News appends (it would match the publisher's own stock)."""
    if feed and feed.startswith("News:") and " - " in title:
        return title.rsplit(" - ", 1)[0]
    return title


def match(pats: dict, title: str) -> list[str]:
    return [s for s, (t, n) in pats.items() if (t and t.search(title)) or (n and n.search(title))]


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
                    matched = match(pats, headline_text(it["title"], name))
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
