"""SQLite store and schema migrations.

Migrations are the numbered .sql files in eqdesk/migrations, applied in order
and tracked with PRAGMA user_version. Each stage adds its own file.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from importlib import resources
from pathlib import Path
from typing import Iterator

from .config import now_ist

_MIGRATION_RE = re.compile(r"^(\d{4})_.+\.sql$")


def _migrations() -> list[tuple[int, str, str]]:
    out = []
    for entry in resources.files("eqdesk.migrations").iterdir():
        m = _MIGRATION_RE.match(entry.name)
        if m:
            out.append((int(m.group(1)), entry.name, entry.read_text(encoding="utf-8")))
    return sorted(out)


def connect(path: Path | str) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=60)   # long syncs can run side by side
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> int:
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    for number, _name, sql in _migrations():
        if number <= current:
            continue
        with conn:
            conn.executescript(sql)
            conn.execute(f"PRAGMA user_version = {number}")
        current = number
    return current


@contextmanager
def sync_run(conn: sqlite3.Connection, source: str) -> Iterator[dict]:
    """Log a sync attempt. The body may set info['message']; exceptions are logged and re-raised."""
    cur = conn.execute(
        "INSERT INTO sync_log (source, started_at) VALUES (?, ?)", (source, now_ist().isoformat())
    )
    row_id = cur.lastrowid
    conn.commit()
    info: dict = {"message": None}
    try:
        yield info
    except Exception as exc:
        conn.rollback()
        conn.execute(
            "UPDATE sync_log SET finished_at=?, ok=0, message=? WHERE id=?",
            (now_ist().isoformat(), f"{type(exc).__name__}: {exc}"[:500], row_id),
        )
        conn.commit()
        raise
    else:
        conn.execute(
            "UPDATE sync_log SET finished_at=?, ok=1, message=? WHERE id=?",
            (now_ist().isoformat(), info.get("message"), row_id),
        )
        conn.commit()


def last_success(conn: sqlite3.Connection, source: str) -> str | None:
    row = conn.execute(
        "SELECT started_at FROM sync_log WHERE source=? AND ok=1 ORDER BY id DESC LIMIT 1", (source,)
    ).fetchone()
    return row[0] if row else None


def mark_fetched(conn: sqlite3.Connection, source: str, key: str, ok: bool = True, note: str | None = None) -> None:
    conn.execute(
        """INSERT INTO fetch_state (source, key, fetched_at, ok, note) VALUES (?,?,?,?,?)
           ON CONFLICT(source, key) DO UPDATE SET fetched_at=excluded.fetched_at, ok=excluded.ok, note=excluded.note""",
        (source, key, now_ist().isoformat(), int(ok), note),
    )


def fetched_since(conn: sqlite3.Connection, source: str, key: str, cutoff_iso: str) -> bool:
    """True if (source, key) was fetched successfully after cutoff."""
    row = conn.execute("SELECT fetched_at FROM fetch_state WHERE source=? AND key=? AND ok=1",
                       (source, key)).fetchone()
    return bool(row and row[0] > cutoff_iso)
