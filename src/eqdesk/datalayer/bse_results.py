"""Full results history from BSE (free): every quarter and year back to ~2011.

BSE numbers each period with a quarter id: 131 is Jul-Sep 2026, one more per
quarter, and "<id of the March quarter>.50" is the financial year. The
detailed endpoint serves standalone results line by line in rupees million;
the consolidated endpoint says its unit in a header row. Both are converted
to rupees crore here and checked against BSE's own crore summary.

Writes canonical numbers to `fundamentals` (source 'bse_results') and every
line to `results_lines`. Also refreshes the company profile, shareholding and
BSE's peer group.

Point in time: BSE doesn't say when a historical result was filed, so known_at
is the SEBI deadline for that period (45 days after a quarter, 60 after Q4 and
the year, longer for the 2020 extensions), then pulled back to the actual
filing when the filings table has it. A company that filed late would be
early by the delay; there is no free source for the true dates further back.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, datetime, timedelta

from ..config import now_ist
from ..sources import bse_api
from . import fundamentals as fund

SOURCE = "bse_results"
ANCHOR_QID, ANCHOR_END = 131, date(2026, 9, 30)

# label pattern -> (metric, sign). sign: 1 keep, -1 flip (BSE shows costs negative), 0 absolute value.
# First match wins per metric, so put preferred labels first.
LINE_MAP: list[tuple[str, str, int]] = [
    (r"net sales/revenue from operations|net sales|revenue from operations|net sales/income from operations|income from operations",
     "revenue", 1),
    (r"interest earned.*", "interest_earned", 1),
    (r"other income", "other_income", 1),
    (r"total income", "total_income", 1),
    (r"expenditure|total expenditure for banks|total expenses", "expenses", 0),
    (r"depreciation.*", "depreciation", 0),
    (r"employee benefit expenses?|employee cost|employees cost|staff cost", "employee_cost", 0),
    (r"finance costs?|interest", "interest", 0),
    (r"interest expended", "interest_expended", 0),
    (r"operating profit before provisions and contingencies", "operating_profit", 1),
    (r"provisions \(other than tax\) and contingencies", "provisions", 0),
    (r"exceptional items?", "exceptional", 1),
    (r"profit \(\+\)/ loss \(-\) from ordinary activities before tax", "pbt", 1),
    (r"tax", "tax", -1),
    (r"net profit after mino inter & share of p & l", "net_profit", 1),
    (r"net profit", "net_profit", 1),
    (r"basic eps for continuing operation|basic eps after extraordinary items|basic eps|eps after extraordinary items.*",
     "eps", 1),
    (r"equity capital", "equity_capital", 1),
    (r"face value.*", "face_value", 1),
    (r"reserves.*", "reserves", 1),
    (r"amount of gross npa", "gnpa_amt", 0),
    (r"amount of net npa", "nnpa_amt", 0),
    (r"% of gross npas?", "gnpa_pct", 0),
    (r"% of net npas?", "nnpa_pct", 0),
    (r"cet 1 ratio", "cet1_pct", 0),
    (r"capital adequacy ratio.*", "car_pct", 0),
    (r"return on assets", "roa_pct", 1),
]
_COMPILED = [(re.compile(rf"^\s*(?:{p})\s*$", re.I), m, s) for p, m, s in LINE_MAP]

UNIT_FACTORS = {"million": 10.0, "lakh": 100.0, "crore": 1.0, "thousand": 10000.0, "rupee": 1e7}


def line_unit(label: str) -> str:
    low = label.lower()
    if "eps" in low or "face value" in low or "per share" in low:
        return "inr"
    if "%" in low or "ratio" in low or "return on assets" in low or "percentage" in low:
        return "pct"
    if low.startswith("number of") or "no. of" in low or "number of shares" in low:
        return "count"
    return "inr_cr"


# ------------------------------------------------------------------ quarter ids


def _months(d: date) -> int:
    return d.year * 12 + d.month


def qid_for(period_end: date, fy: bool = False) -> str:
    """BSE period id for a quarter end (or, with fy, the year ending that March)."""
    q = ANCHOR_QID + (_months(period_end) - _months(ANCHOR_END)) // 3
    return f"{q}.50" if fy else str(q)


def last_quarter_end(today: date) -> date:
    m = ((today.month - 1) // 3) * 3          # 0, 3, 6, 9
    first = date(today.year, m + 1, 1)
    return first - timedelta(days=1)


def wanted_periods(today: date, years: int) -> list[tuple[str, date, str]]:
    """(qid, period_end, 'Q'|'FY') newest first: `years`*4 quarters and `years` FYs."""
    out = []
    end = last_quarter_end(today)
    y, m = end.year, end.month
    for _ in range(years * 4):
        pe = date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)
        out.append((qid_for(pe), pe, "Q"))
        if m == 3:
            out.append((qid_for(pe, fy=True), pe, "FY"))
        m -= 3
        if m <= 0:
            m += 12
            y -= 1
    return out


def deadline_known_at(period_end: date, period_type: str) -> date:
    if period_end == date(2020, 3, 31):
        days = 125                       # SEBI extended Q4 FY20 results to 31 Jul 2020
    elif period_end == date(2020, 6, 30):
        days = 80                        # and Q1 FY21 to 15 Sep 2020
    elif period_type == "FY" or period_end.month == 3:
        days = 60
    else:
        days = 45
    return period_end + timedelta(days=days + 1)


# ------------------------------------------------------------------ parsing


def _num(v) -> float | None:
    if v is None:
        return None
    s = str(v).replace(",", "").strip()
    if s in ("", "-", "--", "NA"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _bse_date(s: str | None) -> date | None:
    for fmt in ("%d-%b-%y", "%d-%b-%Y", "%d %b %Y"):
        try:
            return datetime.strptime((s or "").strip(), fmt).date()
        except ValueError:
            continue
    return None


def parse_detailed(rows: list[dict]) -> dict | None:
    """Standalone rows -> {'begin','end','audited','lines':[(label, raw)]}; None when empty."""
    if not rows:
        return None
    head = {r.get("fld_desc"): r.get("Value") for r in rows if str(r.get("Header")) == "2"}
    lines = [(str(r.get("fld_desc") or "").strip(), r.get("Value")) for r in rows if str(r.get("Header")) != "2"]
    begin, end = _bse_date(head.get("Date Begin")), _bse_date(head.get("Date End"))
    if not end or not lines:
        return None
    return {"begin": begin, "end": end, "audited": head.get("Type"), "lines": lines, "unit": None}


def parse_consolidated(rows: list[dict]) -> dict | None:
    if not rows:
        return None
    head = {r.get("Description"): r.get("Amount") for r in rows if r.get("RowType") == "Header"}
    unit = None
    for r in rows:
        if r.get("RowType") == "ColumnHeader":
            low = str(r.get("Amount") or "").lower()
            unit = next((k for k in UNIT_FACTORS if k in low), None)
            if unit is None and ("lac" in low or "lakh" in low):
                unit = "lakh"
            if unit is None and ("cr" in low):
                unit = "crore"
    lines = [(str(r.get("Description") or "").strip(), r.get("Amount")) for r in rows if r.get("RowType") == "Data"]
    begin, end = _bse_date(head.get("Date Begin")), _bse_date(head.get("Date End"))
    if not end or not lines:
        return None
    return {"begin": begin, "end": end, "audited": head.get("Type"), "lines": lines, "unit": unit}


def period_type_of(p: dict) -> str | None:
    if not p.get("begin"):
        return None
    span = (p["end"] - p["begin"]).days
    if 80 <= span <= 100:
        return "Q"
    if 350 <= span <= 380:
        return "FY"
    return None                        # half-years, odd periods


def canonical(p: dict, factor: float) -> dict[str, float | None]:
    """Map lines to canonical metrics; amounts divided by `factor` into crore."""
    out: dict[str, float | None] = {}
    for label, raw in p["lines"]:
        v = _num(raw)
        for rx, metric, sign in _COMPILED:
            if metric in out or not rx.match(label):
                continue
            if v is not None:
                v2 = abs(v) if sign == 0 else v * sign
                if fund.METRICS.get(metric) == "inr_cr":
                    v2 = v2 / factor
                out[metric] = v2
            else:
                out[metric] = None
            break
    # banks: revenue is interest earned when there's no sales line
    if out.get("revenue") is None and out.get("interest_earned") is not None:
        out["revenue"] = out["interest_earned"]
    if out.get("interest_earned") is not None and out.get("interest_expended") is not None:
        out["nii"] = out["interest_earned"] - out["interest_expended"]
    rev = out.get("revenue")
    if rev:
        if out.get("net_profit") is not None:
            out["npm_pct"] = out["net_profit"] / rev * 100
        ebitda = _ebitda(out)
        if ebitda is not None and out.get("interest_earned") is None:
            out["ebitda"] = ebitda
            out["opm_pct"] = ebitda / rev * 100
    return {k: v for k, v in out.items() if k in fund.METRICS}


def _ebitda(m: dict) -> float | None:
    """Operating profit: PBT + finance cost + depreciation - other income - exceptional items."""
    if m.get("pbt") is None:
        return None
    return (m["pbt"] + (m.get("interest") or 0) + (m.get("depreciation") or 0)
            - (m.get("other_income") or 0) - (m.get("exceptional") or 0))


def calibrate(summary: dict, detailed_by_end: dict[date, dict]) -> str | None:
    """Pick the unit that makes our revenue match BSE's crore summary for the same quarter."""
    rows = summary.get("resultinCr") or []
    target = next((_num(r.get("v1")) for r in rows if str(r.get("title")).lower() == "revenue"), None)
    per = fund.parse_period(str(summary.get("col2") or ""))
    if not target or not per:
        return None
    p = detailed_by_end.get(date.fromisoformat(per[0]))
    if not p:
        return None
    raw = {lab.lower(): _num(v) for lab, v in p["lines"]}
    cands = [v for k, v in raw.items() if v and re.match(r"net sales|revenue from operations|interest earned|total income", k)]
    for unit, f in UNIT_FACTORS.items():
        if any(abs(abs(c) / f - target) <= 0.03 * target for c in cands):
            return unit
    return None


