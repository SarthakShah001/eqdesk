"""Kite Connect: login, session storage, instruments, quotes, holdings.

The access token is stored in data/secrets/kite_session.json (git-ignored,
mode 600). Kite access tokens expire at 6 AM IST the next day, so a daily
manual login is part of how Kite Connect works; this module never automates
the password or TOTP step.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import webbrowser
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Iterable, Protocol
from urllib.parse import parse_qs, urlparse

from ..config import IST, Config, now_ist


class KiteLike(Protocol):
    """The subset of kiteconnect.KiteConnect this project uses (lets tests pass a fake)."""

    def instruments(self, exchange: str | None = None) -> list[dict]: ...
    def quote(self, *instruments: Any) -> dict: ...
    def holdings(self) -> list[dict]: ...
    def positions(self) -> dict: ...
    def margins(self, segment: str | None = None) -> dict: ...


class KiteNotReady(RuntimeError):
    pass


def _session_path(cfg: Config) -> Path:
    return cfg.secrets_dir / "kite_session.json"


def _token_expiry(login_at: datetime) -> datetime:
    """Kite tokens expire at 06:00 IST on the day after login (or the same day if before 6 AM)."""
    six = login_at.astimezone(IST).replace(hour=6, minute=0, second=0, microsecond=0)
    return six if login_at.astimezone(IST) < six else six + timedelta(days=1)


def save_session(cfg: Config, access_token: str, user_id: str | None) -> None:
    cfg.secrets_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(cfg.secrets_dir, 0o700)
    path = _session_path(cfg)
    login_at = now_ist()
    payload = {
        "access_token": access_token,
        "user_id": user_id,
        "login_at": login_at.isoformat(),
        "expires_at": _token_expiry(login_at).isoformat(),
    }
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(payload, f)


def load_session(cfg: Config) -> dict | None:
    path = _session_path(cfg)
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if datetime.fromisoformat(data["expires_at"]) <= now_ist():
        return None
    return data


def _new_client(cfg: Config):
    from kiteconnect import KiteConnect

    if not cfg.secrets.kite_api_key:
        raise KiteNotReady("KITE_API_KEY is not set (add it to .env)")
    return KiteConnect(api_key=cfg.secrets.kite_api_key)


def client(cfg: Config) -> "KiteLike":
    """An authenticated KiteConnect client, or KiteNotReady with the reason."""
    kite = _new_client(cfg)
    session = load_session(cfg)
    if not session:
        raise KiteNotReady("no valid Kite session today; run `eqdesk login`")
    kite.set_access_token(session["access_token"])
    return kite


def _extract_request_token(text: str) -> str:
    text = text.strip()
    if "request_token=" in text:
        qs = parse_qs(urlparse(text).query)
        tokens = qs.get("request_token")
        if tokens:
            return tokens[0]
    return text


def _wait_for_callback(redirect_url: str, timeout: int = 300) -> str | None:
    parsed = urlparse(redirect_url)
    if parsed.hostname not in {"127.0.0.1", "localhost"} or not parsed.port:
        return None
    captured: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            qs = parse_qs(urlparse(self.path).query)
            token = (qs.get("request_token") or [None])[0]
            if token and (qs.get("status") or ["success"])[0] == "success":
                captured["token"] = token
                body = b"Kite login received. You can close this tab."
            else:
                body = b"No request_token in this redirect."
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # keep tokens out of the terminal
            pass

    server = HTTPServer(("127.0.0.1", parsed.port), Handler)
    server.timeout = 1
    deadline = time.monotonic() + timeout
    while "token" not in captured and time.monotonic() < deadline:
        server.handle_request()
    server.server_close()
    return captured.get("token")


def login(cfg: Config, open_browser: bool = True) -> str:
    """Interactive Kite login. Returns the Kite user id."""
    if not cfg.secrets.kite_api_secret:
        raise KiteNotReady("KITE_API_SECRET is not set (add it to .env)")
    kite = _new_client(cfg)
    url = kite.login_url()
    print("Log in to Kite in your browser:\n  " + url)
    if open_browser:
        threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()

    token = None
    if cfg.secrets.kite_redirect_url:
        print("Waiting for the redirect on " + cfg.secrets.kite_redirect_url + " ...")
        token = _wait_for_callback(cfg.secrets.kite_redirect_url)
    if not token:
        pasted = input("Paste the full URL you were redirected to (or just the request_token): ")
        token = _extract_request_token(pasted)
    if not token:
        raise KiteNotReady("no request_token received")

    data = kite.generate_session(token, api_secret=cfg.secrets.kite_api_secret)
    save_session(cfg, data["access_token"], data.get("user_id"))
    return data.get("user_id") or "?"


# ---------------------------------------------------------------- instruments


def sync_instruments(conn: sqlite3.Connection, kite: KiteLike, exchanges: Iterable[str]) -> int:
    """Replace the instrument snapshot for the given exchanges. Returns rows written."""
    today = now_ist().date().isoformat()
    total = 0
    for exch in exchanges:
        rows = kite.instruments(exch)
        conn.execute("DELETE FROM instruments WHERE exchange = ?", (exch,))
        conn.executemany(
            """INSERT OR REPLACE INTO instruments
               (instrument_token, exchange_token, tradingsymbol, name, exchange, segment,
                instrument_type, expiry, strike, lot_size, tick_size, synced_on)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            [
                (
                    int(r["instrument_token"]),
                    str(r.get("exchange_token") or ""),
                    r["tradingsymbol"],
                    r.get("name") or None,
                    r.get("exchange") or exch,
                    r.get("segment"),
                    r.get("instrument_type"),
                    _date_str(r.get("expiry")),
                    float(r.get("strike") or 0),
                    int(r.get("lot_size") or 0),
                    float(r.get("tick_size") or 0),
                    today,
                )
                for r in rows
            ],
        )
        total += len(rows)
    conn.commit()
    return total


def _date_str(v: Any) -> str | None:
    if not v:
        return None
    if isinstance(v, (date, datetime)):
        return v.isoformat()[:10]
    return str(v)[:10]


def instruments_synced_on(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT MAX(synced_on) FROM instruments").fetchone()
    return row[0] if row else None


# ---------------------------------------------------------------- quotes


def quotes(kite: KiteLike, symbols: list[str], chunk: int = 500) -> dict[str, dict]:
    """Full quotes for 'EXCHANGE:TRADINGSYMBOL' keys, batched under Kite's 500-instrument limit."""
    out: dict[str, dict] = {}
    for i in range(0, len(symbols), chunk):
        part = symbols[i : i + chunk]
        out.update(kite.quote(part))
        if i + chunk < len(symbols):
            time.sleep(1.0)  # quote endpoint: 1 request a second
    return out


def holdings(kite: KiteLike) -> list[dict]:
    return kite.holdings()
