"""Canned answers for the outlook's outside sources, in the shapes they were served (Dec 2026)."""

from __future__ import annotations

import io
import json

CBOE_SPX = "DATE,SPX\n12/16/2026,7180.10\n12/17/2026,7205.55\n12/18/2026,7301.00\n12/21/2026,7349.16\n"
CBOE_VIX = ("DATE,OPEN,HIGH,LOW,CLOSE\n12/16/2026,24.42,25.36,23.23,23.77\n12/17/2026,22.76,22.76,20.05,20.38\n"
            "12/18/2026,21.19,21.19,17.15,17.39\n12/21/2026,17.74,17.94,16.85,17.00\n")
TREASURY = ('Date,"1 Mo","1.5 Month","2 Mo","3 Mo","4 Mo","6 Mo","1 Yr","2 Yr","3 Yr","5 Yr","7 Yr","10 Yr","20 Yr","30 Yr"\n'
            "12/21/2026,4.31,4.38,4.45,4.45,4.54,4.65,4.76,4.86,4.86,4.86,4.93,5.02,5.44,5.41\n"
            "12/18/2026,4.31,4.35,4.44,4.42,4.52,4.61,4.74,4.81,4.82,4.82,4.88,4.98,5.41,5.37\n")


def _row(*cells, tag="td"):
    return "<tr>" + "".join(f"<{tag}>{c}</{tag}>" for c in cells) + "</tr>"


NSDL = ("<html><body><table>"
        + _row("Stock exchanges compile the provisional FII/FPI trade data ...")
        + _row("Daily Trends in FPI Investments on 22-Dec-2026")
        + _row("Reporting Date", "Debt/Debt-VRR/Equity/Hybrid", "Investment Route", "Gross Purchases(Rs. Crore)",
               "Gross Sales (Rs. Crore)", "Net Investment (Rs. Crore)", "Net Investment US($) million",
               "Conversion (1 USD TO INR)*", tag="th")
        + _row("22-Dec-2026", "Equity", "Stock Exchange", "15169.71", "23275.47", "(8105.76)", "(877.69)", "Rs.92.3532")
        + _row("Primary market &amp; others", "8.79", "0.00", "8.79", "0.95")
        + _row("Sub-total", "15178.50", "23275.47", "(8096.97)", "(876.74)")
        + _row("Debt-General Limit", "Stock Exchange", "39.36", "213.41", "(174.05)", "(18.85)")
        + _row("Sub-total", "39.36", "282.43", "(243.07)", "(26.32)")
        + _row("Mutual Funds", "Equity schemes", "1281.86", "20.51", "1261.35", "136.58")
        + _row("Sub-total", "1297.38", "121.36", "1176.02", "127.35")
        + _row("Total", "17028.17", "24603.54", "(7575.37)", "(820.25)")
        + _row("Note")
        + _row("Reporting Date", "Derivative Products", "Buy", "Sell", "Open Interest at the end of the date", tag="th")
        + _row("No. of Contracts", "Amount in Crore", "No. of Contracts", "Amount in Crore", "No. of Contracts",
               "Amount in Crore")
        + _row("22-Dec-2026", "Index Futures", "5000.00", "873.95", "10168.00", "1800.91", "190547.00", "32786.39")
        + _row("Index Options", "11956008.00", "2007502.22", "11996080.00", "2013590.99", "3520133.00", "596631.67")
        + "</table></body></html>")

CALENDAR = json.dumps([
    {"title": "Core PCE Price Index m/m", "country": "USD", "date": "2026-12-23T08:30:00-05:00", "impact": "High",
     "forecast": "0.2%", "previous": "0.3%"},
    {"title": "Final GDP q/q", "country": "USD", "date": "2026-12-23T08:30:00-05:00", "impact": "Medium",
     "forecast": "4.3%", "previous": "4.3%"},
    {"title": "BOJ Summary of Opinions", "country": "JPY", "date": "2026-12-27T18:50:00-05:00", "impact": "Low",
     "forecast": "", "previous": ""},
    {"title": "Bank Holiday", "country": "USD", "date": "2026-12-25T08:00:00-05:00", "impact": "Holiday",
     "forecast": "", "previous": ""},
])

FRED_BRENT = json.dumps({"observations": [{"date": "2026-12-18", "value": "90.01"}, {"date": "2026-12-19", "value": "."},
                                          {"date": "2026-12-21", "value": "90.61"}]})


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOpener:
    """Answers urllib requests by URL; records them. `fail` lists URL fragments that raise."""

    def __init__(self, fail=()):
        self.urls: list[str] = []
        self.fail = tuple(fail)

    def __call__(self, req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        self.urls.append(url)
        if any(f in url for f in self.fail):
            raise OSError("connection refused")
        if "cboe.com" in url:
            body = CBOE_SPX if "/SPX_" in url else CBOE_VIX if "/VIX_" in url else "DATE,X\n12/21/2026,1.0\n"
        elif "treasury.gov" in url:
            body = TREASURY
        elif "nsdl" in url:
            body = NSDL
        elif "faireconomy" in url:
            body = CALENDAR
        elif "stlouisfed" in url:
            body = FRED_BRENT
        else:
            raise OSError(f"unexpected URL {url}")
        return _Resp(body.encode())
