"""Scheduled runs on macOS (launchd): the evening and pre-market outlook on weekdays, the research weekly.

`eqdesk schedule install` writes one LaunchAgent per job to ~/Library/LaunchAgents and loads it;
`eqdesk schedule remove` unloads and deletes them; `eqdesk schedule show` prints what would run.
A Mac asleep at the scheduled time runs the job when it wakes. On other systems it prints crontab lines.

The jobs can't log in to Kite (that needs you, with your TOTP), so the evening run uses the day's
session if you logged in that day; otherwise it notifies you and logs no calls.
"""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path

from .config import Config

LABEL = "com.eqdesk.{}"
JOBS = {
    # name: (arguments after `eqdesk`, weekdays (1=Mon), hour, minute). "daily+" runs `eqdesk daily` first
    # (prices, results, filings, grades, the brief), then the rest.
    "outlook-evening": (["daily+", "outlook", "--evening", "--notify"], [1, 2, 3, 4, 5], 18, 15),
    "outlook-premarket": (["outlook", "--premarket", "--notify"], [1, 2, 3, 4, 5], 8, 40),
    "kite-reminder": (["remind"], [1, 2, 3, 4, 5], 15, 0),
    # Saturday: the week's research, event study and source health check, then a database backup
    "weekly": (["chain", "research", "|", "study", "|", "doctor --notify", "|", "backup"], [6], 10, 0),
}


def _eqdesk_bin() -> str:
    return str(Path(sys.executable).with_name("eqdesk"))


def _program(args: list[str]) -> list[str]:
    """`daily+` chains `eqdesk daily` before the job (it runs even if daily reports gaps); `chain` runs
    several eqdesk commands separated by "|", each even if the one before failed."""
    if args and args[0] == "chain":
        import shlex

        b = shlex.quote(_eqdesk_bin())
        cmds, cur = [], []
        for a in args[1:] + ["|"]:
            if a == "|":
                if cur:
                    cmds.append(f"{b} " + " ".join(cur))
                cur = []
            else:
                cur.extend(a.split())
        return ["/bin/sh", "-c", "; ".join(cmds)]
    if args and args[0] == "daily+":
        import shlex

        b = shlex.quote(_eqdesk_bin())
        return ["/bin/sh", "-c", f"{b} daily; {b} " + " ".join(shlex.quote(a) for a in args[1:])]
    return [_eqdesk_bin(), *args]


def plist(cfg: Config, name: str, args: list[str], weekdays: list[int], hour: int, minute: int) -> bytes:
    logs = cfg.data_dir / "logs"
    return plistlib.dumps({
        "Label": LABEL.format(name),
        "ProgramArguments": _program(args),
        "WorkingDirectory": str(cfg.root),
        "EnvironmentVariables": {"EQDESK_ROOT": str(cfg.root), "PYTHONUNBUFFERED": "1"},
        "StartCalendarInterval": [{"Weekday": d, "Hour": hour, "Minute": minute} for d in weekdays],
        "StandardOutPath": str(logs / f"{name}.log"),
        "StandardErrorPath": str(logs / f"{name}.log"),
        "RunAtLoad": False,
    })


def _agent_path(name: str) -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL.format(name)}.plist"


def show(cfg: Config) -> str:
    lines = []
    days = {1: "Mon", 2: "Tue", 3: "Wed", 4: "Thu", 5: "Fri", 6: "Sat", 7: "Sun"}
    for name, (args, wd, h, m) in JOBS.items():
        when = ",".join(days[d] for d in wd)
        state = "installed" if _agent_path(name).exists() else "not installed"
        if args[0] == "daily+":
            cmd = "eqdesk daily; eqdesk " + " ".join(args[1:])
        elif args[0] == "chain":
            cmd = "; ".join("eqdesk " + c.strip() for c in " ".join(args[1:]).split("|"))
        else:
            cmd = "eqdesk " + " ".join(args)
        lines.append(f"{name:<18} {when:<20} {h:02d}:{m:02d}  {cmd}  ({state})")
    if sys.platform != "darwin":
        lines.append("\nNot macOS: add these to your crontab instead (crontab -e):")
        for name, (args, wd, h, m) in JOBS.items():
            cron_days = ",".join(str(d % 7) for d in wd)
            prog = _program(args)[-1] if args[0] in ("daily+", "chain") else " ".join(_program(args))
            lines.append(f"{m} {h} * * {cron_days} cd {cfg.root} && {prog} >> {cfg.data_dir}/logs/{name}.log 2>&1")
    return "\n".join(lines)


def install(cfg: Config, run=subprocess.run) -> list[str]:
    if sys.platform != "darwin":
        raise RuntimeError("launchd is macOS only; use the crontab lines from `eqdesk schedule show`")
    (cfg.data_dir / "logs").mkdir(parents=True, exist_ok=True)
    done = []
    uid = os.getuid()
    for name, (args, wd, h, m) in JOBS.items():
        p = _agent_path(name)
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists():
            run(["launchctl", "bootout", f"gui/{uid}", str(p)], check=False, capture_output=True)
        p.write_bytes(plist(cfg, name, args, wd, h, m))
        run(["launchctl", "bootstrap", f"gui/{uid}", str(p)], check=True, capture_output=True)
        done.append(str(p))
    return done


def remove(cfg: Config, run=subprocess.run) -> list[str]:
    done = []
    for name in JOBS:
        p = _agent_path(name)
        if p.exists():
            run(["launchctl", "bootout", f"gui/{os.getuid()}", str(p)], check=False, capture_output=True)
            p.unlink()
            done.append(str(p))
    return done


def notify(title: str, text: str, run=subprocess.run) -> bool:
    """A macOS notification. Text is passed as an argument, never spliced into the script."""
    if sys.platform != "darwin":
        return False
    script = ["on run argv", "display notification (item 2 of argv) with title (item 1 of argv)", "end run"]
    cmd = ["osascript"] + [x for line in script for x in ("-e", line)] + [title, text[:240]]
    return run(cmd, check=False, capture_output=True).returncode == 0
