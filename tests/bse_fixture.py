"""Real BSE API answers (Dec 2026), trimmed: INFY (500209) and HDFCBANK (500180).

The detailed-results rows are rebuilt from (label, value, header-flag) tuples
in the same shape BSE serves them.
"""

from __future__ import annotations

COMMON_TAIL = [("Basic for discontinued & continuing operation", "0.0000"),
               ("Diluted EPS for continuing operation", None),
               ("Diluted for discontinued & continuing operation", "0.0000")]

# qid: (begin, end, rev, oi, total, exp, dep, emp, fin, other, pbi, exc, pbt, tax, np, eps)
INFY = {
    "131": ("01-Jul-26", "30-Sep-26", 407190, 17020, 424210, -315160, -6620, -191000, -580, -116960, 109050, None, 109050, -30120, 78930, 19.45),
    "130": ("01-Apr-26", "30-Jun-26", 399570, 8740, 408310, -306700, -6130, -188200, -610, -111760, 101610, None, 101610, -29120, 72490, 17.87),
    "129": ("01-Jan-26", "31-Mar-26", 386410, 10630, 397040, -297480, -6010, -188860, -540, -102070, 99560, None, 99560, -19810, 79750, 19.67),
    "128": ("01-Oct-25", "31-Dec-25", 379960, 22770, 402730, -294560, -5850, -186070, -450, -102190, 108170, -11460, 96710, -23080, 73630, 17.85),
    "127": ("01-Jul-25", "30-Sep-25", 369070, 22680, 391750, -287060, -5950, -180740, -520, -99850, 104690, None, 104690, -27100, 77590, 18.68),
    "126": ("01-Apr-25", "30-Jun-25", 352750, 8820, 361570, -274970, -6130, -176730, -550, -91560, 86600, None, 86600, -25460, 61140, 14.72),
    "125": ("01-Jan-25", "31-Mar-25", 341360, 13230, 354590, -263980, -5900, -172590, -510, -84980, 90610, None, 90610, -24330, 66280, 15.96),
    "124": ("01-Oct-24", "31-Dec-24", 349150, 10010, 359160, -270720, -6610, -168490, -500, -95120, 88440, None, 88440, -24860, 63580, 15.31),
    "129.50": ("01-Apr-25", "31-Mar-26", 1488190, 64910, 1553100, -1154070, -23940, -732390, -2070, -395670, 399030, -11460, 387570, -95460, 292110, 70.87),
}


def _row(desc, value, header="0"):
    return {"type": "Type1_Sh3_IND_AS", "Fld_SequenceID": "0", "fld_type": "1.0", "fld_desc": desc,
            "Value": None if value is None else f"{value:.4f}" if isinstance(value, (int, float)) else value,
            "Header": header}


def infy_detailed(qid: str) -> dict:
    if qid not in INFY:
        return {"table1": []}
    b, e, rev, oi, tot, exp, dep, emp, fin, oth, pbi, exc, pbt, tax, np_, eps = INFY[qid]
    rows = [_row("Type", "Audited", "2"), _row("Date Begin", b, "2"), _row("Date End", e, "2"),
            _row("Net Sales/Revenue From Operations", rev), _row("Other Income", oi), _row("Total Income", tot),
            _row("Expenditure", exp, "1"), _row("Depreciation and amortisation expense", dep),
            _row("Employee benefit expense", emp), _row("Finance Costs", fin), _row("Other Expenses", oth),
            _row("Profit after Interest but before Exceptional Items", pbi)]
    if exc is not None:
        rows.append(_row("Exceptional Item", exc))
    rows += [_row("Profit (+)/ Loss (-) from Ordinary Activities before Tax", pbt), _row("Tax", tax, "1"),
             _row("Net Profit (+)/ Loss (-) from Ordinary Activities after Tax", np_), _row("Net Profit", np_),
             _row("Basic EPS for continuing operation", eps)]
    rows += [_row(d, v) for d, v in COMMON_TAIL if v is not None]
    return {"table1": rows}


HDFC_131 = [
    ("Interest Earned/Net Income from sales/services", 834266.0), ("Income on Investments", -152535.2),
    ("Interest / discount on Advances / bills", -654583.3), ("Other Income", 138310.2), ("Total Income", 972576.2),
    ("Interest Expended", -488074.2), ("Employee Cost", -67741.7), ("Other operating expenses", -121926.1),
    ("Total Expenditure for Banks", -677742.0), ("Operating Profit Before Provisions and Contingencies", 294834.2),
    ("Provisions (other than tax) and Contingencies", -35736.2),
    ("Profit (+)/ Loss (-) from Ordinary Activities before Tax", 259098.0), ("Tax", -63998.4),
    ("Net Profit (+)/ Loss (-) from Ordinary Activities after Tax", 195099.6), ("Net Profit", 195099.6),
    ("Equity Capital", 15418.6), ("Face Value (in Rs)", 1.0), ("CET 1 Ratio", -18.87),
    ("Basic EPS before Extraordinary items", 12.66), ("Basic EPS after Extraordinary items", 12.66),
    ("Amount of Gross NPA", -358097.0), ("Amount of Net NPA", -118508.6), ("% of Gross NPAs", -1.11),
    ("% of Net NPAs", -0.37), ("Return on Assets", 0.45),
]


