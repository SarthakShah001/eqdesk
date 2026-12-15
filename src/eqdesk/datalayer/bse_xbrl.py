"""Balance sheet and cash flow from BSE's integrated financial filings (SEBI XBRL).

Since the March 2025 quarter, listed companies file their financials with the
exchanges as inline XBRL under SEBI's taxonomy (`in-capmkt`). BSE lists each
company's filings (`Integratedfinancedata`) with the filing time and a link to
the file. The half-yearly and yearly files carry the balance sheet at the
period end and the cash flow for the year to date, plus the previous year's
comparatives (the first file, March 2025, has only cash in its prior-year
column, so balance sheets start at March 2025).

Every number is dated by the filing (or its revision) time, so a backtest
never sees a balance sheet before it was public. Files are read oldest first;
a comparative only fills a period no earlier file gave, so a restated figure
never takes the original's earlier date.

Period types written here: "BS" (balance sheet at an instant) and, for cash
flow, "Q", "H" (six months), "9M" and "FY", all to the period end.
"""

from __future__ import annotations

import html
import re
from datetime import date, datetime

from ..config import now_ist
from ..sources import bse_api
from . import fundamentals as fund

SOURCE = "bse_xbrl"

# XBRL local name -> metric. Instant facts (balance sheet).
BS_TAGS = {
    "Assets": "total_assets", "Equity": "total_equity", "EquityAttributableToOwnersOfParent": "equity_parent",
    "BorrowingsNoncurrent": "borrowings_lt", "BorrowingsCurrent": "borrowings_st",
    "CashAndCashEquivalents": "cash", "BankBalanceOtherThanCashAndCashEquivalents": "bank_balances",
    "CurrentInvestments": "current_investments", "NoncurrentInvestments": "noncurrent_investments",
    "TradeReceivablesCurrent": "receivables", "Inventories": "inventories", "TradePayablesCurrent": "payables",
    "CurrentAssets": "current_assets", "CurrentLiabilities": "current_liabilities",
    "PropertyPlantAndEquipment": "ppe", "CapitalWorkInProgress": "cwip", "Goodwill": "goodwill",
    "Liabilities": "total_liabilities",
    # banks (Banking Regulation Act format)
    "Advances": "advances", "Deposits": "deposits", "Investments": "investments", "Borrowings": "borrowings",
    "Capital": "bank_capital", "ReservesAndSurplus": "bank_reserves",
    "CashAndBalancesWithReserveBankOfIndia": "cash_rbi",
    "BalancesWithBanksAndMoneyAtCallAndShortNotice": "bank_balances",
}
# duration facts (cash flow statement)
CF_TAGS = {
    "CashFlowsFromUsedInOperatingActivities": "cfo", "CashFlowsFromUsedInInvestingActivities": "cfi",
    "CashFlowsFromUsedInFinancingActivities": "cff", "DividendsPaidClassifiedAsFinancingActivities": "dividends_paid",
}
CAPEX_TAGS = ("PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities",
              "PurchaseOfIntangibleAssetsClassifiedAsInvestingActivities",
              "PurchaseOfTangibleAssetsClassifiedAsInvestingActivities")

_CTX = re.compile(r"<xbrli:context\s+id=['\"]([^'\"]+)['\"][^>]*>(.*?)</xbrli:context>", re.S)
_FACT = re.compile(r"<ix:nonFraction\s([^>]*?)(?:/>|>(.*?)</ix:nonFraction>)", re.S)
_ATTR = re.compile(r"([\w:-]+)=['\"]([^'\"]*)['\"]")


def _ptype(start: date, end: date) -> str | None:
    days = (end - start).days + 1
    for lo, hi, t in ((80, 100, "Q"), (170, 190, "H"), (260, 280, "9M"), (350, 380, "FY")):
        if lo <= days <= hi:
            return t
    return None


def parse(text: str) -> dict[tuple[str, str, str], float]:
    """Inline XBRL -> {(local name, period type, period end): value in rupees crore}, dimensionless facts only."""
    ctx: dict[str, tuple[str, str]] = {}
    for cid, body in _CTX.findall(text):
        if "scenario" in body or "segment>" in body:
            continue
        inst = re.search(r"<xbrli:instant>([^<]+)<", body)
        if inst:
            ctx[cid] = ("BS", inst.group(1).strip()[:10])
            continue
        s, e = re.search(r"<xbrli:startDate>([^<]+)<", body), re.search(r"<xbrli:endDate>([^<]+)<", body)
        if s and e:
            sd, ed = date.fromisoformat(s.group(1).strip()[:10]), date.fromisoformat(e.group(1).strip()[:10])
            t = _ptype(sd, ed)
            if t:
                ctx[cid] = (t, ed.isoformat())
    out: dict[tuple[str, str, str], float] = {}
    for attrs, inner in _FACT.findall(text):
        a = dict(_ATTR.findall(attrs))
        c = ctx.get(a.get("contextRef", ""))
        name = a.get("name", "")
        if not c or ":" not in name or a.get("xsi:nil") == "true":
            continue
        raw = html.unescape(re.sub(r"<[^>]+>", "", inner or "")).strip()
        raw = raw.replace(",", "").replace(" ", "")
        neg = raw.startswith("(") and raw.endswith(")")
        raw = raw.strip("()")
        if raw in ("", "-", "–"):
            val = 0.0
        else:
            try:
                val = float(raw)
            except ValueError:
                continue
        scale = int(a.get("scale", "0") or 0)
        val = val * 10 ** scale / 1e7                     # rupees -> crore
        if a.get("sign") == "-" or neg:
            val = -val
        key = (name.split(":", 1)[1], c[0], c[1])
        out.setdefault(key, val)                           # the same fact repeats across tables; first wins
    return out


