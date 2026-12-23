"""Daily reliability: holidays, stale-data refusal, schedule files, notifications."""

from __future__ import annotations

import plistlib
from datetime import date, datetime, timedelta

from eqdesk import schedule, sessions
from eqdesk.config import IST, load_config
from eqdesk.datalayer import prices
from eqdesk.outlook import run as orun
from eqdesk.outlook import state as ost
from eqdesk.quant import studies


def test_holidays_from_settings_and_history(conn, cfg):
    cfg2 = load_config(cfg.root)
    assert "2026-12-25" in cfg2.market_holidays and "2027-10-29" in cfg2.market_holidays
    # history: a Wednesday with no bar between two stored days is a past holiday
    prices.store_candles(conn, "NIFTY 50", [{"date": d, "close": 1.0} for d in ("2026-11-23", "2026-11-25")])
    assert sessions.inferred_holidays(conn) == {"2026-11-24"}
    hol = sessions.holidays(conn, cfg2)
    assert sessions.next_session(date(2026, 12, 24), hol) == date(2026, 12, 28)
    assert sessions.prev_session(date(2026, 12, 28), hol) == date(2026, 12, 24)
    # Christmas Eve evening: the outlook is for Monday, and Thursday is the last session before the holiday
    assert ost.target(datetime(2026, 12, 24, 18, 15, tzinfo=IST), hol) == (date(2026, 12, 28), "evening")
    assert sessions.coverage_warning(cfg2, date(2026, 12, 22)) is None
    cfg2.market_holidays = []
    assert "no NSE holidays configured for 2027" in sessions.coverage_warning(cfg2, date(2026, 12, 22))


def test_stale_run_logs_no_calls(conn, cfg, market):
    days = market
    studies.run(conn, cfg, progress=lambda m: None, setups=False)
    later = datetime(days[-1].year, days[-1].month, days[-1].day, 19, 0, tzinfo=IST) + timedelta(days=7)
    _, st, md = orun.run(conn, cfg, sync=False, now=later)
    assert st["fresh"]["sessions_missing"] >= 4 and "no calls are logged" in md
    assert conn.execute("SELECT COUNT(*) FROM outlook_calls").fetchone()[0] == 0


def test_schedule_files_and_notify(cfg):
    p = plistlib.loads(schedule.plist(cfg, "outlook-premarket", ["outlook", "--premarket", "--notify"], [1, 2, 3, 4, 5], 18, 15))
    assert p["Label"] == "com.eqdesk.outlook-premarket" and p["ProgramArguments"][1:] == ["outlook", "--premarket", "--notify"]
    ev = plistlib.loads(schedule.plist(cfg, "outlook-evening", ["daily+", "outlook", "--evening", "--notify"], [1], 18, 15))
    assert ev["ProgramArguments"][:2] == ["/bin/sh", "-c"] and " daily; " in ev["ProgramArguments"][2]
    assert ev["ProgramArguments"][2].endswith("outlook --evening --notify")
    assert p["StartCalendarInterval"][0] == {"Weekday": 1, "Hour": 18, "Minute": 15} and len(p["StartCalendarInterval"]) == 5
    assert p["EnvironmentVariables"]["EQDESK_ROOT"] == str(cfg.root)
    assert "outlook-premarket" in schedule.show(cfg)
    calls = []

    class R:
        returncode = 0

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return R()

    import sys
    real = sys.platform
    try:
        sys.platform = "darwin"
        assert schedule.notify("eqdesk", 'Gap "+0.2%"; ok', run=fake_run)
    finally:
        sys.platform = real
    assert calls[0][0] == "osascript" and calls[0][-1] == 'Gap "+0.2%"; ok'      # text passed as an argument


def test_committed_macro_calendar(cfg):
    from eqdesk.sources import macro as macro_src

    c = load_config(cfg.root)
    evs = macro_src.configured_events(c.macro_events)
    kinds = {e["kind"] for e in evs}
    assert {"rbi_policy", "fomc", "gdp_in", "budget"} <= kinds
    budget = next(e for e in evs if e["kind"] == "budget")
    assert budget["estimated"] == 1 and budget["event_time"] == "11:00"


def test_weekly_chain_and_backup(cfg, conn):
    from eqdesk import cli

    wk = plistlib.loads(schedule.plist(cfg, "weekly", *schedule.JOBS["weekly"]))
    sh = wk["ProgramArguments"][2]
    assert wk["ProgramArguments"][:2] == ["/bin/sh", "-c"]
    for part in (" research; ", " study; ", " doctor --notify; ", " backup"):
        assert part in sh
    assert "weekly" in schedule.show(cfg) and "eqdesk research; eqdesk study" in schedule.show(cfg)
    assert cli.main(["backup", "--keep", "1"]) == 0
    assert cli.main(["backup", "--keep", "1"]) == 0
    assert len(list((cfg.data_dir / "backups").glob("eqdesk-*.db"))) == 1