def hdfc_detailed(qid: str) -> dict:
    if qid != "131":
        return {"table1": []}
    rows = [_row("Type", "Un-Audited", "2"), _row("Date Begin", "01-Jul-26", "2"), _row("Date End", "30-Sep-26", "2")]
    return {"table1": rows + [_row(d, v) for d, v in HDFC_131]}


INFY_CON_131 = [
    ("Type", "Audited", "Header"), ("Date Begin", "01-Jul-26", "Header"), ("Date End", "30-Sep-26", "Header"),
    ("Description", "Amount (Rs. million)", "ColumnHeader"), ("Net Sales", "4,92,440.00", "Data"),
    ("Other Income", "8,480.00", "Data"), ("Total Income", "5,00,920.00", "Data"), ("Expenditure", "-3,90,290.00", "Data"),
    ("Profit (+)/ Loss (-) from Ordinary Activities before Tax", "1,10,630.00", "Data"), ("Tax", "-32,250.00", "Data"),
    ("Net Profit (+)/ Loss (-) from Ordinary Activities after Tax", "78,380.00", "Data"), ("Net Profit", "78,380.00", "Data"),
    ("Minority Interest", "0.00", "Data"), ("Net Profit after Mino Inter & Share of P & L", "78,380.00", "Data"),
    ("EPS after Extraordinary items (in Rs)", "-", "Data"), ("Exceptional Item", "0.00", "Data"),
]

INFY_SUMMARY = {"col1": "(in Cr.)", "col2": "Sep-26", "col3": "Jun-26", "col4": "FY25-26",
                "resultinCr": [{"title": "Revenue", "v1": "40,719.00", "v2": "39,957.00", "v3": "1,48,819.00"},
                               {"title": "Net Profit", "v1": "7,893.00", "v2": "7,249.00", "v3": "29,211.00"}]}
INFY_HEADER = {"SecurityId": "INFY", "FaceVal": "5.00", "Industry": "Computers - Software & Consulting", "EPS": "75.11",
               "PE": "15.58", "PB": "5.74", "ROE": "36.83", "Sector": "Information Technology",
               "IndustryNew": "Information Technology", "IGroup": "IT - Software",
               "ISubGroup": "Computers - Software & Consulting", "Index": "BSE SENSEX"}
INFY_TRADING = {"MktCapFull": "4,75,056.28", "MktCapFF": "4,12,239.59"}
INFY_SHP = [{"Quarter": "Sep-26", "Promoter": "13.90", "Public": "85.88", "Others": "0.00", "Total": "100.00"},
            {"Quarter": "Jun-26", "Promoter": "13.82", "Public": "85.97", "Others": "0.00", "Total": "100.00"}]
INFY_PEERS = {"Table": [
    {"scrip_cd": 500209, "Name": "INFY", "LTP": 1170.5, "Change": -1.59, "Revenue": 40719.0, "PAT": 7893.0, "OPM": 28.55,
     "NPM": 19.38, "EPS": 75.11, "PE": 15.56, "Results_QuarterName": "Sep - 26", "SHP_QuarterName": "Sep - 26",
     "PnPGrp": 577000000.0, "Public": 3573000000.0, "FII": 1350000000.0, "DII": 1500000000.0, "FACE_VALUE": 5.0},
    {"scrip_cd": 532540, "Name": "TCS", "LTP": 2619.5, "Change": 0.19, "Revenue": 60441.0, "PAT": 14104.0, "OPM": 32.17,
     "NPM": 23.34, "EPS": 145.0, "PE": 18.06, "Results_QuarterName": "Sep - 26", "FACE_VALUE": 1.0},
]}


class FakeBseApi:
    """Answers like BseApi.get from the fixture; records calls."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    def get(self, name, **p):
        self.calls.append((name, p))
        code = p.get("scripcode") or p.get("Scrip_cd") or p.get("strscripcd")
        if name == "Corp_detailedResult_Transpose_ng":
            return infy_detailed(p["Qtr"]) if code == "500209" else hdfc_detailed(p["Qtr"])
        if name == "Corp_BSEDnBResults_SEBI_Consolidated_Res_ng":
            if code == "500209" and p["strtype"] == "131":
                return [{"Description": d, "Amount": a, "RowType": t} for d, a, t in INFY_CON_131]
            return []
        if code != "500209":
            return {} if name != "TabResults_SHP" else []
        return {"TabResults_PAR": INFY_SUMMARY, "ComHeadernew": INFY_HEADER, "StockTrading": INFY_TRADING,
                "TabResults_SHP": INFY_SHP, "EQPeerGp": INFY_PEERS}.get(name)