# ------------------------------------------------------------------ store


def store_period(conn: sqlite3.Connection, symbol: str, basis: str, p: dict, ptype: str, factor: float,
                 known_at: str) -> int:
    now = now_ist().isoformat()
    pe = p["end"].isoformat()
    conn.execute("DELETE FROM results_lines WHERE symbol=? AND basis=? AND period_end=? AND period_type=?",
                 (symbol, basis, pe, ptype))
    for i, (label, raw) in enumerate(p["lines"]):
        unit = line_unit(label)
        v = _num(raw)
        if v is not None and unit == "inr_cr":
            v = v / factor
        conn.execute("INSERT INTO results_lines VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (symbol, basis, pe, ptype, i, label[:200], v, unit if v is not None or raw in (None, "") else "text",
                      SOURCE, now))
    rows = [fund.FundamentalRow(symbol, pe, ptype, basis, m, v, fund.METRICS[m], SOURCE, known_at)
            for m, v in canonical(p, factor).items()]
    return fund.store_rows(conn, rows)


def _stored(conn, symbol: str, basis: str) -> set[tuple[str, str]]:
    return {(r[0], r[1]) for r in conn.execute(
        "SELECT DISTINCT period_end, period_type FROM results_lines WHERE symbol=? AND basis=?", (symbol, basis))}


