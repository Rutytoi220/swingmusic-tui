"""Persistent configuration for swingmusic-tui."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any

CONFIG_DIR = Path.home() / ".config" / "swingmusic-tui"
CONFIG_FILE = CONFIG_DIR / "config.json"
SESSION_FILE = CONFIG_DIR / "session.json"


@dataclass
class SubsonicConfig:
    """Subsonic-compatible server (e.g. Navidrome) used for the play queue bridge."""

    url: str = ""
    username: str = ""
    password: str = ""
    token: str = ""
    salt: str = ""
    auto_sync_on_pause: bool = False
    auto_pull_on_start: bool = False


@dataclass
class NavidromeConfig:
    """Navidrome-specific settings (alias of the Subsonic section for clarity)."""

    url: str = ""
    username: str = ""
    password: str = ""
    token: str = ""
    salt: str = ""
    auto_sync_on_pause: bool = False
    auto_pull_on_start: bool = False


def _coerce_section(name: str, value: Any) -> Any:
    """Turn a raw dict from the JSON config into the matching dataclass."""
    if value is None:
        return None
    if isinstance(value, dict):
        if name == "subsonic":
            return SubsonicConfig(**{k: v for k, v in value.items() if k in SubsonicConfig.__dataclass_fields__})
        if name == "navidrome":
            return NavidromeConfig(**{k: v for k, v in value.items() if k in NavidromeConfig.__dataclass_fields__})
    return value


@dataclass
class AppConfig:
    server_url: str = ""
    username: str = ""
    access_token: str = ""
    refresh_token: str = ""
    sort_mode: str = "newest"  # newest, oldest, title_asc, title_desc, artist_asc, album_asc, duration_asc, duration_desc, default
    volume: int = 85
    shuffle: bool = False
    repeat: str = "off"  # off, all, one
    quality: str = "original"
    theme: str = "midnight"  # midnight, nord, gruvbox, catppuccin
    # When to play the clip's intro (the video lead-in before the song starts):
    # "off", "clip" (only while the clip overlay is on) or "on" (always).
    clip_intro: str = "off"
    # How many seconds of the clip to play (with its own audio) before handing
    # over to the downloaded song. Longer videos' own lead-in wins if bigger.
    clip_intro_seconds: int = 10
    subsonic: SubsonicConfig | None = None
    navidrome: NavidromeConfig | None = None

    @classmethod
    def load(cls) -> "AppConfig":
        try:
            if CONFIG_FILE.exists():
                raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                valid = {k: v for k, v in raw.items() if k in cls.__dataclass_fields__}
                for key in ("subsonic", "navidrome"):
                    if key in valid:
                        valid[key] = _coerce_section(key, valid[key])
                return cls(**valid)
        except Exception:
            pass
        return cls()

    def save(self) -> None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {}
        for f in fields(self):
            v = getattr(self, f.name)
            if f.name in ("subsonic", "navidrome"):
                if v is not None:
                    payload[f.name] = asdict(v)
            else:
                payload[f.name] = v
        CONFIG_FILE.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        try:
            CONFIG_FILE.chmod(0o600)
        except OSError:
            pass


def save_session(queue_dicts: list[dict[str, Any]], index: int, position: float) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "queue": queue_dicts,
        "index": index,
        "position": max(0.0, float(position)),
    }
    tmp = SESSION_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload) + "\n", encoding="utf-8")
    os.replace(tmp, SESSION_FILE)


def load_session() -> dict[str, Any] | None:
    try:
        if SESSION_FILE.exists():
            data = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("queue"), list):
                return data
    except Exception:
        pass
    return None
