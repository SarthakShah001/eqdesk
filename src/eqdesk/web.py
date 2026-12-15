"""`eqdesk serve`: a local web view of the desk, at http://127.0.0.1:8765.

Pages are built from the local store on each request (the brief is the one
`eqdesk daily` last wrote, since it carries that run's data gaps). Buttons
run `eqdesk login` and `eqdesk daily` as background jobs.

It listens on 127.0.0.1 only. Actions need POST with a per-run token, and
requests whose Host isn't this machine are refused, so other web pages open
in your browser can't trigger them. Filing headlines and feed titles are
outside text: they're escaped, and links are limited to http(s).
"""

from __future__ import annotations

import html
import os
import re
import secrets
import subprocess
import sys
import threading
import webbrowser
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlparse

import markdown

from . import db, universe
from .config import Config, now_ist
from .sources import kite as kite_src

SYMBOL_RE = re.compile(r"^[A-Z0-9&\-_.]{1,30}$")
CHART_RE = re.compile(r"^!\[[^\]]*\]\(([\w.\-]+\.svg)\)[ \t]*$", re.M)

CSS = """
:root { --text:#191919; --text2:#666; --line:#e6e6e6; --bg:#fff; --soft:#f6f7f9; --accent:#257de0;
        --up:#1a7f37; --down:#cf222e; }
* { box-sizing: border-box; }
body { margin:0; font:15px/1.55 -apple-system, "Segoe UI", Helvetica, Arial, sans-serif; color:var(--text); background:var(--bg); }
header { position:sticky; top:0; z-index:2; background:#fff; border-bottom:1px solid var(--line); }
header .in { max-width:1080px; margin:0 auto; padding:10px 20px; display:flex; gap:22px; align-items:center; }
header .brand { font-weight:700; letter-spacing:.2px; }
header nav a { color:var(--text2); text-decoration:none; margin-right:16px; padding:6px 0; }
header nav a.on { color:var(--text); border-bottom:2px solid var(--accent); }
header form { margin-left:auto; }
header input { font:inherit; padding:5px 10px; border:1px solid var(--line); border-radius:6px; width:150px; text-transform:uppercase; }
main { max-width:1080px; margin:0 auto; padding:18px 20px 60px; }
h1 { font-size:26px; margin:10px 0 6px; } h2 { font-size:19px; margin:30px 0 8px; padding-top:6px; border-top:1px solid var(--line); }
h3 { font-size:16px; margin:20px 0 6px; }
a { color:var(--accent); }
table { border-collapse:collapse; margin:8px 0 14px; font-variant-numeric:tabular-nums; display:block; overflow-x:auto; max-width:100%; }
th, td { padding:6px 10px; border-bottom:1px solid var(--line); white-space:nowrap; }
th { text-align:left; color:var(--text2); font-weight:600; font-size:13px; background:var(--soft); }
td.up { color:var(--up); } td.down { color:var(--down); }
em { color:var(--text2); }
blockquote { margin:10px 0; padding:8px 14px; background:#fff8e6; border-left:3px solid #f0b400; }
.chart { margin:10px 0 6px; } .chart svg { max-width:100%; height:auto; }
.card { background:var(--soft); border:1px solid var(--line); border-radius:10px; padding:14px 16px; margin:12px 0; }
button { font:inherit; padding:7px 14px; border-radius:7px; border:1px solid var(--accent); background:var(--accent); color:#fff; cursor:pointer; }
button.alt { background:#fff; color:var(--accent); }
pre { background:var(--soft); padding:10px; border-radius:8px; overflow:auto; font-size:12.5px; max-height:420px; }
.muted { color:var(--text2); font-size:13px; }
"""


# ------------------------------------------------------------------ markdown to safe HTML


def _safe_href(m: re.Match) -> str:
    url = html.unescape(m.group(2))
    ok = url.startswith(("http://", "https://", "/", "#"))
    return f'{m.group(1)}="{html.escape(url, quote=True) if ok else "#"}"'


