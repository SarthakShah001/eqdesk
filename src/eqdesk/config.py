"""Settings and secrets.

Non-secret settings live in config/settings.yaml (committed) with optional
config/local.yaml overrides (git-ignored). Secrets come only from the
environment or a git-ignored .env file; nothing in this module writes them
anywhere.
"""

from __future__ import annotations

import copy
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml
from dotenv import load_dotenv

IST = ZoneInfo("Asia/Kolkata")


def now_ist() -> datetime:
    return datetime.now(IST)


def find_root(start: Path | None = None) -> Path:
    """The project root: the nearest folder holding config/settings.yaml."""
    env = os.environ.get("EQDESK_ROOT")
    if env:
        return Path(env).resolve()
    here = (start or Path.cwd()).resolve()
    for p in [here, *here.parents]:
        if (p / "config" / "settings.yaml").is_file():
            return p
    raise FileNotFoundError(
        "Could not find config/settings.yaml. Run eqdesk from the project folder or set EQDESK_ROOT."
    )


def _deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _load_yaml(path: Path) -> dict:
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


@dataclass
class Secrets:
    kite_api_key: str | None = None
    kite_api_secret: str | None = None
    kite_redirect_url: str | None = None
    anthropic_api_key: str | None = None
    fred_api_key: str | None = None

    @classmethod
    def from_env(cls) -> "Secrets":
        def get(name: str) -> str | None:
            v = os.environ.get(name, "").strip()
            return v or None

        return cls(
            kite_api_key=get("KITE_API_KEY"),
            kite_api_secret=get("KITE_API_SECRET"),
            kite_redirect_url=get("KITE_REDIRECT_URL"),
            anthropic_api_key=get("ANTHROPIC_API_KEY"),
            fred_api_key=get("FRED_API_KEY"),
        )

    def __repr__(self) -> str:  # never print secret values
        flags = {k: bool(v) for k, v in self.__dict__.items()}
        return f"Secrets({flags})"


@dataclass
class Config:
    root: Path
    settings: dict[str, Any]
    secrets: Secrets
    watchlist: list[dict[str, Any]] = field(default_factory=list)
    macro_events: list[dict[str, Any]] = field(default_factory=list)
    market_holidays: list[str] = field(default_factory=list)

    # convenience accessors
    def get(self, dotted: str, default: Any = None) -> Any:
        cur: Any = self.settings
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    @property
    def data_dir(self) -> Path:
        return self.root / self.get("paths.data_dir", "data")

    @property
    def reports_dir(self) -> Path:
        return self.root / self.get("paths.reports_dir", "reports")

    @property
    def db_path(self) -> Path:
        return self.data_dir / "eqdesk.db"

    @property
    def secrets_dir(self) -> Path:
        return self.data_dir / "secrets"


def load_config(root: Path | None = None) -> Config:
    root = root or find_root()
    load_dotenv(root / ".env", override=False)
    settings = _deep_merge(
        _load_yaml(root / "config" / "settings.yaml"),
        _load_yaml(root / "config" / "local.yaml"),
    )
    wl = _load_yaml(root / "config" / "watchlist.yaml").get("watchlist") or []
    macro = _load_yaml(root / "config" / "macro_events.yaml")
    watchlist = []
    for item in wl:
        if isinstance(item, str):
            item = {"symbol": item}
        sym = str(item.get("symbol", "")).strip().upper()
        if sym:
            entry = {"symbol": sym}
            if item.get("bse_code"):
                entry["bse_code"] = str(item["bse_code"]).strip()
            watchlist.append(entry)
    return Config(
        root=root,
        settings=settings,
        secrets=Secrets.from_env(),
        watchlist=watchlist,
        # committed official calendar (settings calendar.events) plus your own macro_events.yaml
        macro_events=list((settings.get("calendar") or {}).get("events") or []) + list(macro.get("events") or []),
        # committed exchange calendar (settings market.holidays) plus any you add in macro_events.yaml
        market_holidays=sorted({str(d) for d in ((settings.get("market") or {}).get("holidays") or [])}
                               | {str(d) for d in (macro.get("market_holidays") or [])}),
    )
