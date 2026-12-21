"""Swing Music REST API client."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

SORT_MODES: list[tuple[str, str]] = [
    ("popularity", "Popularity"),
    ("newest", "Newest → Oldest"),
    ("oldest", "Oldest → Newest"),
    ("release_desc", "Release Date ↓"),
    ("release_asc", "Release Date ↑"),
    ("title_asc", "Title A → Z"),
    ("title_desc", "Title Z → A"),
    ("artist_asc", "Artist A → Z"),
    ("album_asc", "Album A → Z"),
    ("duration_asc", "Duration ↑"),
    ("duration_desc", "Duration ↓"),
    ("default", "Default / Track #"),
]

SORT_LABELS = dict(SORT_MODES)


@dataclass
class Track:
    trackhash: str
    title: str
    filepath: str
    artists: str = "Unknown Artist"
    artisthash: str = ""
    album: str = ""
    albumhash: str = ""
    duration: int = 0
    track_num: int = 0
    disc: int = 1
    bitrate: int = 0
    is_favorite: bool = False
    last_mod: float = 0.0
    date: int = 0
    image: str = ""

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Track":
        raw_artists = d.get("artists") or d.get("albumartists") or []
        artisthash = ""
        if isinstance(raw_artists, list):
            artist_names = [
                a.get("name", "") if isinstance(a, dict) else str(a)
                for a in raw_artists
            ]
            artist_str = ", ".join(n for n in artist_names if n) or "Unknown Artist"
            for a in raw_artists:
                if isinstance(a, dict) and a.get("artisthash"):
                    artisthash = str(a["artisthash"])
                    break
        else:
            artist_str = str(raw_artists) or "Unknown Artist"
        if not artisthash:
            ah_list = d.get("artisthashes") or []
            if isinstance(ah_list, list) and ah_list:
                artisthash = str(ah_list[0])

        last_mod = d.get("last_mod") or d.get("lastmodified") or d.get("date") or 0
        try:
            last_mod_f = float(last_mod)
        except (TypeError, ValueError):
            last_mod_f = 0.0

        try:
            date_i = int(d.get("date") or 0)
        except (TypeError, ValueError):
            date_i = 0

        try:
            dur_i = int(d.get("duration") or 0)
        except (TypeError, ValueError):
            dur_i = 0

        return cls(
            trackhash=str(d.get("trackhash") or d.get("hash") or ""),
            title=str(d.get("title") or d.get("og_title") or "Untitled"),
            filepath=str(d.get("filepath") or ""),
            artists=artist_str,
            artisthash=artisthash,
            album=str(d.get("album") or d.get("og_album") or ""),
            albumhash=str(d.get("albumhash") or ""),
            duration=dur_i,
            track_num=int(d.get("track") or 0),
            disc=int(d.get("disc") or 1),
            bitrate=int(d.get("bitrate") or 0),
            is_favorite=bool(d.get("is_favorite", False)),
            last_mod=last_mod_f,
            date=date_i,
            image=str(d.get("image") or ""),
        )


@dataclass
class Folder:
    name: str
    path: str
    trackcount: int = 0
    foldercount: int = 0

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Folder":
        return cls(
            name=str(d.get("name") or ""),
            path=str(d.get("path") or ""),
            trackcount=int(d.get("trackcount") or 0),
            foldercount=int(d.get("foldercount") or 0),
        )


@dataclass
class Album:
    albumhash: str
    title: str
    artists: str = "Unknown Artist"
    trackcount: int = 0
    date: int = 0
    duration: int = 0
    image: str = ""

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Album":
        raw_artists = d.get("albumartists") or d.get("artists") or []
        if isinstance(raw_artists, list):
            names = [a.get("name", "") if isinstance(a, dict) else str(a) for a in raw_artists]
            artist_str = ", ".join(n for n in names if n) or "Unknown Artist"
        else:
            artist_str = str(raw_artists) or "Unknown Artist"
        return cls(
            albumhash=str(d.get("albumhash") or ""),
            title=str(d.get("title") or d.get("og_title") or "Untitled Album"),
            artists=artist_str,
            trackcount=int(d.get("trackcount") or 0),
            date=int(d.get("date") or 0),
            duration=int(d.get("duration") or 0),
            image=str(d.get("image") or ""),
        )


@dataclass
class Artist:
    artisthash: str
    name: str
    trackcount: int = 0
    albumcount: int = 0

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Artist":
        return cls(
            artisthash=str(d.get("artisthash") or ""),
            name=str(d.get("name") or "Unknown Artist"),
            trackcount=int(d.get("trackcount") or 0),
            albumcount=int(d.get("albumcount") or 0),
        )


@dataclass
class Playlist:
    id: str
    name: str
    count: int = 0
    duration: int = 0

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Playlist":
        return cls(
            id=str(d.get("id") or ""),
            name=str(d.get("name") or "Untitled Playlist"),
            count=int(d.get("count") or 0),
            duration=int(d.get("duration") or 0),
        )


@dataclass
class FolderResult:
    path: str
    folders: list[Folder] = field(default_factory=list)
    tracks: list[Track] = field(default_factory=list)
    total: int = 0
    home: str = ""


@dataclass
class ArtistPage:
    artist: Artist
    tracks: list[Track] = field(default_factory=list)
    albums: list[Album] = field(default_factory=list)
    singles: list[Album] = field(default_factory=list)
    duration: int = 0
    genres: list[str] = field(default_factory=list)
    image: str = ""
    image_bytes: bytes = b""


@dataclass
class TopSearchResult:
    top_kind: str = ""  # "artist" | "album" | "track" | ""
    top_item: Artist | Album | Track | None = None
    top_image: str = ""
    top_image_bytes: bytes = b""
    artists: list[Artist] = field(default_factory=list)
    albums: list[Album] = field(default_factory=list)
    tracks: list[Track] = field(default_factory=list)


def _strip_music_prefix(filepath: str) -> str:
    fp = filepath.replace("\\", "/").lstrip("/")
    for prefix in ("music/", "Music/"):
        if fp.startswith(prefix):
            return fp[len(prefix):]
    return fp


def resolve_local_path(filepath: str, local_music_dir: str = "~/Music") -> Path | None:
    """Return local Path if the server track filepath already exists under local_music_dir."""
    if not filepath:
        return None
    raw = Path(filepath).expanduser()
    if raw.is_file():
        return raw
    if not local_music_dir:
        return None
    base = Path(local_music_dir).expanduser()
    if not base.is_dir():
        return None

    rel = _strip_music_prefix(filepath)
    cand = base / rel
    if cand.is_file():
        return cand

    # Fallback: progressively strip leading path segments (handles custom mount prefixes)
    parts = Path(filepath.replace("\\", "/").lstrip("/")).parts
    for i in range(1, len(parts)):
        c = base.joinpath(*parts[i:])
        if c.is_file():
            return c
    return None


AUDIO_EXTS = {".mp3", ".flac", ".m4a", ".ogg", ".opus", ".wav", ".aac", ".wma"}


def scan_local_tracks(local_music_dir: str = "~/Music") -> list[Track]:
    """Scan local_music_dir for audio files so sw-tui can browse & play offline."""
    import hashlib
    import re

    base = Path(local_music_dir or "~/Music").expanduser()
    if not base.is_dir():
        return []
    tracks: list[Track] = []
    for root, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        rel_dir = Path(root).relative_to(base)
        dir_name = rel_dir.name if str(rel_dir) != "." else ""
        dir_artist = ""
        dir_album = dir_name
        if " - " in dir_name:
            dir_artist, dir_album = [p.strip() for p in dir_name.split(" - ", 1)]

        for fn in sorted(files):
            if fn.startswith("."):
                continue
            p = Path(root) / fn
            if p.suffix.lower() not in AUDIO_EXTS:
                continue
            stem = p.stem
            track_num = 0
            m = re.match(r"^(\d{1,3})\s*[-._]\s*(.+)$", stem)
            if m:
                track_num = int(m.group(1))
                stem = m.group(2).strip()
            artist = dir_artist or "Unknown Artist"
            title = stem
            if not dir_artist and " - " in stem:
                artist, title = [x.strip() for x in stem.split(" - ", 1)]
            th = hashlib.sha1(str(p).encode("utf-8", errors="ignore")).hexdigest()[:16]
            try:
                mtime = p.stat().st_mtime
            except OSError:
                mtime = 0.0
            tracks.append(
                Track(
                    trackhash=f"local:{th}",
                    title=title,
                    filepath=str(p),
                    artists=artist,
                    album=dir_album,
                    track_num=track_num,
                    last_mod=mtime,
                )
            )
    return tracks


def extract_local_cover_bytes(filepath: str) -> bytes:
    """Return cover art bytes from a sidecar image or embedded ID3v2 APIC frame."""
    if not filepath:
        return b""
    p = Path(filepath).expanduser()
    folder = p.parent
    if folder.is_dir():
        for name in ("cover.jpg", "cover.jpeg", "cover.png", "cover.webp", "folder.jpg", "folder.png"):
            cand = folder / name
            if cand.is_file():
                try:
                    return cand.read_bytes()
                except OSError:
                    pass
    if not p.is_file() or p.suffix.lower() != ".mp3":
        return b""
    try:
        with p.open("rb") as f:
            head = f.read(10)
            if len(head) < 10 or head[:3] != b"ID3":
                return b""
            ver = head[3]
            tag_size = (
                ((head[6] & 0x7F) << 21)
                | ((head[7] & 0x7F) << 14)
                | ((head[8] & 0x7F) << 7)
                | (head[9] & 0x7F)
            )
            data = f.read(min(tag_size, 8 * 1024 * 1024))
    except OSError:
        return b""

    pos = 0
    end = len(data)
    while pos + 10 <= end:
        fid = data[pos : pos + 4]
        if fid == b"\x00\x00\x00\x00":
            break
        if ver == 4:
            fsize = (
                ((data[pos + 4] & 0x7F) << 21)
                | ((data[pos + 5] & 0x7F) << 14)
                | ((data[pos + 6] & 0x7F) << 7)
                | (data[pos + 7] & 0x7F)
            )
        else:
            fsize = int.from_bytes(data[pos + 4 : pos + 8], "big")
        pos += 10
        if fsize <= 0 or pos + fsize > end:
            break
        if fid == b"APIC":
            payload = data[pos : pos + fsize]
            if len(payload) < 4:
                return b""
            enc = payload[0]
            mime_end = payload.find(b"\x00", 1)
            if mime_end == -1 or mime_end + 2 >= len(payload):
                return b""
            idx = mime_end + 2  # skip null + picture type byte
            if enc in (1, 2):  # UTF-16
                while idx + 1 < len(payload):
                    if payload[idx] == 0 and payload[idx + 1] == 0:
                        idx += 2
                        break
                    idx += 2
            else:  # ISO-8859-1 or UTF-8
                desc_end = payload.find(b"\x00", idx)
                if desc_end == -1:
                    return b""
                idx = desc_end + 1
            return payload[idx:] if idx < len(payload) else b""
        pos += fsize
    return b""


def group_local_albums(tracks: list[Track]) -> list[Album]:
    """Group locally scanned tracks into Album objects by parent folder."""
    buckets: dict[str, list[Track]] = {}
    for t in tracks:
        if not t.filepath:
            continue
        folder = str(Path(t.filepath).parent)
        buckets.setdefault(folder, []).append(t)

    albums: list[Album] = []
    for folder, items in buckets.items():
        if not items:
            continue
        first = items[0]
        folder_name = Path(folder).name
        if " - " in folder_name:
            artist, title = [x.strip() for x in folder_name.split(" - ", 1)]
        else:
            title = first.album or folder_name or "Local Tracks"
            artist = first.artists or "Various Artists"
        latest = max((t.last_mod for t in items), default=0.0)
        albums.append(
            Album(
                albumhash=f"local_album:{folder}",
                title=title,
                artists=artist,
                trackcount=len(items),
                date=int(latest) if latest else 0,
                duration=sum(t.duration for t in items),
                image=first.filepath,
            )
        )
    return sorted(albums, key=lambda a: (a.artists.lower(), a.title.lower()))


def local_album_tracks(tracks: list[Track], albumhash: str) -> list[Track]:
    """Return sorted tracks belonging to a local_album:<folder> hash."""
    if not albumhash.startswith("local_album:"):
        return []
    target_folder = albumhash[len("local_album:") :]
    items = [t for t in tracks if t.filepath and str(Path(t.filepath).parent) == target_folder]
    return sorted(items, key=lambda t: (t.disc, t.track_num, t.title.lower()))


def target_local_path(filepath: str, local_music_dir: str = "~/Music") -> Path:
    """Destination path inside local_music_dir preserving relative folder structure."""
    base = Path(local_music_dir or "~/Music").expanduser()
    rel = _strip_music_prefix(filepath) or "track.audio"
    return base / rel


def sort_tracks(tracks: list[Track], mode: str) -> list[Track]:
    """Client-side sorting supporting popularity, release date, oldest/newest, A-Z, Z-A, artist, album, duration."""
    if mode in ("default", "popularity"):
        return list(tracks)
    if mode == "release_desc":
        return sorted(tracks, key=lambda t: (t.date or int(t.last_mod), t.title.lower()), reverse=True)
    if mode == "release_asc":
        return sorted(tracks, key=lambda t: (t.date or int(t.last_mod) or 9999999999, t.title.lower()))
    has_timestamps = any(t.last_mod or t.date for t in tracks)
    if mode == "newest":
        if not has_timestamps:
            # Endpoints like /favorites/tracks & /nothome/recents/added already return Newest -> Oldest
            return list(tracks)
        return sorted(tracks, key=lambda t: (t.last_mod, t.date, t.title.lower()), reverse=True)
    if mode == "oldest":
        if not has_timestamps:
            return list(reversed(tracks))
        return sorted(tracks, key=lambda t: (t.last_mod, t.date, t.title.lower()))
    if mode == "title_asc":
        return sorted(tracks, key=lambda t: t.title.lower())
    if mode == "title_desc":
        return sorted(tracks, key=lambda t: t.title.lower(), reverse=True)
    if mode == "artist_asc":
        return sorted(tracks, key=lambda t: (t.artists.lower(), t.album.lower(), t.track_num))
    if mode == "album_asc":
        return sorted(tracks, key=lambda t: (t.album.lower(), t.disc, t.track_num, t.title.lower()))
    if mode == "duration_asc":
        return sorted(tracks, key=lambda t: t.duration)
    if mode == "duration_desc":
        return sorted(tracks, key=lambda t: t.duration, reverse=True)
    return list(tracks)


def _folder_sort_params(mode: str) -> dict[str, Any]:
    mapping: dict[str, tuple[str, bool, str, bool]] = {
        "newest": ("last_mod", True, "lastmod", True),
        "oldest": ("last_mod", False, "lastmod", False),
        "title_asc": ("title", False, "name", False),
        "title_desc": ("title", True, "name", True),
        "artist_asc": ("artists", False, "name", False),
        "album_asc": ("album", False, "name", False),
        "duration_asc": ("duration", False, "name", False),
        "duration_desc": ("duration", True, "name", True),
        "default": ("default", False, "lastmod", True),
    }
    t_by, t_rev, f_by, f_rev = mapping.get(mode, ("default", False, "lastmod", True))
    return {
        "sorttracksby": t_by,
        "tracksort_reverse": t_rev,
        "sortfoldersby": f_by,
        "foldersort_reverse": f_rev,
    }


class SwingMusicAPI:
    """HTTP client for a Swing Music server."""

    def __init__(self, base_url: str = "", access_token: str = "") -> None:
        self.base_url = base_url.rstrip("/")
        self.access_token = access_token
        self._client = httpx.Client(timeout=15.0, follow_redirects=True)
        self._apply_auth()

    def configure(self, base_url: str, access_token: str = "") -> None:
        self.base_url = base_url.rstrip("/")
        self.access_token = access_token
        self._apply_auth()

    def _apply_auth(self) -> None:
        self._client.headers.clear()
        self._client.cookies.clear()
        if self.access_token:
            self._client.headers["Authorization"] = f"Bearer {self.access_token}"
            self._client.cookies.set("access_token_cookie", self.access_token)

    def auth_headers(self) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self.access_token:
            headers["Authorization"] = f"Bearer {self.access_token}"
            headers["Cookie"] = f"access_token_cookie={self.access_token}"
        return headers

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def check_auth(self, timeout: float | None = None) -> tuple[bool, str]:
        if not self.base_url:
            return False, "No server URL configured"
        try:
            r = self._client.get(self._url("/auth/user"), timeout=timeout or 15.0)
            if r.status_code == 200:
                data = r.json()
                user = data.get("username") or data.get("user", {}).get("username") or "user"
                return True, str(user)
            return False, f"HTTP {r.status_code}"
        except Exception as exc:
            return False, str(exc)

    def check_auth_multi(self, urls: list[str], timeout: float = 4.0) -> tuple[bool, str, str]:
        """TCP-probe and authenticate all URLs in parallel; first HTTP 200 wins.

        Returns (ok, active_url, username_or_error).
        """
        import socket
        from concurrent.futures import ThreadPoolExecutor, as_completed
        from urllib.parse import urlparse

        if not urls:
            return False, "", "No server URL configured"

        # Deduplicate while preserving order
        seen: set[str] = set()
        uniq_urls: list[str] = []
        for u in urls:
            nu = u.rstrip("/")
            if nu and nu not in seen:
                seen.add(nu)
                uniq_urls.append(nu)

        hdrs = self.auth_headers()

        def _probe_and_auth(url: str) -> tuple[bool, str, str]:
            parsed = urlparse(url)
            host = parsed.hostname
            if not host:
                return False, url, "Invalid URL"
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            try:
                with socket.create_connection((host, port), timeout=0.35):
                    pass
            except OSError:
                return False, url, "Server unreachable"
            try:
                with httpx.Client(timeout=timeout, follow_redirects=True) as client:
                    r = client.get(f"{url}/auth/user", headers=hdrs)
                if r.status_code == 200:
                    data = r.json()
                    user = data.get("username") or data.get("user", {}).get("username") or "user"
                    return True, url, str(user)
                return False, url, f"HTTP {r.status_code}"
            except Exception as exc:
                return False, url, str(exc)

        ex = ThreadPoolExecutor(max_workers=min(4, len(uniq_urls)))
        try:
            futures = [ex.submit(_probe_and_auth, u) for u in uniq_urls]
            last_err = "Server unreachable"
            for fut in as_completed(futures):
                ok, url, info = fut.result()
                if ok:
                    self.base_url = url
                    ex.shutdown(wait=False, cancel_futures=True)
                    return True, url, info
                last_err = info
        finally:
            ex.shutdown(wait=False, cancel_futures=True)
        return False, uniq_urls[0], last_err

    def login(self, server_url: str, username: str, password: str) -> tuple[bool, str, str]:
        """Returns (ok, access_token, message)."""
        self.configure(server_url, "")
        try:
            r = self._client.post(
                self._url("/auth/login"),
                json={"username": username, "password": password},
            )
            if r.status_code == 200:
                data = r.json()
                token = str(data.get("accesstoken") or data.get("access_token") or "")
                if not token:
                    token = str(r.cookies.get("access_token_cookie") or "")
                self.access_token = token
                self._apply_auth()
                return True, token, "Logged in"
            try:
                msg = r.json().get("msg") or f"HTTP {r.status_code}"
            except Exception:
                msg = f"HTTP {r.status_code}"
            return False, "", str(msg)
        except Exception as exc:
            return False, "", str(exc)

    def get_folder(self, path: str = "$home", sort_mode: str = "newest", limit: int = 5000) -> FolderResult:
        payload = {
            "folder": path or "$home",
            "start": 0,
            "limit": limit,
            "tracks_only": False,
            **_folder_sort_params(sort_mode),
        }
        r = self._client.post(self._url("/folder"), json=payload)
        r.raise_for_status()
        data = r.json()
        folders = [Folder.from_dict(f) for f in (data.get("folders") or [])]
        tracks = [Track.from_dict(t) for t in (data.get("tracks") or [])]
        return FolderResult(
            path=str(data.get("path") or path),
            folders=folders,
            tracks=tracks,
            total=int(data.get("total") or len(tracks)),
            home=str(data.get("home") or ""),
        )

    def get_recently_added(self, limit: int = 80) -> list[Track]:
        try:
            r = self._client.get(self._url(f"/nothome/recents/added?limit={limit}"))
            r.raise_for_status()
            data = r.json()
            items = data.get("items") or data.get("tracks") or []
            tracks: list[Track] = []
            for item in items:
                inner = item.get("item") if isinstance(item, dict) and "item" in item else item
                if isinstance(inner, dict) and (inner.get("trackhash") or inner.get("filepath")):
                    tracks.append(Track.from_dict(inner))
            if tracks:
                return tracks
        except Exception:
            pass
        # Fallback to $home folder tracks sorted by newest last_mod
        return self.get_folder("$home", sort_mode="newest", limit=limit).tracks

    def get_recently_played(self, limit: int = 80) -> list[Track]:
        r = self._client.get(self._url(f"/nothome/recents/played?limit={limit}"))
        r.raise_for_status()
        data = r.json()
        items = data.get("items") or data.get("tracks") or []
        tracks: list[Track] = []
        for item in items:
            inner = item.get("item") if isinstance(item, dict) and "item" in item else item
            if isinstance(inner, dict) and (inner.get("trackhash") or inner.get("filepath")):
                tracks.append(Track.from_dict(inner))
        return tracks

    def get_random_tracks(self, limit: int = 100) -> list[Track]:
        r = self._client.get(self._url(f"/track/random?limit={limit}"))
        r.raise_for_status()
        data = r.json()
        return [Track.from_dict(t) for t in (data.get("tracks") or [])]

    def get_favorites(self, limit: int = 5000) -> list[Track]:
        r = self._client.get(self._url(f"/favorites/tracks?start=0&limit={limit}"))
        r.raise_for_status()
        data = r.json()
        raw = data.get("tracks") or data.get("data") or []
        tracks = [Track.from_dict(t) for t in raw]
        for t in tracks:
            t.is_favorite = True
        return tracks

    def toggle_favorite(self, track: Track) -> bool:
        endpoint = "/favorites/remove" if track.is_favorite else "/favorites/add"
        r = self._client.post(
            self._url(endpoint),
            json={"type": "track", "hash": track.trackhash},
        )
        if r.status_code == 200:
            track.is_favorite = not track.is_favorite
            return True
        return False

    def get_playlists(self) -> list[Playlist]:
        r = self._client.get(self._url("/playlists?no_images=true"))
        r.raise_for_status()
        data = r.json()
        return [Playlist.from_dict(p) for p in (data.get("data") or [])]

    def get_playlist_tracks(self, pid: str, limit: int = 5000) -> list[Track]:
        r = self._client.get(self._url(f"/playlists/{pid}?no_tracks=false&start=0&limit={limit}"))
        r.raise_for_status()
        data = r.json()
        return [Track.from_dict(t) for t in (data.get("tracks") or [])]

    def create_playlist(self, name: str) -> Playlist | None:
        r = self._client.post(self._url("/playlists/new"), json={"name": name.strip()})
        if r.status_code not in (200, 201):
            return None
        data = r.json() or {}
        pl = data.get("playlist") if isinstance(data.get("playlist"), dict) else data
        if isinstance(pl, dict) and (pl.get("id") or pl.get("name")):
            return Playlist.from_dict(pl)
        return None

    def add_to_playlist(self, pid: str, itemhash: str, itemtype: str = "tracks") -> tuple[bool, str]:
        r = self._client.post(
            self._url(f"/playlists/{pid}/add"),
            json={"itemhash": itemhash, "itemtype": itemtype},
        )
        if r.status_code in (200, 201):
            return True, ""
        try:
            data = r.json()
            msg = str(data.get("msg") or data.get("error") or data.get("detail") or f"HTTP {r.status_code}")
        except Exception:
            msg = f"HTTP {r.status_code}"
        return False, msg

    def get_albums(self, limit: int = 300, sort_by: str = "created_date", reverse: bool = True) -> list[Album]:
        r = self._client.get(
            self._url(f"/getall/albums?start=0&limit={limit}&sortby={sort_by}&reverse={1 if reverse else 0}")
        )
        r.raise_for_status()
        data = r.json()
        return [Album.from_dict(a) for a in (data.get("items") or [])]

    def get_album_tracks(self, albumhash: str) -> list[Track]:
        r = self._client.post(self._url("/album"), json={"albumhash": albumhash, "albumlimit": 0})
        r.raise_for_status()
        data = r.json()
        tracks = [Track.from_dict(t) for t in (data.get("tracks") or [])]
        return sorted(tracks, key=lambda t: (t.disc, t.track_num, t.title.lower()))

    def get_artists(self, limit: int = 300, sort_by: str = "name", reverse: bool = False) -> list[Artist]:
        r = self._client.get(
            self._url(f"/getall/artists?start=0&limit={limit}&sortby={sort_by}&reverse={1 if reverse else 0}")
        )
        r.raise_for_status()
        data = r.json()
        return [Artist.from_dict(a) for a in (data.get("items") or [])]

    def get_album_cover_bytes(self, album: Album) -> bytes:
        img = album.image or (f"{album.albumhash}.webp" if album.albumhash and not album.albumhash.startswith("local_album:") else "")
        if not img:
            return b""
        for ep in (f"/img/thumbnail/{img}", f"/img/thumbnail/medium/{img}", f"/img/thumbnail/small/{img}", f"/img/thumbnail/large/{img}"):
            try:
                r = self._client.get(self._url(ep))
                if r.status_code == 200 and r.content:
                    return r.content
            except Exception:
                pass
        return b""

    def get_track_cover_bytes(self, track: Track) -> bytes:
        img = track.image or (f"{track.albumhash}.webp" if track.albumhash else "")
        if not img:
            return b""
        for ep in (f"/img/thumbnail/{img}", f"/img/thumbnail/large/{img}", f"/img/thumbnail/medium/{img}", f"/img/thumbnail/small/{img}"):
            try:
                r = self._client.get(self._url(ep))
                if r.status_code == 200 and r.content:
                    return r.content
            except Exception:
                pass
        return b""

    def get_lyrics(self, track: Track) -> tuple[bool, list[tuple[int, str]]]:
        """Fetch lyrics for a track.

        Returns (synced, lines) where lines are (time_ms, text) pairs; for
        unsynced lyrics the time is 0. Empty list when nothing was found.
        """
        payload = {"trackhash": track.trackhash, "filepath": track.filepath}
        r = self._client.post(self._url("/lyrics"), json=payload)
        r.raise_for_status()
        data = r.json() or {}
        if data.get("error"):
            return False, []
        raw = data.get("lyrics")
        if isinstance(raw, list):
            lines: list[tuple[int, str]] = []
            for item in raw:
                if isinstance(item, dict):
                    try:
                        ts = int(float(item.get("time") or 0))
                    except (TypeError, ValueError):
                        ts = 0
                    lines.append((ts, str(item.get("text") or "")))
                else:
                    lines.append((0, str(item)))
            return bool(data.get("synced")), lines
        if isinstance(raw, str) and raw.strip():
            return False, [(0, line) for line in raw.splitlines()]
        return False, []

    def get_artist_tracks(self, artisthash: str) -> list[Track]:
        r = self._client.get(self._url(f"/artist/{artisthash}?tracklimit=0&albumlimit=0"))
        r.raise_for_status()
        data = r.json()
        return [Track.from_dict(t) for t in (data.get("tracks") or [])]

    def get_artist_page(self, artisthash: str) -> ArtistPage:
        r = self._client.get(self._url(f"/artist/{artisthash}?tracklimit=0&albumlimit=1000"))
        r.raise_for_status()
        data = r.json()
        art_raw = data.get("artist") or {}
        artist = Artist.from_dict(art_raw)
        if not artist.artisthash:
            artist.artisthash = artisthash

        alb_dict = data.get("albums") if isinstance(data.get("albums"), dict) else {}
        albums = [Album.from_dict(a) for a in (alb_dict.get("albums") or [])]
        albums.extend(Album.from_dict(a) for a in (alb_dict.get("compilations") or []))
        singles = [Album.from_dict(a) for a in (alb_dict.get("singles_and_eps") or [])]
        singles.extend(Album.from_dict(a) for a in (alb_dict.get("appearances") or []))

        albums.sort(key=lambda a: (a.date, a.title.lower()), reverse=True)
        singles.sort(key=lambda a: (a.date, a.title.lower()), reverse=True)

        album_date_map = {a.albumhash: a.date for a in (*albums, *singles) if a.albumhash and a.date}
        tracks = [Track.from_dict(t) for t in (data.get("tracks") or [])]
        for t in tracks:
            if not t.date and t.albumhash in album_date_map:
                t.date = album_date_map[t.albumhash]

        genres = [
            g.get("name", "") if isinstance(g, dict) else str(g)
            for g in (art_raw.get("genres") or [])
        ]
        genres = [g for g in genres if g][:5]
        image = str(art_raw.get("image") or f"{artisthash}.webp")
        image_bytes = b""
        if image:
            for ep in (f"/img/artist/small/{image}", f"/img/artist/{image}"):
                try:
                    ri = self._client.get(self._url(ep))
                    if ri.status_code == 200 and ri.content:
                        image_bytes = ri.content
                        break
                except Exception:
                    pass

        return ArtistPage(
            artist=artist,
            tracks=tracks,
            albums=albums,
            singles=singles,
            duration=int(art_raw.get("duration") or 0),
            genres=genres,
            image=image,
            image_bytes=image_bytes,
        )

    def get_top_image_bytes(self, kind: str, item: Artist | Album | Track | None, image: str = "") -> bytes:
        if item is None:
            return b""
        if kind == "artist" and isinstance(item, Artist):
            img = image or (f"{item.artisthash}.webp" if item.artisthash else "")
            eps = (f"/img/artist/small/{img}", f"/img/artist/{img}")
        elif kind == "album" and isinstance(item, Album):
            img = image or (f"{item.albumhash}.webp" if item.albumhash else "")
            eps = (f"/img/thumbnail/{img}", f"/img/thumbnail/medium/{img}", f"/img/thumbnail/small/{img}")
        elif kind == "track" and isinstance(item, Track):
            return self.get_track_cover_bytes(item)
        else:
            return b""
        if not img:
            return b""
        for ep in eps:
            try:
                r = self._client.get(self._url(ep))
                if r.status_code == 200 and r.content:
                    return r.content
            except Exception:
                pass
        return b""

    def search_top(self, query: str) -> TopSearchResult:
        """Fetch Deezer-style unified top search results from /search/top."""
        q = quote(query.strip())
        r = self._client.get(self._url(f"/search/top?q={q}"))
        r.raise_for_status()
        data = r.json() or {}
        top_raw = data.get("top_result")
        top_kind = ""
        top_item: Artist | Album | Track | None = None
        top_image = ""
        if isinstance(top_raw, dict):
            top_image = str(top_raw.get("image") or "")
            t = str(top_raw.get("type") or "").lower()
            if t == "artist" or ("artisthash" in top_raw and "trackhash" not in top_raw and "albumhash" not in top_raw):
                top_kind = "artist"
                top_item = Artist.from_dict(top_raw)
            elif t == "album" or ("albumhash" in top_raw and "trackhash" not in top_raw):
                top_kind = "album"
                top_item = Album.from_dict(top_raw)
            elif t == "track" or "trackhash" in top_raw or "filepath" in top_raw:
                top_kind = "track"
                top_item = Track.from_dict(top_raw)

        top_image_bytes = self.get_top_image_bytes(top_kind, top_item, top_image)
        artists = [Artist.from_dict(a) for a in (data.get("artists") or [])]
        albums = [Album.from_dict(a) for a in (data.get("albums") or [])]
        tracks = [Track.from_dict(t) for t in (data.get("tracks") or [])]
        return TopSearchResult(
            top_kind=top_kind,
            top_item=top_item,
            top_image=top_image,
            top_image_bytes=top_image_bytes,
            artists=artists,
            albums=albums,
            tracks=tracks,
        )

    def download_track(self, track: Track, local_music_dir: str = "~/Music", quality: str = "original") -> tuple[str, Path]:
        """Download track into local_music_dir unless already present.

        Returns ("exists", path) or ("downloaded", path).
        """
        existing = resolve_local_path(track.filepath, local_music_dir)
        if existing is not None:
            return "exists", existing

        dest = target_local_path(track.filepath, local_music_dir)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        urls = self.stream_urls(track, quality=quality)
        headers = self.auth_headers()
        last_status = 0
        with httpx.Client(timeout=120.0, follow_redirects=True) as client:
            for i, url in enumerate(urls):
                with client.stream("GET", url, headers=headers) as resp:
                    last_status = resp.status_code
                    if resp.status_code == 404 and i + 1 < len(urls):
                        continue
                    resp.raise_for_status()
                    with open(tmp, "wb") as fh:
                        for chunk in resp.iter_bytes(chunk_size=65536):
                            if chunk:
                                fh.write(chunk)
                    os.replace(tmp, dest)
                    return "downloaded", dest
        raise RuntimeError(f"Download failed (HTTP {last_status})")

    def search_tracks(self, query: str, limit: int = 60) -> list[Track]:
        q = quote(query.strip())
        r = self._client.get(self._url(f"/search/?itemtype=tracks&start=0&q={q}&limit={limit}"))
        r.raise_for_status()
        data = r.json()
        return [Track.from_dict(t) for t in (data.get("results") or [])]

    def search_albums(self, query: str, limit: int = 200) -> list[Album]:
        ql = query.strip().lower()
        all_albums = self.get_albums(limit=5000)
        tokens = ql.split()
        matches = [
            a for a in all_albums
            if all(tok in a.title.lower() or tok in a.artists.lower() for tok in tokens)
        ]
        # Rank exact/prefix title matches first
        matches.sort(key=lambda a: (0 if a.title.lower().startswith(ql) else (1 if ql in a.title.lower() else 2), a.title.lower()))
        if matches:
            return matches[:limit]
        # Fallback to server fuzzy search if no substring match
        q = quote(query.strip())
        r = self._client.get(self._url(f"/search/?itemtype=albums&start=0&q={q}&limit={limit}"))
        r.raise_for_status()
        return [Album.from_dict(a) for a in (r.json().get("results") or [])]

    def search_artists(self, query: str, limit: int = 200) -> list[Artist]:
        ql = query.strip().lower()
        all_artists = self.get_artists(limit=5000)
        tokens = ql.split()
        matches = [a for a in all_artists if all(tok in a.name.lower() for tok in tokens)]
        matches.sort(key=lambda a: (0 if a.name.lower().startswith(ql) else 1, a.name.lower()))
        if matches:
            return matches[:limit]
        q = quote(query.strip())
        r = self._client.get(self._url(f"/search/?itemtype=artists&start=0&q={q}&limit={limit}"))
        r.raise_for_status()
        return [Artist.from_dict(a) for a in (r.json().get("results") or [])]

    def stream_url(self, track: Track, quality: str = "original", legacy: bool = True) -> str:
        fp = quote(track.filepath, safe="")
        if legacy:
            return self._url(f"/file/{track.trackhash}/legacy?filepath={fp}")
        return self._url(f"/file/{track.trackhash}?filepath={fp}&quality={quality}")

    def stream_urls(self, track: Track, quality: str = "original") -> list[str]:
        return [
            self.stream_url(track, quality=quality, legacy=True),
            self.stream_url(track, quality=quality, legacy=False),
        ]
