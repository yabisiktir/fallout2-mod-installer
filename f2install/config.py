"""User settings (~/.config/f2install/config.toml) and per-profile install state."""

from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path

CONFIG_PATH = Path(os.environ.get("F2INSTALL_CONFIG", "~/.config/f2install/config.toml")).expanduser()

DEFAULTS: dict[str, str | int] = {
    "root": "~/Games/Fallout2",   # where profiles and the downloads cache live
    "resolution": "auto",         # "auto" = main display's logical size, or e.g. "1710x1107"
    "scale": 2,                   # integer pixel scaling
    "windowed": 2,                # 0 fullscreen, 1 windowed, 2 borderless fullscreen
    "wine": "auto",               # wine-rp runtime: auto | crossover | wine | /path/to/wine
}
INT_KEYS = {"scale", "windowed"}


def load() -> dict:
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, "rb") as f:
            cfg.update({k: v for k, v in tomllib.load(f).items() if k in DEFAULTS})
    return cfg


def save_value(key: str, value: str) -> None:
    if key not in DEFAULTS:
        raise KeyError(key)
    current = {}
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, "rb") as f:
            current = tomllib.load(f)
    current[key] = int(value) if key in INT_KEYS else value
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"{k} = {v}" if isinstance(v, int) else f"{k} = {json.dumps(v)}" for k, v in current.items()]
    CONFIG_PATH.write_text("\n".join(lines) + "\n")


def root_dir(cfg: dict, override: str | None = None) -> Path:
    return Path(override or cfg["root"]).expanduser().resolve()


STATE_FILE = ".f2install.json"


def read_state(profile_dir: Path) -> dict | None:
    p = profile_dir / STATE_FILE
    return json.loads(p.read_text()) if p.exists() else None


def write_state(profile_dir: Path, state: dict) -> None:
    (profile_dir / STATE_FILE).write_text(json.dumps(state, indent=2) + "\n")