def sync_history(conn: sqlite3.Connection, api, symbol: str, code: str, name: str = "", years: int = 6,
                 today: date | None = None, refetch_recent: int = 2) -> dict:
    """Fetch the periods not yet stored (plus the latest `refetch_recent`), both bases."""
    from ..db import fetched_since, mark_fetched

    today = today or now_ist().date()
    stats = {"periods": 0, "rows": 0, "empty": 0, "unit": None, "problems": []}
    plan = wanted_periods(today, years)
    recent = {qid for qid, _, _ in plan[:refetch_recent + 1]}
    summary = {}
    try:
        summary = bse_api.results_summary(api, code)
    except Exception as exc:  # noqa: BLE001
        stats["problems"].append(f"summary: {exc}")

    std_unit: str | None = None
    for basis in ("standalone", "consolidated"):
        have = _stored(conn, symbol, basis)
        fetched: dict[tuple[date, str], tuple[dict, str, str]] = {}
        misses = 0
        for qid, pe, ptype in plan:
            key = f"{symbol}|{basis}|{qid}"
            if (pe.isoformat(), ptype) in have and qid not in recent:
                continue
            # an empty answer for an old period is re-asked rarely; a recent one daily
            age_days = (today - pe).days
            cutoff = (now_ist() - timedelta(days=1 if age_days < 120 else 60)).isoformat()
            if fetched_since(conn, SOURCE + ":empty", key, cutoff):
                continue
            try:
                if basis == "standalone":
                    p = parse_detailed(bse_api.results_detailed(api, code, qid))
                else:
                    p = parse_consolidated(bse_api.results_consolidated(api, code, qid, name))
            except Exception as exc:  # noqa: BLE001
                stats["problems"].append(f"{basis} {qid}: {type(exc).__name__}")
                continue
            if not p or period_type_of(p) != ptype:
                stats["empty"] += 1
                mark_fetched(conn, SOURCE + ":empty", key, note="no data")
                misses += 1
                # no consolidated accounts at all: stop after the two latest periods come back empty
                if basis == "consolidated" and not fetched and not have and misses >= 3:
                    break
                continue
            fetched[(p["end"], ptype)] = (p, ptype, qid)
        if basis == "standalone":
            std_unit = calibrate(summary, {k[0]: v[0] for k, v in fetched.items() if k[1] == "Q"})
            stats["unit"] = std_unit or "million (assumed)"
        for _, (p, ptype, qid) in sorted(fetched.items(), key=lambda kv: kv[0]):
            unit = (std_unit or "million") if basis == "standalone" else (p.get("unit") or "million")
            known = min(deadline_known_at(p["end"], ptype), today)
            known_iso = datetime.combine(known, datetime.min.time()).isoformat() + "+05:30"
            stats["rows"] += store_period(conn, symbol, basis, p, ptype, UNIT_FACTORS[unit], known_iso)
            stats["periods"] += 1
        conn.commit()
    # a stock with failed requests (network, timeouts) is not marked done, so the next run retries it
    mark_fetched(conn, SOURCE, symbol, ok=not stats["problems"],
                 note=f"{stats['periods']} periods, unit {stats['unit']}"
                      + (f"; {len(stats['problems'])} failed requests" if stats["problems"] else ""))
    conn.commit()
    return stats


