"""One outlook run: sync the fast sources, score past calls, build the state, write the report, log the calls."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime

from ..config import Config, now_ist
from . import calls, report
from . import state as state_mod


def run(conn: sqlite3.Connection, cfg: Config, kind: str | None = None, gift: float | None = None, sync: bool = True,
        kite=None, now: datetime | None = None, symbols_for_news: list[str] | None = None, narrative: bool = False,
        gaps: dict | None = None):
    gaps = dict(gaps or {})
    if sync:
        from ..datalayer import macro
        from ..desk import news

        gaps.update(macro.sync_all(conn, cfg))
        gaps.update({f"news:{k}": v for k, v in news.sync_news(conn, cfg, symbols_for_news or []).items()})
    calls.score(conn)
    st = state_mod.build(conn, cfg, now=now, kind=kind, gift=gift, kite=kite)
    if st.get("holiday_warning"):
        gaps["holidays"] = st["holiday_warning"]
    st["gaps"] = gaps
    text_call = None
    if narrative:
        from . import narrative as narr

        try:
            text_call = narr.write(conn, cfg, st)
        except Exception as exc:  # noqa: BLE001  (the rule-based call stands in)
            gaps["ai_write_up"] = f"failed: {exc}"
    md = report.render(st, calls.scorecard(conn), text_call)
    out_dir = cfg.reports_dir / "outlook"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{st['session']}-{st['kind']}.md"
    path.write_text(md, encoding="utf-8")
    (out_dir / "latest.md").write_text(md, encoding="utf-8")
    cur = conn.execute("INSERT INTO outlook_runs (run_at, session, kind, state, report_path) VALUES (?,?,?,?,?)",
                       ((now or now_ist()).isoformat(), st["session"], st["kind"], json.dumps(st, default=str), str(path)))
    # calls on stale data would score yesterday's state against today's market: log none
    if not st.get("fresh", {}).get("sessions_missing"):
        calls.record(conn, cur.lastrowid, st)
    return path, st, md
