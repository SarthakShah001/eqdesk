"""The local web view: pages render, outside text can't inject HTML, actions need the token."""

from __future__ import annotations

import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta
from http.server import ThreadingHTTPServer

import pytest

from eqdesk import web
from eqdesk.portfolio import snapshot, trades

from conftest import FakeKite


def test_render_md_neutralises_outside_text():
    md = ("| Stock | 1Y |\n|---|---:|\n| [ABC](ABC.md) | +4.0% |\n| X | -2.5% |\n\n"
          "- **ABC** · Results: <script>alert(1)</script> & co<br>summary [filing](javascript:alert(2))\n\n"
          "![chart](ABC.svg)\n\n> Prices are 9 days old\n\nDetails: reports/portfolio/README.md\n")
    out = web.render_md(md, {"ABC.svg": "<svg><text>ok</text></svg>"})
    assert "<script>" not in out and "&lt;script&gt;" in out
    assert 'href="#"' in out and "javascript:" not in out.split('href="#"')[0][-50:]
    assert "<br>" in out and "&amp; co" in out
    assert 'href="/stocks/ABC"' in out
    assert '<td style="text-align: right;" class="up">+4.0%</td>' in out
    assert 'class="down">-2.5%</td>' in out
    assert '<div class="chart"><svg><text>ok</text></svg></div>' in out
    assert "<blockquote>" in out and 'href="/portfolio"' in out
    after = web.render_md("![c](A.svg)\n\n- one\n- two\n", {"A.svg": "<svg/>"})
    assert "<li>one</li>" in after and "<li>two</li>" in after


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(cfg, conn, today):
    k = FakeKite(today)
    snapshot.store_holdings(conn, k.holdings(), today)
    trades.import_rows(conn, [{"symbol": "ICICIBANK", "trade_date": (today - timedelta(days=400)).isoformat(),
                               "trade_type": "buy", "quantity": "10", "price": "1000", "exchange": "NSE",
                               "segment": "EQ", "trade_id": "1"}], "console_tradebook")
    port = _free_port()
    site = web.Site(cfg, token="TOKEN123")
    started = []
    site.jobs.start = lambda name: started.append(name) or "started"
    httpd = ThreadingHTTPServer(("127.0.0.1", port), web.make_handler(site, port))
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{port}", started
    httpd.shutdown()
    httpd.server_close()


def _get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.status, r.read().decode()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def test_pages_render(server):
    base, _ = server
    code, body = _get(base + "/")
    assert code == 200 and "No brief yet" in body and 'name="token" value="TOKEN123"' in body
    code, body = _get(base + "/portfolio")
    assert code == 200 and "<h1>Portfolio</h1>" in body and "ICICIBANK" in body and "<table>" in body
    code, body = _get(base + "/stocks")
    assert code == 200 and "Stock pages" in body
    code, body = _get(base + "/stocks/icicibank")
    assert code == 200 and "Your position" in body
    code, body = _get(base + "/stocks/NOPE")
    assert "Nothing stored" in body
    code, body = _get(base + "/status")
    assert code == 200 and "Not logged in to Kite today" in body
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(base + "/stocks/%3Cx%3E")
    assert e.value.code == 404


def test_search_redirects(server):
    base, _ = server
    opener = urllib.request.build_opener(NoRedirect)
    with pytest.raises(urllib.error.HTTPError) as e:
        opener.open(base + "/stocks?q=infy", timeout=10)
    assert e.value.code == 303 and e.value.headers["Location"] == "/stocks/INFY"


def test_actions_need_token_and_local_host(server):
    base, started = server
    data = urllib.parse.urlencode({"token": "wrong"}).encode()
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(urllib.request.Request(base + "/run/daily", data=data), timeout=10)
    assert e.value.code == 403 and started == []
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(base + "/", headers={"Host": "evil.example:80"})
    assert e.value.code == 403
    opener = urllib.request.build_opener(NoRedirect)
    data = urllib.parse.urlencode({"token": "TOKEN123"}).encode()
    with pytest.raises(urllib.error.HTTPError) as e:     # 303 to /status
        opener.open(urllib.request.Request(base + "/run/daily", data=data), timeout=10)
    assert e.value.code == 303 and started == ["daily"]


def test_jobs_refuse_unknown_names(cfg):
    assert web.Jobs(cfg).start("rm") == "unknown job"
