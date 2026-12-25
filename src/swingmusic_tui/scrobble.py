"""Generic offline-capable scrobbling (Maloja, ListenBrainz, and compatible APIs)."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

CONFIG_DIR = Path.home() / ".config" / "swingmusic-tui"
PENDING_SCROBBLES_FILE = CONFIG_DIR / "pending_scrobbles.json"

_LOCK = threading.Lock()


@dataclass
class ScrobblerConfig:
    """One scrobble target (e.g. Maloja or ListenBrainz-compatible server)."""

    type: str = "maloja"  # "maloja" or "listenbrainz"
    url: str = ""
    api_key: str = ""
    enabled: bool = True


def _load_pending() -> list[dict[str, Any]]:
    try:
        if PENDING_SCROBBLES_FILE.exists():
            data = json.loads(PENDING_SCROBBLES_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return [x for x in data if isinstance(x, dict)]
    except Exception:
        pass
    return []


def _save_pending(items: list[dict[str, Any]]) -> None:
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = PENDING_SCROBBLES_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(items, indent=2) + "\n", encoding="utf-8")
        tmp.replace(PENDING_SCROBBLES_FILE)
    except Exception:
        pass


def pending_count() -> int:
    with _LOCK:
        return len(_load_pending())


def queue_scrobble(
    *,
    title: str,
    artists: list[str],
    album: str = "",
    duration: float = 0.0,
    timestamp: int | None = None,
) -> dict[str, Any]:
    """Persist a scrobble to disk so it survives offline periods and restarts."""
    clean_artists = [a.strip() for a in artists if a and a.strip()] or ["Unknown Artist"]
    entry: dict[str, Any] = {
        "title": title.strip(),
        "artists": clean_artists,
        "album": (album or "").strip(),
        "duration": int(max(0.0, duration)),
        "timestamp": int(timestamp if timestamp is not None else time.time()),
        "sent_to": [],
    }
    with _LOCK:
        items = _load_pending()
        items.append(entry)
        _save_pending(items)
    return entry


def _send_maloja(cfg: ScrobblerConfig, entry: dict[str, Any], timeout: float = 5.0) -> bool:
    base = cfg.url.strip().rstrip("/")
    if not base or not cfg.api_key:
        return False
    payload: dict[str, Any] = {
        "key": cfg.api_key,
        "artists": entry.get("artists") or ["Unknown Artist"],
        "title": entry.get("title") or "",
        "time": int(entry.get("timestamp") or time.time()),
    }
    album = entry.get("album") or ""
    if album:
        payload["album"] = album
    duration = int(entry.get("duration") or 0)
    if duration > 0:
        payload["duration"] = duration
    try:
        r = httpx.post(f"{base}/apis/mlj_1/newscrobble", json=payload, timeout=timeout)
        return 200 <= r.status_code < 300
    except Exception:
        return False


def _send_listenbrainz(cfg: ScrobblerConfig, entry: dict[str, Any], timeout: float = 5.0) -> bool:
    base = cfg.url.strip().rstrip("/")
    if not base or not cfg.api_key:
        return False
    artists = entry.get("artists") or ["Unknown Artist"]
    meta: dict[str, Any] = {
        "artist_name": ", ".join(artists),
        "track_name": entry.get("title") or "",
    }
    if entry.get("album"):
        meta["release_name"] = entry["album"]
    duration = int(entry.get("duration") or 0)
    if duration > 0:
        meta["additional_info"] = {"duration": duration}
    body = {
        "listen_type": "single",
        "payload": [
            {
                "listened_at": int(entry.get("timestamp") or time.time()),
                "track_metadata": meta,
            }
        ],
    }
    try:
        r = httpx.post(
            f"{base}/1/submit-listens",
            json=body,
            headers={"Authorization": f"Token {cfg.api_key}"},
            timeout=timeout,
        )
        return 200 <= r.status_code < 300
    except Exception:
        return False


def _target_id(cfg: ScrobblerConfig) -> str:
    return f"{cfg.type.lower()}:{cfg.url.strip().rstrip('/')}"


def send_scrobble(cfg: ScrobblerConfig, entry: dict[str, Any], timeout: float = 5.0) -> bool:
    kind = (cfg.type or "maloja").strip().lower()
    if kind == "maloja":
        return _send_maloja(cfg, entry, timeout=timeout)
    if kind in ("listenbrainz", "lb"):
        return _send_listenbrainz(cfg, entry, timeout=timeout)
    return False


def flush_pending(scrobblers: list[ScrobblerConfig], timeout: float = 5.0) -> int:
    """Try sending queued scrobbles to every enabled target.

    Returns the number of scrobble entries fully delivered and removed.
    """
    active = [s for s in scrobblers if s.enabled and s.url.strip() and s.api_key.strip()]
    if not active:
        return 0
    with _LOCK:
        items = _load_pending()
    if not items:
        return 0

    target_ids = [_target_id(s) for s in active]
    remaining: list[dict[str, Any]] = []
    flushed = 0
    for entry in items:
        sent_to = set(str(x) for x in (entry.get("sent_to") or []))
        for cfg, tid in zip(active, target_ids):
            if tid in sent_to:
                continue
            if send_scrobble(cfg, entry, timeout=timeout):
                sent_to.add(tid)
        if all(tid in sent_to for tid in target_ids):
            flushed += 1
        else:
            entry["sent_to"] = sorted(sent_to)
            remaining.append(entry)

    with _LOCK:
        _save_pending(remaining)
    return flushed