def render_md(md_text: str, charts: dict[str, str] | None = None) -> str:
    """Markdown to HTML with outside text neutralised and charts inlined."""
    charts = charts or {}
    holes: dict[str, str] = {}

    def hole(m: re.Match) -> str:
        svg = charts.get(m.group(1))
        if not svg:
            return ""
        key = f"CHARTSLOT{len(holes)}X"
        holes[key] = f'<div class="chart">{svg}</div>'
        return key

    text = CHART_RE.sub(hole, md_text)
    # no raw HTML from page content: escape every "<", then allow back the one tag we emit
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace("&lt;br>", "<br>")
    out = markdown.markdown(text, extensions=["tables", "sane_lists"], output_format="html")
    # internal page links written for the markdown files, then everything else must be http(s)
    out = re.sub(r'href="(?:\.\./stocks/)?([A-Z0-9&\-_.]+)\.md"', lambda m: f'href="/stocks/{quote(m.group(1))}"', out)
    out = re.sub(r'(href|src)="([^"]*)"', _safe_href, out)
    out = out.replace("reports/portfolio/README.md", '<a href="/portfolio">the portfolio page</a>')
    # colour signed figures (the sign stays, so colour is never the only cue)
    out = re.sub(r'<td([^>]*)>(\+[\d.,]+%)</td>', r'<td\1 class="up">\2</td>', out)
    out = re.sub(r'<td([^>]*)>(-₹?[\d.,]+%?)</td>', r'<td\1 class="down">\2</td>', out)
    for key, svg in holes.items():
        out = out.replace(f"<p>{key}</p>", svg).replace(key, svg)
    return out


# ------------------------------------------------------------------ background jobs


