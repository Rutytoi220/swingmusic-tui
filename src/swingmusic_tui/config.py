"""Persistent configuration for swingmusic-tui."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

from swingmusic_tui.scrobble import ScrobblerConfig

CONFIG_DIR = Path.home() / ".config" / "swingmusic-tui"
CONFIG_FILE = CONFIG_DIR / "config.json"
SESSION_FILE = CONFIG_DIR / "session.json"
CACHE_FILE = CONFIG_DIR / "library_cache.json"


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
    if isinstance(value, list) and name == "scrobblers":
        out: list[ScrobblerConfig] = []
        for item in value:
            if isinstance(item, dict):
                out.append(ScrobblerConfig(**{k: v for k, v in item.items() if k in ScrobblerConfig.__dataclass_fields__}))
        return out
    return value


def parse_server_urls(raw: str) -> list[str]:
    """Parse one or more comma/whitespace-separated server URLs."""
    urls: list[str] = []
    for part in raw.replace(",", " ").split():
        u = part.strip().rstrip("/")
        if not u:
            continue
        if not u.startswith(("http://", "https://")):
            u = "http://" + u
        if u not in urls:
            urls.append(u)
    return urls


@dataclass
class AppConfig:
    server_url: str = ""
    server_urls: list[str] = field(default_factory=list)
    local_music_dir: str = "~/Music"
    username: str = ""
    access_token: str = ""
    refresh_token: str = ""
    sort_mode: str = "newest"  # newest, oldest, title_asc, title_desc, artist_asc, album_asc, duration_asc, duration_desc, default
    volume: int = 85
    shuffle: bool = False
    repeat: str = "off"  # off, all, one
    quality: str = "original"
    theme: str = "midnight"  # midnight, nord, gruvbox, catppuccin
    subsonic: SubsonicConfig | None = None
    navidrome: NavidromeConfig | None = None
    scrobblers: list[ScrobblerConfig] = field(default_factory=list)

    def effective_server_urls(self) -> list[str]:
        urls: list[str] = []
        for u in list(self.server_urls) + ([self.server_url] if self.server_url else []):
            norm = str(u).strip().rstrip("/")
            if not norm:
                continue
            if not norm.startswith(("http://", "https://")):
                norm = "http://" + norm
            if norm not in urls:
                urls.append(norm)
        return urls

    @classmethod
    def load(cls) -> "AppConfig":
        try:
            if CONFIG_FILE.exists():
                raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                valid = {k: v for k, v in raw.items() if k in cls.__dataclass_fields__}
                for key in ("subsonic", "navidrome", "scrobblers"):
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
            elif f.name == "scrobblers":
                if v:
                    payload[f.name] = [asdict(s) for s in v]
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


def load_library_cache() -> dict[str, Any]:
    try:
        if CACHE_FILE.exists():
            data = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def save_library_cache(section: str, value: Any, key: str | None = None) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    data = load_library_cache()
    if key is not None:
        bucket = data.get(section)
        if not isinstance(bucket, dict):
            bucket = {}
        bucket[key] = value
        data[section] = bucket
    else:
        data[section] = value
    tmp = CACHE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data) + "\n", encoding="utf-8")
    os.replace(tmp, CACHE_FILE)