def sync_profile(conn: sqlite3.Connection, api, symbol: str, code: str, today: date | None = None) -> dict:
    """Company header, market cap, shareholding summary and peer group."""
    today = today or now_ist().date()
    now = now_ist().isoformat()
    out = {"problems": []}
    h, t = {}, {}
    try:
        h = bse_api.header(api, code)
    except Exception as exc:  # noqa: BLE001
        out["problems"].append(f"header: {type(exc).__name__}")
    try:
        t = bse_api.trading(api, code)
    except Exception as exc:  # noqa: BLE001
        out["problems"].append(f"trading: {type(exc).__name__}")
    if h or t:
        conn.execute(
            """INSERT INTO stock_profile (symbol, bse_code, sector, industry, igroup, isubgroup, index_name, face_value,
                   mcap_cr, mcap_ff_cr, pe, pb, roe_pct, fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(symbol) DO UPDATE SET bse_code=excluded.bse_code, sector=COALESCE(excluded.sector, sector),
                   industry=COALESCE(excluded.industry, industry), igroup=COALESCE(excluded.igroup, igroup),
                   isubgroup=COALESCE(excluded.isubgroup, isubgroup), index_name=excluded.index_name,
                   face_value=COALESCE(excluded.face_value, face_value), mcap_cr=COALESCE(excluded.mcap_cr, mcap_cr),
                   mcap_ff_cr=COALESCE(excluded.mcap_ff_cr, mcap_ff_cr), pe=excluded.pe, pb=excluded.pb,
                   roe_pct=excluded.roe_pct, fetched_at=excluded.fetched_at""",
            (symbol, code, (h.get("Sector") or h.get("IndustryNew") or None), h.get("Industry") or None,
             h.get("IGroup") or None, h.get("ISubGroup") or None, h.get("Index") or None, _num(h.get("FaceVal")),
             _num(t.get("MktCapFull")), _num(t.get("MktCapFF")), _num(h.get("PE")), _num(h.get("PB")),
             _num(h.get("ROE")), now))
    rows = []
    known = now
    try:
        for r in bse_api.shareholding(api, code):
            per = fund.parse_period(str(r.get("Quarter") or ""))
            if not per:
                continue
            for k, m in (("Promoter", "promoter_pct"), ("Public", "public_pct")):
                v = _num(r.get(k))
                if v is not None:
                    rows.append(fund.FundamentalRow(symbol, per[0], "Q", "unknown", m, v, "pct", SOURCE, known))
    except Exception as exc:  # noqa: BLE001
        out["problems"].append(f"shareholding: {type(exc).__name__}")
    try:
        pr = bse_api.peers(api, code)
    except Exception as exc:  # noqa: BLE001
        pr = []
        out["problems"].append(f"peers: {type(exc).__name__}")
    if pr:
        conn.execute("DELETE FROM peers WHERE symbol=?", (symbol,))
        for i, r in enumerate(pr):
            data = {k: r.get(k) for k in ("LTP", "Change", "PE", "OPM", "NPM", "Revenue", "PAT", "EPS", "Equity",
                                          "w52hi", "w52lo", "Results_QuarterName", "FACE_VALUE")}
            conn.execute("INSERT OR REPLACE INTO peers VALUES (?,?,?,?,?,?)",
                         (symbol, str(r.get("scrip_cd")), str(r.get("Name") or "").strip(), i, json.dumps(data), now))
            if str(r.get("scrip_cd")) == str(code):
                total = sum(_num(r.get(k)) or 0 for k in ("PnPGrp", "Public"))
                per = fund.parse_period(str(r.get("SHP_QuarterName") or "").replace(" ", ""))
                if total > 0 and per:
                    for k, m in (("FII", "fii_pct"), ("DII", "dii_pct")):
                        v = _num(r.get(k))
                        if v is not None:
                            rows.append(fund.FundamentalRow(symbol, per[0], "Q", "unknown", m, v / total * 100, "pct",
                                                            SOURCE, known))
    if rows:
        fund.store_rows(conn, rows)
    conn.commit()
    return out


