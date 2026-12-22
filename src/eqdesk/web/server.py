"""`eqdesk serve`: the local app, at http://127.0.0.1:8765.

Pages are built from the local store on each request (the brief is the one
`eqdesk daily` last wrote, since it carries that run's data gaps). Buttons
run `eqdesk login` and `eqdesk daily` as background jobs.

It listens on 127.0.0.1 only. Actions need POST with a per-run token, and
requests whose Host isn't this machine are refused, so other web pages open
in your browser can't trigger them. Filing headlines and feed titles are
outside text: they're escaped, and links are limited to http(s). Scripts and
styles load only from this server (see the Content-Security-Policy below).
"""

from __future__ import annotations

import html
import json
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
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

import markdown

from .. import db
from ..config import Config
from ..config import now_ist
from ..sources import kite as kite_src
from . import views
from .ui import card, esc, layout, note

SYMBOL_RE = re.compile(r"^[A-Z0-9&\-_. ]{1,30}$")
CHART_RE = re.compile(r"^!\[[^\]]*\]\(([\w.\-]+\.svg)\)[ \t]*$", re.M)
STATIC = Path(__file__).parent / "static"
STATIC_TYPES = {".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8"}
CSP = ("default-src 'none'; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")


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

    def page(self, path: str, query: dict[str, str]) -> tuple[int, str] | str:
        """(status, html) for a GET, or a path to redirect to."""
        conn = self.conn()
        try:
            if path == "/":
                t, b, ch = views.dashboard(conn, self.cfg)
                return 200, views.page(conn, t, b, "Dashboard", ch)
            if path == "/brief":
                t, b = self.brief()
                return 200, views.page(conn, t, b, "Brief")
            if path == "/outlook":
                t, b = self.outlook()
                return 200, views.page(conn, t, b, "Outlook")
            if path == "/research":
                t, b = self.research()
                return 200, views.page(conn, t, b, "Research")
            if path == "/portfolio":
                t, b, ch = views.portfolio(conn, self.cfg)
                return 200, views.page(conn, t, b, "Portfolio", ch)
            if path == "/screener":
                t, b, ch = views.screener(conn, self.cfg)
                return 200, views.page(conn, t, b, "Screener", ch)
            if path == "/grades":
                t, b, ch = views.grades_page(conn, self.cfg)
                return 200, views.page(conn, t, b, "Grades", ch)
            if path == "/events":
                t, b, ch = views.events_page(conn, self.cfg)
                return 200, views.page(conn, t, b, "Events", ch)
            if path == "/stocks":
                q = query.get("q")
                if q:
                    sym = q.strip().upper()
                    return f"/stocks/{quote(sym)}" if SYMBOL_RE.match(sym) else "/stocks"
                t, b, ch = views.stocks_index(conn, self.cfg)
                return 200, views.page(conn, t, b, "Stocks", ch)
            if path.startswith("/stocks/"):
                sym = unquote(path[len("/stocks/"):]).upper()
                if not SYMBOL_RE.match(sym):
                    return 404, views.page(conn, "Not found", "<h1>Not a symbol</h1>", "Stocks")
                known = any(conn.execute(f"SELECT 1 FROM {t} WHERE symbol=? LIMIT 1", (sym,)).fetchone()
                            for t in ("securities", "prices_daily", "holdings_snapshots", "trades"))
                if not known:
                    return 404, views.page(conn, sym, f"<h1>{esc(sym)}</h1>" + note(
                        "Nothing stored for this symbol. Add it to <code>config/watchlist.yaml</code> and sync, "
                        "or run <code>eqdesk backfill</code> once for the whole market."), "Stocks")
                tab = query.get("tab") or "summary"
                if tab not in dict(views.TABS):
                    tab = "summary"
                t, b, ch = views.stock(conn, self.cfg, sym, tab, query)
                return 200, views.page(conn, t, b, "Stocks", ch)
            if path == "/status":
                t, b = self.status(conn)
                return 200, views.page(conn, t, b, "Status", refresh=3 if self.jobs.running() else None)
            return 404, views.page(conn, "Not found", "<h1>Not found</h1>", "")
        finally:
            conn.close()

    def api(self, path: str, query: dict[str, str]) -> tuple[str, str] | None:
        """(content type, body) for data endpoints."""
        conn = self.conn()
        try:
            if path == "/api/search":
                return "application/json", json.dumps(views.search(conn, query.get("q", "")))
            if path == "/screener.csv":
                return "text/csv; charset=utf-8", views.screener_csv(conn)
        finally:
            conn.close()
        return None

    def brief(self) -> tuple[str, str]:
        p = self.cfg.reports_dir / "briefs" / "latest.md"
        if p.exists():
            when = datetime.fromtimestamp(p.stat().st_mtime).strftime("%d %b %H:%M")
            head = (f'<div class="head mb"><div class="muted">Written by the last <code>eqdesk daily</code> run, {when}.'
                    f'</div><div>{self._sync_button()}</div></div>')
            return "Brief", head + card('<div class="md">' + render_md(p.read_text(encoding="utf-8")) + "</div>")
        return "Brief", ("<h1>No brief yet</h1>" + card("<p>Log in to Kite and run a sync to write the first one.</p>"
                                                         + self._actions()))

    def outlook(self) -> tuple[str, str]:
        p = self.cfg.reports_dir / "outlook" / "latest.md"
        if p.exists():
            when = datetime.fromtimestamp(p.stat().st_mtime).strftime("%d %b %H:%M")
            head = (f'<div class="head mb"><div class="muted">Written by <code>eqdesk outlook</code>, {when}. '
                    f'Run it in the evening for the next session, and again before 9:15 with GIFT Nifty '
                    f'(<code>eqdesk outlook --gift 25430</code>).</div></div>')
            return "Outlook", head + card('<div class="md">' + render_md(p.read_text(encoding="utf-8")) + "</div>")
        return "Outlook", ("<h1>No outlook yet</h1>" + card(
            "<p>Run <code>eqdesk research</code> once, then <code>eqdesk outlook</code> each evening and before the open.</p>"))

    def research(self) -> tuple[str, str]:
        """The statistical reports the CLI writes: grades backtest and event study."""
        parts = []
        for name, cmd in (("research.md", "eqdesk research"), ("event_study.md", "eqdesk study"),
                          ("grades_backtest.md", "eqdesk grades --backtest")):
            p = self.cfg.reports_dir / name
            if p.exists():
                when = datetime.fromtimestamp(p.stat().st_mtime).strftime("%d %b %Y %H:%M")
                parts.append(card('<div class="md">' + render_md(p.read_text(encoding="utf-8")) + "</div>"
                                  f'<p class="tiny">Written by <code>{cmd}</code>, {when}.</p>'))
            else:
                parts.append(card(f'<p class="empty">Not run yet: <code>{cmd}</code> writes it.</p>',
                                  name.replace("_", " ").replace(".md", "").capitalize()))
        return "Research", '<div class="grid">' + "".join(parts) + "</div>"

    def status(self, conn) -> tuple[str, str]:
        s = kite_src.load_session(self.cfg)
        kite = (f"Logged in to Kite until <b>{esc(s['expires_at'][:16].replace('T', ' '))}</b>." if s
                else "Not logged in to Kite today.")
        rows = conn.execute("SELECT source, MAX(started_at) AS at, ok, message FROM sync_log GROUP BY source "
                            "ORDER BY source").fetchall()
        from .. import universe

        n = len(universe.members(conn))
        px = conn.execute("SELECT COUNT(DISTINCT symbol), MAX(date) FROM prices_daily").fetchone()
        nres = conn.execute("SELECT COUNT(DISTINCT symbol) FROM results_lines").fetchone()[0]
        ngr = conn.execute("SELECT COUNT(DISTINCT symbol), MAX(as_of) FROM grades").fetchone()
        parts = ['<div class="head mb"><h1>Status</h1></div>',
                 f'<div class="grid g2">{card(f"<p>{kite}</p>" + self._actions(), "Kite and sync")}'
                 + card(f'<dl class="stats" style="border:0;margin:0;padding:0">'
                        f'<div><dt>Followed</dt><dd>{n}</dd></div>'
                        f'<div><dt>Symbols with prices</dt><dd>{px[0]}</dd></div>'
                        f'<div><dt>Latest price date</dt><dd>{esc(px[1] or "none")}</dd></div>'
                        f'<div><dt>Stocks with results</dt><dd>{nres}</dd></div>'
                        f'<div><dt>Stocks graded</dt><dd>{ngr[0]}</dd></div>'
                        f'<div><dt>Grades as of</dt><dd>{esc(ngr[1] or "never")}</dd></div></dl>', "Store") + "</div>"]
        if self.jobs.name:
            state = "running" if self.jobs.running() else f"finished (exit {self.jobs.proc.returncode})"
            parts.append(card(f"<pre>{esc(self.jobs.log(self.jobs.name)) or 'no output yet'}</pre>",
                              f"Last job: {self.jobs.name}, {state}"))
        if rows:
            body = "".join(
                f"<tr><td>{esc(r['source'])}</td><td>{esc((r['at'] or '')[:16].replace('T', ' '))}</td>"
                f"<td><span class='{'up' if r['ok'] else 'down'}'>{'ok' if r['ok'] else 'failed'}</span></td>"
                f"<td style='white-space:normal'>{esc(r['message'] or '')}</td></tr>" for r in rows)
            parts.append(card('<div class="tw"><table class="t"><thead><tr><th>Source</th><th>At</th><th>Result</th>'
                              f'<th>Note</th></tr></thead><tbody>{body}</tbody></table></div>', "Last syncs", cls_="flush"))
        doc = self.cfg.reports_dir / "doctor.md"
        if doc.exists():
            parts.append(card('<div class="md">' + render_md(doc.read_text(encoding="utf-8")) + "</div>",
                              "Last doctor report"))
        parts.append('<p class="muted">Run <code>eqdesk doctor</code> in Terminal to check every live source.</p>')
        return "Status", '<div class="grid">' + "".join(parts) + "</div>"

    def _form(self, job: str, label: str, alt: bool = False) -> str:
        return (f'<form method="post" action="/run/{job}" style="display:inline">'
                f'<input type="hidden" name="token" value="{self.token}">'
                f'<button class="{"alt" if alt else ""}">{label}</button></form>')

    def _sync_button(self) -> str:
        return self._form("daily", "Sync now", alt=True)

    def _actions(self) -> str:
        if self.jobs.running():
            return f"<p><b>{esc(self.jobs.name)}</b> is running… this page updates by itself.</p>"
        return (f"<p>{self._form('login', 'Log in to Kite')} {self._form('daily', 'Sync everything', alt=True)}</p>"
                '<p class="muted">Log in opens Kite in a new tab; enter your password and TOTP there. '
                "A full sync takes a few minutes (longer the first time).</p>")


def make_handler(site: Site, port: int):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        server_version = "eqdesk"

        def log_message(self, *args):    # quiet terminal
            pass

        def _host_ok(self) -> bool:
            return self.headers.get("Host", "") in allowed_hosts

        def _send(self, code: int, body: str | bytes, ctype: str = "text/html; charset=utf-8", cache: bool = False):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "max-age=300" if cache else "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP)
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
            query = {k: v[0] for k, v in parse_qs(u.query).items()}
            if path.startswith("/static/"):
                name = path[len("/static/"):]
                f = STATIC / name
                if "/" in name or name.startswith(".") or f.suffix not in STATIC_TYPES or not f.is_file():
                    return self._send(404, "not found", "text/plain")
                return self._send(200, f.read_bytes(), STATIC_TYPES[f.suffix], cache=True)
            try:
                res = site.api(path, query)
                if res:
                    return self._send(200, res[1], res[0])
                res = site.page(path, query)
                if isinstance(res, str):
                    return self._redirect(res)
                return self._send(*res)
            except Exception as exc:     # show the problem instead of a dropped connection
                return self._send(500, layout("Error", f"<h1>Something failed</h1><pre>{esc(repr(exc))}</pre>"))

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
