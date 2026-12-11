"""Subsonic (OpenSubsonic) client used to bridge the Swing Music queue
with a Navidrome instance (Navidrome exposes a Subsonic API on ``/rest``).

Supported auth:
  * ``username`` + ``password`` — a ``login.view`` call exchanges the
    credentials for an access token.
  * ``token`` (+ optional ``salt``/``username``) — token auth.

Supported endpoints (OpenSubsonic 1.16.1 protocol):
  * ``getPlayQueue.view`` / ``savePlayQueue.view``
  * ``search.view``, ``getSongInfo``
"""

from __future__ import annotations

import base64
import hashlib
import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)

VERSION = "1.16.1"
CLIENT_NAME = "swingmusic-tui"
DURATION_TOLERANCE = 2.0  # seconds, used for metadata-based track matching


class SubsonicError(Exception):
    """Raised when the server answers with an error payload."""


def normalize_rel_path(path: str) -> str:
    """Normalize a filesystem/API path to a comparable relative form.

    Handles absolute paths (``/music/foo/bar.mp3``), leading slashes and
    backslashes, so that the same file yields the same string on both
    servers (Swing Music stores ``/music/...``, Navidrome stores the path
    relative to the music folder).
    """
    if not path:
        return ""
    p = str(path).split("?", 1)[0].split("#", 1)[0]
    p = p.replace("\\", "/")
    while p.startswith("/"):
        p = p[1:]
    segments = [seg for seg in p.split("/") if seg not in ("", ".")]
    if segments and segments[0] in ("media", "music"):
        # Strip a leading media root (e.g. "/music/..." -> "...")
        segments = segments[1:]
    return "/".join(segments)


def strip_media_root(path: str) -> str:
    """Return the path relative to a ``/music`` (or ``media``) root."""
    p = normalize_rel_path(path)
    if p.startswith("music/"):
        return p[len("music/"):]
    if p.startswith("media/"):
        return p[len("media/"):]
    return p


def duration_matches(a: Any, b: Any, tolerance: float = DURATION_TOLERANCE) -> bool:
    """Compare two durations (seconds) within ``tolerance``."""
    try:
        da = float(a)
    except (TypeError, ValueError):
        return False
    try:
        db = float(b)
    except (TypeError, ValueError):
        return False
    return abs(da - db) <= tolerance