def sync_all(conn: sqlite3.Connection, api, codes: dict[str, str | None], years: int = 6, stale_days: int = 1,
             progress=print) -> dict:
    """History and profile for every symbol with a BSE code, skipping ones refreshed within `stale_days`."""
    from ..db import fetched_since

    stats = {"symbols": 0, "periods": 0, "skipped": 0, "problems": {}}
    cutoff = (now_ist() - timedelta(days=stale_days)).isoformat()
    names = {r[0]: r[1] for r in conn.execute("SELECT symbol, name FROM securities")}
    todo = [(s, c) for s, c in sorted(codes.items()) if c]
    for i, (sym, code) in enumerate(todo, 1):
        if fetched_since(conn, SOURCE, sym, cutoff):
            stats["skipped"] += 1
            continue
        try:
            h = sync_history(conn, api, sym, code, names.get(sym) or "", years)
            p = sync_profile(conn, api, sym, code)
        except Exception as exc:  # noqa: BLE001
            stats["problems"][sym] = f"{type(exc).__name__}: {exc}"
            continue
        stats["symbols"] += 1
        stats["periods"] += h["periods"]
        probs = h["problems"] + p["problems"]
        if probs:
            stats["problems"][sym] = "; ".join(probs[:3])
        if progress and (i % 10 == 0 or i == len(todo)):
            progress(f"  results history: {i}/{len(todo)} stocks")
    return stats
