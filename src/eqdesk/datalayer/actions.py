"""Historical corporate actions from BSE, parsed into kind, amount and ratio.

BSE's purpose text is free-form ("Interim Dividend - Rs. - 18.0000",
"Stock  Split From Rs.10/- to Rs.2/-", "Bonus issue 1:1"). parse_purpose
turns it into numbers and keeps the original text alongside.
"""

from __future__ import annotations

import re
import sqlite3
import time
from datetime import date, timedelta

from ..config import now_ist
from ..sources import bse as bse_src

_NUM = r"(\d+(?:\.\d+)?)"


def parse_purpose(purpose: str) -> dict:
    p = re.sub(r"\s+", " ", purpose or "").strip()
    low = p.lower()
    out: dict = {"kind": "other", "amount": None, "ratio_from": None, "ratio_to": None}
    if "split" in low or "sub-division" in low or "sub division" in low:
        out["kind"] = "split"
        m = re.search(rf"from\s*rs\.?\s*{_NUM}.*?to\s*(?:rs\.?|re\.?)\s*{_NUM}", low)
        if m:
            out["ratio_from"], out["ratio_to"] = float(m.group(1)), float(m.group(2))
    elif "bonus" in low:
        out["kind"] = "bonus"
        m = re.search(rf"{_NUM}\s*:\s*{_NUM}", low)
        if m:
            out["ratio_from"], out["ratio_to"] = float(m.group(1)), float(m.group(2))
    elif "buy back" in low or "buyback" in low:
        out["kind"] = "buyback"
    elif "right" in low:
        out["kind"] = "rights"
        m = re.search(rf"{_NUM}\s*:\s*{_NUM}", low)
        if m:
            out["ratio_from"], out["ratio_to"] = float(m.group(1)), float(m.group(2))
    elif "dividend" in low:
        out["kind"] = "dividend"
        m = re.search(rf"(?:rs|re)\.?\s*-?\s*{_NUM}", low)
        if m:
            out["amount"] = float(m.group(1))
    return out


def rows_to_actions(rows: list[dict], symbol: str | None) -> list[dict]:
    out = []
    for r in rows:
        ex = bse_src.parse_day(r.get("exdate")) or bse_src.parse_day(r.get("Ex_date"))
        code = str(r.get("scrip_code") or "")
        purpose = re.sub(r"\s+", " ", (r.get("Purpose") or "")).strip()
        if not ex or not purpose:
            continue
        rd = bse_src.parse_day(r.get("RD_Date"))
        parsed = parse_purpose(purpose)
        slug = re.sub(r"[^a-z0-9]+", "-", purpose.lower()).strip("-")[:50]
        out.append({
            "id": f"bse:{code}:{ex.isoformat()}:{slug}", "symbol": symbol, "bse_code": code or None,
            "ex_date": ex.isoformat(), "record_date": rd.isoformat() if rd else None,
            "purpose": purpose, "source": "bse", **parsed,
        })
    return out


def store_actions(conn: sqlite3.Connection, actions: list[dict]) -> int:
    now = now_ist().isoformat()
    new = 0
    for a in actions:
        cur = conn.execute(
            """INSERT INTO corporate_actions (id, symbol, bse_code, ex_date, record_date, kind, purpose, amount,
                 ratio_from, ratio_to, source, fetched_at)
               VALUES (:id,:symbol,:bse_code,:ex_date,:record_date,:kind,:purpose,:amount,:ratio_from,:ratio_to,:source,:now)
               ON CONFLICT(id) DO UPDATE SET symbol=excluded.symbol, record_date=excluded.record_date""",
            {**a, "now": now},
        )
        new += cur.rowcount
    conn.commit()
    return new


def sync_actions(conn: sqlite3.Connection, bse, codes: dict[str, str | None], since: date, until: date,
                 refresh_days: int = 7, pause: float = 0.4, sleep=time.sleep) -> dict:
    """Corporate actions per stock, since a date. BSE's endpoint is queried per scrip code,
    and each stock is re-pulled only every `refresh_days`."""
    from ..db import fetched_since, mark_fetched

    stats = {"symbols": 0, "actions": 0, "skipped": 0, "problems": {}}
    cutoff = (now_ist() - timedelta(days=refresh_days)).isoformat()
    for sym, code in sorted(codes.items()):
        if not code:
            continue
        if fetched_since(conn, "actions:bse", sym, cutoff):
            stats["skipped"] += 1
            continue
        try:
            rows = bse.actions(from_date=_dt(since), to_date=_dt(until), by_date="ex", scripcode=code) or []
        except Exception as exc:
            stats["problems"][sym] = f"{type(exc).__name__}: {exc}"
            mark_fetched(conn, "actions:bse", sym, ok=False, note=str(exc)[:200])
            conn.commit()
            continue
        stats["actions"] += store_actions(conn, rows_to_actions(rows, sym))
        mark_fetched(conn, "actions:bse", sym, note=f"{len(rows)} rows")
        conn.commit()
        stats["symbols"] += 1
        sleep(pause)  # be gentle with an unofficial endpoint
    return stats


def _dt(d: date):
    from datetime import datetime

    return datetime.combine(d, datetime.min.time())


def dividends(conn: sqlite3.Connection, symbol: str, since: date | None = None) -> list[sqlite3.Row]:
    q, params = "SELECT * FROM corporate_actions WHERE symbol=? AND kind='dividend'", [symbol]
    if since:
        q += " AND ex_date>=?"
        params.append(since.isoformat())
    return conn.execute(q + " ORDER BY ex_date", params).fetchall()