class SubsonicClient:
    """Minimal OpenSubsonic 1.16.1 client (JSON, GET query params)."""

    def __init__(
        self,
        url: str,
        username: str = "",
        password: str = "",
        token: str = "",
        salt: str = "",
        client: httpx.Client | None = None,
    ) -> None:
        self.url = url.rstrip("/")
        self.username = username
        self.password = password
        self.token = token
        self.salt = salt
        self._token: str = token
        self._client = client

    # -- plumbing ---------------------------------------------------------

    def _endpoint_url(self, endpoint: str) -> str:
        base = self.url
        if not base.endswith("/rest"):
            base = base + "/rest"
        return f"{base}/{endpoint}"

    def _auth_params(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        params: dict[str, Any] = {"v": VERSION, "c": CLIENT_NAME, "f": "json"}
        if self.username and self.salt and self.token:
            # username + salt + token flow (Navidrome / Subsonic 1.16.1)
            params.update({"u": self.username, "s": self.salt, "t": self.token})
        elif self.token:
            params["t"] = self.token
        elif self.username and self.password:
            params.update({"u": self.username, "p": self.password})
        else:
            raise SubsonicError("No Subsonic credentials configured (need token or username/password)")
        if extra:
            params.update(extra)
        return params

    def request(self, endpoint: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        """Perform a GET request and return the ``subsonic-response`` payload."""
        params = self._auth_params(extra)
        try:
            if self._client is not None:
                resp = self._client.get(self._endpoint_url(endpoint), params=params, timeout=10.0)
            else:
                resp = httpx.get(self._endpoint_url(endpoint), params=params, timeout=10.0)
        except httpx.HTTPError as exc:
            raise SubsonicError(f"Subsonic request failed: {exc}") from exc
        try:
            data = resp.json()
        except ValueError as exc:
            raise SubsonicError(f"Subsonic returned non-JSON: {resp.status_code}") from exc
        payload = data.get("subsonic-response")
        if payload is None:
            raise SubsonicError(f"Unexpected Subsonic response: {data}")
        if payload.get("status") == "failed":
            err = payload.get("error") or {}
            raise SubsonicError(f"Subsonic error {err.get('code', '?')}: {err.get('message', 'unknown')}")
        return payload

    # -- endpoints --------------------------------------------------------

    def fetch_salt(self) -> bool:
        """Perform the Subsonic username/password flow (used by Navidrome).

        Fetches the salt via ``salt.view``, derives the access token
        (base64 of the SHA-1 of ``password + salt``) and stores it.
        """
        if not (self.username and not self.token):
            return True
        if not self.password:
            raise SubsonicError("fetch_salt needs a password")
        payload = self.request("salt.view", {"u": self.username})
        salt = str(payload.get("salt") or "")
        if not salt:
            raise SubsonicError("salt.view did not return a salt")
        self.salt = salt
        digest = hashlib.sha1((self.password + salt).encode("utf-8")).digest()
        token = base64.b64encode(digest).decode("ascii")
        self.token = token
        self._token = token
        return True

    def login(self) -> bool:
        """Exchange username/password for an access token (login.view)."""
        if self.token or (self.username and self.salt and self.password):
            return True
        if not (self.username and self.password):
            raise SubsonicError("login() needs username and password")
        payload = self.request("login.view", {"u": self.username, "p": self.password})
        token = payload.get("accessToken")
        if token:
            self._token = token
            self.token = token
            return True
        raise SubsonicError("login.view did not return an access token")

    def get_play_queue(self) -> dict[str, Any]:
        """Return the current play queue (``playlist`` + ``current``)."""
        payload = self.request("getPlayQueue.view")
        return payload

    def save_play_queue(self, playlist: list[str], current: int) -> dict[str, Any]:
        """Push a play queue (list of track ids + current index)."""
        payload = self.request(
            "savePlayQueue.view",
            {"playlist": playlist, "current": int(current)},
        )
        return payload

    def search(self, query: str, **params: Any) -> list[dict[str, Any]]:
        """Search tracks; returns the raw result list."""
        extra = {"query": query}
        extra.update(params)
        payload = self.request("search.view", extra)
        return list(payload.get("results") or [])

    def get_song_info(self, song_id: str) -> dict[str, Any]:
        """Fetch a single track by id (``getSongInfo``)."""
        payload = self.request("getSongInfo", {"songId": song_id})
        return payload


# ---------------------------------------------------------------------------
# Track <-> Subsonic id translation
# ---------------------------------------------------------------------------


def _song_id(item: Any) -> str | None:
    if isinstance(item, str):
        return item or None
    if isinstance(item, dict):
        return str(item.get("id") or "") or None
    return None


class TrackIdResolver:
    """Translates Swing Music tracks to Navidrome track ids.

    Resolution order (per track):
      1. normalized relative file path (``/music/...`` vs relative),
      2. (artist, title, duration within ±2s) via ``search.view``.
    """

    def __init__(self, client: SubsonicClient) -> None:
        self.client = client
        self._path_map: dict[str, str] = {}

    # -- path based -------------------------------------------------------

    def id_by_path(self, path: str) -> str | None:
        rel = strip_media_root(path)
        if not rel:
            return None
        if rel in self._path_map:
            return self._path_map[rel]
        # Search the server with the relative path as query and match paths.
        for song in self.client.search(rel):
            song_path = song.get("path") or song.get("filepath") or ""
            if strip_media_root(song_path) == rel:
                self._path_map[rel] = str(song.get("id") or "")
                return self._path_map[rel]
        return None

    def id_for_track(self, track: Any) -> str | None:
        path = getattr(track, "filepath", "") or ""
        if path:
            pid = self.id_by_path(path)
            if pid:
                return pid
        # Fallback: match on the fields the track actually provides
        # (artist, title, duration within ±2s).
        query = track.title or track.artists
        if not query:
            return None
        for song in self.client.search(query):
            song_title = str(song.get("title") or "")
            if track.title and song_title != str(track.title):
                continue
            artist = song.get("artist") or ""
            if track.artists and artist and artist not in track.artists:
                continue
            if track.duration is not None and track.duration > 0:
                if not duration_matches(song.get("length") or 0, track.duration):
                    continue
            return str(song.get("id") or "") or None
        return None

    # -- reverse (Navidrome id -> Swing Music track) -----------------------

    def tracks_for_ids(
        self,
        ids: list[str],
        known_tracks: list[Any] | None = None,
    ) -> list[Any]:
        """Resolve Navidrome ids to Swing Music track objects.

        Matches are done by path first, then by (artist, title, duration).
        """
        tracks: list[Any] = []
        for sid in ids:
            info = self.client.get_song_info(sid)
            track = self._match_song_info(info, known_tracks or [])
            if track is not None:
                tracks.append(track)
            else:
                # Build a minimal Track from the Subsonic song info.
                from .api import Track

                tracks.append(
                    Track(
                        trackhash=str(sid),
                        title=str(info.get("title") or "Unknown Title"),
                        filepath=str(info.get("path") or ""),
                        artists=str(info.get("artist") or "Unknown Artist"),
                        album=str(info.get("album") or ""),
                        duration=int(float(info.get("length") or 0)),
                    )
                )
        return tracks

    def _match_song_info(self, info: dict[str, Any], known_tracks: list[Any]) -> Any | None:
        song_path = info.get("path") or info.get("filepath") or ""
        rel = strip_media_root(song_path)
        for t in known_tracks:
            tpath = getattr(t, "filepath", "") or ""
            if rel and strip_media_root(tpath) == rel:
                return t
        for t in known_tracks or []:
            title = str(info.get("title") or "")
            artist = str(info.get("artist") or "")
            if not title or not artist:
                continue
            t_title = str(getattr(t, "title", "") or "")
            t_artists = str(getattr(t, "artists", "") or "")
            if t_title != title:
                continue
            if artist not in t_artists:
                continue
            if not duration_matches(info.get("length") or 0, getattr(t, "duration", 0) or 0):
                continue
            return t
        return None


def build_resolver(client: SubsonicClient) -> TrackIdResolver:
    return TrackIdResolver(client)


class NavidromeBridge:
    """Play-queue bridge between the Swing Music queue and a Subsonic
    (Navidrome) instance.

    Push: map every queued track to a Navidrome track id and call
    ``savePlayQueue.view`` with the id list plus the current index.
    Pull: call ``getPlayQueue.view``, resolve ids back to Swing Music
    tracks, and expose the current index / position (ms).
    """

    def __init__(self, client: SubsonicClient, resolver: TrackIdResolver | None = None) -> None:
        self.client = client
        self.resolver = resolver if resolver is not None else TrackIdResolver(client)
        self.queue_ids: list[str] = []
        self.current: int = 0
        self.position_ms: int = 0

    # -- push --------------------------------------------------------------

    def push(
        self,
        tracks: list[Any],
        current_index: int,
        position_seconds: float = 0.0,
    ) -> bool:
        """Push the queue to Navidrome. Returns False if any track cannot be resolved."""
        ids: list[str] = []
        for track in tracks:
            tid = self.resolver.id_for_track(track)
            if not tid:
                logger.warning("Cannot resolve Navidrome id for track %r", getattr(track, "title", track))
                return False
            ids.append(tid)
        if not ids:
            return False
        current = current_index if 0 <= current_index < len(ids) else 0
        try:
            self.client.save_play_queue(ids, current)
        except Exception as exc:
            logger.warning("Navidrome push failed: %s", exc)
            raise
        self.queue_ids = ids
        self.current = current
        self.position_ms = int(max(0.0, position_seconds) * 1000.0)
        return True

    # -- pull --------------------------------------------------------------

    def pull(self, known_tracks: list[Any] | None = None) -> tuple[list[Any], int, float] | None:
        """Fetch the Navidrome queue and resolve it to Swing Music tracks."""
        payload = self.client.get_play_queue()
        raw = payload.get("playlist") or []
        ids: list[str] = []
        for item in raw:
            sid = _song_id(item)
            if sid:
                ids.append(sid)
        current = int(payload.get("current") or 0)
        tracks = self.resolver.tracks_for_ids(ids, known_tracks or [])
        # Position of the current track, in ms (Subsonic reports ms).
        position_s = 0.0
        if 0 <= current < len(raw):
            cur_item = raw[current]
            if isinstance(cur_item, dict) and cur_item.get("position") is not None:
                try:
                    position_s = max(0.0, float(cur_item["position"]) / 1000.0)
                except (TypeError, ValueError):
                    pass
        self.queue_ids = ids
        self.current = max(0, min(current, len(ids) - 1 if ids else 0))
        self.position_ms = int(position_s * 1000.0)
        return tracks, self.current, position_s