def split_current(facts: dict[tuple[str, str, str], float]):
    """(the filing's own period, its comparatives): the own period is the latest end date."""
    if not facts:
        return {}, {}
    current = max(end for (_, _, end) in facts)
    own = {k: v for k, v in facts.items() if k[2] == current}
    return own, {k: v for k, v in facts.items() if k[2] != current}


def rows_from_facts(symbol: str, basis: str, facts: dict[tuple[str, str, str], float], known_at: str
                    ) -> list[fund.FundamentalRow]:
    """Canonical metrics plus derived totals (total debt; bank equity; capex)."""
    vals: dict[tuple[str, str, str], float] = {}
    for (tag, pt, end), v in facts.items():
        if pt == "BS" and tag in BS_TAGS:
            vals.setdefault((BS_TAGS[tag], pt, end), v)
        elif pt != "BS" and tag in CF_TAGS:
            vals.setdefault((CF_TAGS[tag], pt, end), v)
    for (tag, pt, end), v in facts.items():
        if pt != "BS" and tag in CAPEX_TAGS:
            vals[("capex", pt, end)] = vals.get(("capex", pt, end), 0.0) + abs(v)
    for end in {e for (_, pt, e) in vals if pt == "BS"}:
        g = lambda m: vals.get((m, "BS", end))  # noqa: E731
        if g("borrowings_lt") is not None or g("borrowings_st") is not None:
            vals[("total_debt", "BS", end)] = (g("borrowings_lt") or 0.0) + (g("borrowings_st") or 0.0)
        elif g("borrowings") is not None:
            vals[("total_debt", "BS", end)] = g("borrowings")
        if g("total_equity") is None and g("bank_capital") is not None and g("bank_reserves") is not None:
            vals[("total_equity", "BS", end)] = g("bank_capital") + g("bank_reserves")
    return [fund.FundamentalRow(symbol, end, pt, basis, m, round(v, 4), fund.METRICS[m], SOURCE, known_at)
            for (m, pt, end), v in vals.items()]


def _known_at(row: dict) -> str | None:
    t = row.get("revised_date_time") or row.get("filing_date_time")
    if not t:
        return None
    try:
        d = datetime.fromisoformat(str(t)[:19])
    except ValueError:
        return None
    return d.strftime("%Y-%m-%dT%H:%M:%S") + "+05:30"


def wanted_filings(rows: list[dict]) -> list[tuple[str, str, str]]:
    """(basis, url, known_at) for the half-yearly and yearly files, one per file, consolidated preferred."""
    out, seen = [], set()
    bases = {("consolidated" if str(r.get("Quarter_Name", "")).lower().startswith("consol") else "standalone")
             for r in rows}
    pick = "consolidated" if "consolidated" in bases else "standalone"
    for r in rows:
        qn = str(r.get("Quarter_Name", ""))
        basis = "consolidated" if qn.lower().startswith("consol") else "standalone"
        if basis != pick or not re.search(r"Hly|Yearly", qn):
            continue
        url = r.get("xbrlurl") or r.get("XbrlFile")
        ka = _known_at(r)
        if not url or not ka or url in seen:
            continue
        seen.add(url)
        out.append((basis, url, ka))
    return out


def sync_stock(conn, api, symbol: str, code: str) -> dict:
    """Fetch any filing not seen before (each file once); return counts."""
    from .. import db

    listing = bse_api.integrated_filings(api, code)
    files = wanted_filings(listing)
    stats = {"files": 0, "rows": 0, "skipped": 0}
    for basis, url, ka in sorted(files, key=lambda f: f[2]):
        key = f"{symbol}:{url}"
        if db.fetched_since(conn, SOURCE, key, "0"):
            stats["skipped"] += 1
            continue
        text = api.get_file(url)
        if not text:
            db.mark_fetched(conn, SOURCE, key, ok=False, note="empty file")
            continue
        own, prior = split_current(parse(text))
        rows = rows_from_facts(symbol, basis, own, ka)
        stats["rows"] += fund.store_rows(conn, rows)
        stats["rows"] += fund.store_rows(conn, rows_from_facts(symbol, basis, prior, ka), keep_existing=True)
        stats["files"] += 1
        db.mark_fetched(conn, SOURCE, key, note=f"{len(rows)} values")
        conn.commit()
    return stats


def sync_all(conn, api, codes: dict[str, str], stale_days: int = 7, progress=print) -> dict:
    """Every stock with a BSE code; the filing list is re-read at most every stale_days."""
    from datetime import timedelta

    from .. import db

    cutoff = (now_ist() - timedelta(days=stale_days)).isoformat()
    total = {"stocks": 0, "files": 0, "rows": 0, "failed": []}
    for i, (sym, code) in enumerate(sorted(codes.items()), 1):
        if db.fetched_since(conn, SOURCE + ":list", sym, cutoff):
            continue
        try:
            st = sync_stock(conn, api, sym, code)
            db.mark_fetched(conn, SOURCE + ":list", sym, note=f"{st['files']} new files")
            total["files"] += st["files"]
            total["rows"] += st["rows"]
            total["stocks"] += 1
        except Exception as exc:  # noqa: BLE001  (one bad stock must not stop the rest)
            total["failed"].append((sym, repr(exc)[:120]))
            db.mark_fetched(conn, SOURCE + ":list", sym, ok=False, note=repr(exc)[:200])
        conn.commit()
        if i % 50 == 0:
            progress(f"balance sheets: {i}/{len(codes)} stocks, {total['files']} files")
    return total