class Jobs:
    """At most one `eqdesk login` or `eqdesk daily` at a time, output to data/web/<job>.log."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.name: str | None = None
        self.started: datetime | None = None
        self.dir = cfg.data_dir / "web"

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, name: str) -> str:
        if name not in ("login", "daily"):
            return "unknown job"
        with self.lock:
            if self.running():
                return f"{self.name} is still running"
            self.dir.mkdir(parents=True, exist_ok=True)
            log = open(self.dir / f"{name}.log", "w", encoding="utf-8")
            env = dict(os.environ, EQDESK_ROOT=str(self.cfg.root), PYTHONUNBUFFERED="1")
            self.proc = subprocess.Popen([sys.executable, "-m", "eqdesk.cli", name], cwd=str(self.cfg.root),
                                         stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env)
            self.name, self.started = name, now_ist()
            return f"started {name}"

    def log(self, name: str) -> str:
        p = self.dir / f"{name}.log"
        return p.read_text(encoding="utf-8", errors="replace")[-20000:] if p.exists() else ""


# ------------------------------------------------------------------ pages


class Site:
    def __init__(self, cfg: Config, token: str | None = None):
        self.cfg = cfg
        self.token = token or secrets.token_urlsafe(16)
        self.jobs = Jobs(cfg)

    def conn(self):
        return db.connect(self.cfg.db_path)

    def layout(self, title: str, body: str, active: str = "", refresh: int | None = None) -> str:
        nav = "".join(f'<a href="{u}" class="{"on" if active == k else ""}">{k}</a>'
                      for k, u in (("Brief", "/"), ("Portfolio", "/portfolio"), ("Stocks", "/stocks"), ("Status", "/status")))
        meta = f'<meta http-equiv="refresh" content="{refresh}">' if refresh else ""
        return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">{meta}'
                f'<meta name="viewport" content="width=device-width, initial-scale=1">'
                f"<title>{html.escape(title)} · eqdesk</title><style>{CSS}</style></head><body>"
                f'<header><div class="in"><span class="brand">eqdesk</span><nav>{nav}</nav>'
                f'<form action="/stocks" method="get"><input name="q" placeholder="Symbol" aria-label="Open a stock page"></form>'
                f"</div></header><main>{body}</main></body></html>")

    def brief(self) -> tuple[str, str]:
        p = self.cfg.reports_dir / "briefs" / "latest.md"
        if p.exists():
            when = datetime.fromtimestamp(p.stat().st_mtime).strftime("%d %b %H:%M")
            body = render_md(p.read_text(encoding="utf-8"))
            note = f'<p class="muted">Written by the last <code>eqdesk daily</code> run, {when}. {self._sync_button()}</p>'
            return "Brief", note + body
        return "Brief", ("<h1>No brief yet</h1><p>Log in to Kite and run a sync to write the first one.</p>"
                         + self._actions())

    def portfolio(self) -> tuple[str, str]:
        from .pages import portfolio as page

        conn = self.conn()
        try:
            md, charts = page.build(conn, self.cfg)
        finally:
            conn.close()
        return "Portfolio", render_md(md, charts)

    def stocks(self, q: str | None = None) -> tuple[str, str] | str:
        if q:
            sym = q.strip().upper()
            return f"/stocks/{quote(sym)}" if SYMBOL_RE.match(sym) else "/stocks"
        from .pages import stock

        conn = self.conn()
        try:
            md = stock.index_md(conn, universe.members(conn))
        finally:
            conn.close()
        return "Stocks", render_md(md) + '<p class="muted">Any symbol in the store opens from the box at the top right.</p>'

    def stock(self, sym: str) -> tuple[str, str] | None:
        from .pages import stock

        if not SYMBOL_RE.match(sym):
            return None
        conn = self.conn()
        try:
            known = any(conn.execute(f"SELECT 1 FROM {t} WHERE symbol=? LIMIT 1", (sym,)).fetchone()
                        for t in ("securities", "prices_daily", "holdings_snapshots", "trades"))
            if not known:
                return sym, (f"<h1>{html.escape(sym)}</h1><p>Nothing stored for this symbol. Add it to "
                             "<code>config/watchlist.yaml</code> and sync.</p>")
            md, svg = stock.build(conn, self.cfg, sym)
        finally:
            conn.close()
        return sym, render_md(md, {f"{sym}.svg": svg})

    def status(self) -> tuple[str, str]:
        s = kite_src.load_session(self.cfg)
        kite = (f"Logged in to Kite until {html.escape(s['expires_at'][:16].replace('T', ' '))}." if s
                else "Not logged in to Kite today.")
        conn = self.conn()
        try:
            rows = conn.execute("SELECT source, MAX(started_at) AS at, ok, message FROM sync_log GROUP BY source "
                                "ORDER BY source").fetchall()
            n = len(universe.members(conn))
            px = conn.execute("SELECT COUNT(DISTINCT symbol), MAX(date) FROM prices_daily").fetchone()
        finally:
            conn.close()
        parts = [f"<h1>Status</h1><div class='card'><p>{kite}</p>{self._actions()}</div>",
                 f"<p>{n} stocks followed; prices for {px[0]} symbols, latest {html.escape(px[1] or 'none')}.</p>"]
        if self.jobs.name:
            state = "running" if self.jobs.running() else f"finished (exit {self.jobs.proc.returncode})"
            parts.append(f"<h2>Last job: {html.escape(self.jobs.name)}, {state}</h2>"
                         f"<pre>{html.escape(self.jobs.log(self.jobs.name)) or 'no output yet'}</pre>")
        if rows:
            parts.append("<h2>Last syncs</h2><table><tr><th>Source</th><th>At</th><th>Result</th><th>Note</th></tr>" + "".join(
                f"<tr><td>{html.escape(r['source'])}</td><td>{html.escape((r['at'] or '')[:16].replace('T', ' '))}</td>"
                f"<td class='{'up' if r['ok'] else 'down'}'>{'ok' if r['ok'] else 'failed'}</td>"
                f"<td>{html.escape(r['message'] or '')}</td></tr>" for r in rows) + "</table>")
        doc = self.cfg.reports_dir / "doctor.md"
        if doc.exists():
            parts.append("<h2>Last doctor report</h2>" + render_md(doc.read_text(encoding="utf-8")))
        parts.append('<p class="muted">Run <code>eqdesk doctor</code> in Terminal to check every live source.</p>')
        return "Status", "".join(parts)

    def _form(self, job: str, label: str, alt: bool = False) -> str:
        return (f'<form method="post" action="/run/{job}" style="display:inline">'
                f'<input type="hidden" name="token" value="{self.token}">'
                f'<button class="{"alt" if alt else ""}">{label}</button></form>')

    def _sync_button(self) -> str:
        return self._form("daily", "Sync now", alt=True)

    def _actions(self) -> str:
        if self.jobs.running():
            return f"<p><b>{html.escape(self.jobs.name)}</b> is running… this page updates by itself.</p>"
        return (f"<p>{self._form('login', 'Log in to Kite')} {self._form('daily', 'Sync everything', alt=True)}</p>"
                '<p class="muted">Log in opens Kite in a new tab; enter your password and TOTP there. '
                "A full sync takes a minute or two (longer the first time).</p>")


def make_handler(site: Site, port: int):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        server_version = "eqdesk"

        def log_message(self, *args):    # quiet terminal
            pass

        def _host_ok(self) -> bool:
            return self.headers.get("Host", "") in allowed_hosts

        def _send(self, code: int, body: str, ctype: str = "text/html; charset=utf-8"):
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; "
                                                        "form-action 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(data)

        def _redirect(self, to: str):
            self.send_response(HTTPStatus.SEE_OTHER)
            self.send_header("Location", to)
            self.end_headers()

        def do_GET(self):  # noqa: N802
            if not self._host_ok():
                return self._send(403, "forbidden", "text/plain")
            u = urlparse(self.path)
            path = u.path.rstrip("/") or "/"
            try:
                if path == "/":
                    t, b = site.brief()
                    return self._send(200, site.layout(t, b, "Brief"))
                if path == "/portfolio":
                    t, b = site.portfolio()
                    return self._send(200, site.layout(t, b, "Portfolio"))
                if path == "/stocks":
                    res = site.stocks(parse_qs(u.query).get("q", [None])[0])
                    if isinstance(res, str):
                        return self._redirect(res)
                    return self._send(200, site.layout(res[0], res[1], "Stocks"))
                if path.startswith("/stocks/"):
                    res = site.stock(unquote(path[len("/stocks/"):]).upper())
                    if res is None:
                        return self._send(404, site.layout("Not found", "<h1>Not a symbol</h1>", "Stocks"))
                    return self._send(200, site.layout(res[0], res[1], "Stocks"))
                if path == "/status":
                    t, b = site.status()
                    return self._send(200, site.layout(t, b, "Status", refresh=3 if site.jobs.running() else None))
            except Exception as exc:     # show the problem instead of a dropped connection
                return self._send(500, site.layout("Error", f"<h1>Something failed</h1><pre>{html.escape(repr(exc))}</pre>"))
            return self._send(404, site.layout("Not found", "<h1>Not found</h1>"))

        def do_POST(self):  # noqa: N802
            if not self._host_ok():
                return self._send(403, "forbidden", "text/plain")
            n = min(int(self.headers.get("Content-Length") or 0), 4096)
            form = parse_qs(self.rfile.read(n).decode("utf-8", "replace"))
            if not secrets.compare_digest(form.get("token", [""])[0], site.token):
                return self._send(403, "stale page: reload and try again", "text/plain")
            path = urlparse(self.path).path
            if path.startswith("/run/"):
                site.jobs.start(path[len("/run/"):])
                return self._redirect("/status")
            return self._send(404, "not found", "text/plain")

    return Handler


def serve(cfg: Config, port: int = 8765, open_browser: bool = True) -> None:
    db.connect(cfg.db_path).close()          # apply migrations before the first page
    site = Site(cfg)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(site, port))
    url = f"http://127.0.0.1:{port}/"
    print(f"eqdesk is running at {url}  (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        httpd.server_close()
