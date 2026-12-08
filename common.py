"""Gemensamt: config, .env, tid, loggning."""
from __future__ import annotations

import os
import sys
import tomllib
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
TZ = ZoneInfo("Europe/Stockholm")      # ATG:s tider är svensk lokaltid


def load_env(path: Path = ROOT / ".env") -> None:
    """Läser KEY=värde-rader från .env (så att cron får ANTHROPIC_API_KEY)."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


def load_config(path: Path | None = None) -> dict:
    path = path or ROOT / "config.toml"
    with open(path, "rb") as f:
        cfg = tomllib.load(f)
    for key in ("db", "utdata"):
        p = Path(cfg["data"][key])
        cfg["data"][key] = str(p if p.is_absolute() else ROOT / p)
    return cfg


def now() -> datetime:
    """Nuvarande svensk tid utan tidszon (samma format som ATG:s startTime)."""
    return datetime.now(TZ).replace(tzinfo=None)


def parse_atg_time(s: str) -> datetime:
    return datetime.fromisoformat(s[:19])


def log(msg: str) -> None:
    print(f"[{now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def die(msg: str) -> None:
    print(f"FEL: {msg}", file=sys.stderr)
    raise SystemExit(1)
