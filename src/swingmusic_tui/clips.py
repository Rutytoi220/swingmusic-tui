"""YouTube clip lookup and a per-track URL/offset cache.

The cache lives next to the main config in ``~/.config/swingmusic-tui/clips.json``
and maps a track key (trackhash) to the chosen YouTube video plus a sync offset.
"""

from __future__ import annotations

import array
import json
import math
import re
import shutil
import subprocess
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path

CLIPS_FILE = Path.home() / ".config" / "swingmusic-tui" / "clips.json"
COOKIES_FILE = Path.home() / ".config" / "swingmusic-tui" / "cookies.txt"

_WATCH_RE = re.compile(r"(?:v=|youtu\.be/|shorts/|embed/)([A-Za-z0-9_-]{11})")


@dataclass
class ClipResult:
    video_id: str
    title: str
    channel: str = ""
    duration: float = 0.0

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.video_id}"

    @property
    def label(self) -> str:
        return self.title or self.video_id


@dataclass
class ClipEntry:
    url: str
    title: str = ""
    offset: float = 0.0
    video_id: str = ""
    # True once the video has been checked to be a real (moving) video, or was
    # picked by the user. Entries saved by older versions lack it and get
    # verified once on first play.
    verified: bool = False
    # True once the offset was auto-detected (or set by hand). Without this the
    # offset is assumed unknown and estimated from the audio once.
    synced: bool = False


def available() -> bool:
    """Whether the external tools needed for clip playback are installed."""
    return bool(shutil.which("yt-dlp") and shutil.which("ffmpeg"))


def _read_cache() -> dict[str, dict]:
    try:
        raw = json.loads(CLIPS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    return {str(k): v for k, v in raw.items() if isinstance(v, dict)}


def _write_cache(data: dict[str, dict]) -> None:
    try:
        CLIPS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CLIPS_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(CLIPS_FILE)
    except Exception:
        pass


def get(key: str) -> ClipEntry | None:
    raw = _read_cache().get(key)
    if not raw:
        return None
    url = str(raw.get("url") or "")
    if not url:
        return None
    try:
        offset = float(raw.get("offset") or 0.0)
    except (TypeError, ValueError):
        offset = 0.0
    return ClipEntry(
        url=url,
        title=str(raw.get("title") or ""),
        offset=offset,
        video_id=str(raw.get("video_id") or ""),
        verified=bool(raw.get("verified") or False),
        synced=bool(raw.get("synced") or False),
    )


_CACHE_LOCK = threading.Lock()


def put(key: str, entry: ClipEntry) -> None:
    with _CACHE_LOCK:
        data = _read_cache()
        data[key] = asdict(entry)
        _write_cache(data)


def remove(key: str) -> None:
    """Forget a cached clip choice (used when it turns out to be a static image)."""
    with _CACHE_LOCK:
        data = _read_cache()
        if data.pop(key, None) is not None:
            _write_cache(data)


def video_id_from_url(url: str) -> str:
    match = _WATCH_RE.search(url.strip())
    return match.group(1) if match else ""


def clean_query(text: str) -> str:
    return " ".join(text.split())


def _ytdlp() -> list[str]:
    """Base yt-dlp command, using deno (when available) and cookies.txt."""
    args = ["yt-dlp", "--no-warnings"]
    if shutil.which("deno"):
        args += ["--js-runtimes", "deno"]
    if COOKIES_FILE.exists():
        args += ["--cookies", str(COOKIES_FILE)]
    return args


def search(query: str, limit: int = 6) -> list[ClipResult]:
    """Search YouTube with yt-dlp and return candidate videos."""
    if not shutil.which("yt-dlp"):
        return []
    query = clean_query(query)
    if not query:
        return []
    cmd = _ytdlp() + [
        "--flat-playlist",
        "--skip-download",
        "--print",
        "%(id)s\t%(title)s\t%(channel)s\t%(duration)s",
        f"ytsearch{limit}:{query}",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
    except Exception:
        return []
    results: list[ClipResult] = []
    for line in (proc.stdout or "").splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        video_id = parts[0].strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
            continue
        title = parts[1].strip()
        channel = parts[2].strip() if len(parts) > 2 else ""
        duration: float = 0.0
        if len(parts) > 3:
            try:
                duration = float(parts[3])
            except ValueError:
                duration = 0.0
        results.append(ClipResult(video_id=video_id, title=title, channel=channel, duration=duration))
    return results


_STREAM_CACHE: dict[str, tuple[str, float]] = {}
_STREAM_LOCK = threading.Lock()
STREAM_TTL = 90.0  # short enough that paused/resumed URLs are refreshed before 403


def forget_stream(url: str) -> None:
    """Drop a memoised stream URL (it was rejected or has gone stale)."""
    with _STREAM_LOCK:
        _STREAM_CACHE.pop(url, None)


def resolve_stream(url: str) -> str:
    """Resolve a watch URL to a direct video stream URL for ffmpeg.

    Results are memoised for a few minutes so the prefetch warms them up and
    switching to a prepared track does not wait on yt-dlp at all.

    Raises RuntimeError with a readable message when yt-dlp cannot resolve it.
    """
    now = time.monotonic()
    with _STREAM_LOCK:
        cached = _STREAM_CACHE.get(url)
        if cached is not None and now - cached[1] < STREAM_TTL:
            return cached[0]
    if not shutil.which("yt-dlp"):
        raise RuntimeError("yt-dlp is not installed")
    cmd = _ytdlp() + [
        "--no-playlist",
        "-f",
        "bv*[protocol*=m3u8][height<=480]/bv*[protocol*=m3u8]/bv*[height<=480][ext=mp4]/bv*[height<=480]/b[height<=480]",
        "-g",
        url,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("yt-dlp timed out") from exc
    if proc.returncode != 0:
        message = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise RuntimeError(message[-1] if message else "yt-dlp failed")
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if line.startswith("http://") or line.startswith("https://"):
            with _STREAM_LOCK:
                _STREAM_CACHE[url] = (line, time.monotonic())
            return line
    raise RuntimeError("yt-dlp returned no stream URL")


def probe_aspect(stream_url: str) -> float | None:
    """Display aspect ratio (width / height) of a stream's first video track.

    Returns ``None`` when ffprobe is missing or cannot read the stream; the
    caller falls back to 16:9.
    """
    if not shutil.which("ffprobe"):
        return None
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height,sample_aspect_ratio:stream_side_data=rotation",
        "-of",
        "default=noprint_wrappers=1",
        stream_url,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=12)
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    width = height = 0
    sar_num = sar_den = 0
    for line in (proc.stdout or "").splitlines():
        key, _, value = line.partition("=")
        value = value.strip()
        if key == "width":
            try:
                width = int(value)
            except ValueError:
                width = 0
        elif key == "height":
            try:
                height = int(value)
            except ValueError:
                height = 0
        elif key == "sample_aspect_ratio" and ":" in value:
            try:
                sar_num, sar_den = (int(x) for x in value.split(":", 1))
            except ValueError:
                sar_num = sar_den = 0
    if width <= 0 or height <= 0:
        return None
    aspect = width / height
    if sar_num > 0 and sar_den > 0:
        aspect *= sar_num / sar_den
    if not (0.4 <= aspect <= 4.0):
        return None
    return aspect


def format_offset(seconds: float) -> str:
    sign = "+" if seconds >= 0 else "−"
    return f"{sign}{abs(seconds):.1f}s"


# Noise in track titles that hurts YouTube search on music-video uploads.
_TITLE_NOISE_RE = re.compile(
    r"[\(\[\{][^\)\]\}]*?\b(?:remaster(?:ed)?|explicit|album version|deluxe|"
    r"mono|stereo|clean|edit)\b[^\)\]\}]*?[\)\]\}]",
    re.IGNORECASE,
)


def clean_title(title: str) -> str:
    """Strip brackets like "(Album Version)"/"[Explicit]" from a track title."""
    return clean_query(_TITLE_NOISE_RE.sub(" ", title or ""))


def score_result(
    result: ClipResult,
    title: str = "",
    artists: str = "",
    duration: float = 0.0,
) -> float:
    """Heuristic score: real music videos beat static/lyric/audio uploads.

    YouTube searches for a song are full of "Official Audio", lyric videos and
    auto-generated "Artist - Topic" uploads that show a static album cover for
    the whole track. Those are demoted; uploads that advertise a video win.
    """
    t = (result.title or "").lower()
    ch = (result.channel or "").lower()
    score = 0.0

    if "official music video" in t or "official video" in t:
        score += 4.0
    elif "music video" in t or "[video]" in t or "(video)" in t or "videoclip" in t:
        score += 3.0
    if "vevo" in t or ch.rstrip().endswith("vevo"):
        score += 2.0
    if "official" in t or "official" in ch:
        score += 1.0

    # Left channel qualifies too ("ArtistVEVO" often has no "- Topic").
    if "topic" in ch:
        score -= 5.0  # auto-generated art tracks
    for word, penalty in (
        ("lyric", -4.0),
        ("audio", -4.0),
        ("visuali", -4.0),  # visualizer / visualiser
        ("album cover", -4.0),
        ("art track", -4.0),
        ("slideshow", -3.0),
        ("wallpaper", -3.0),
        ("static", -3.0),
        ("1 hour", -5.0),
        ("full album", -5.0),
    ):
        if word in t:
            score += penalty

    if "slowed" in t or "reverb" in t or "nightcore" in t or "8d" in t:
        score -= 3.0
    title_l = title.lower()
    for word, penalty in (
        ("amv", -6.0),
        ("gmv", -6.0),
        ("mmv", -6.0),
        ("anime", -5.0),
        ("fan video", -4.0),
        ("fan-made", -4.0),
        ("fanmade", -4.0),
        ("tribute", -3.0),
    ):
        if re.search(rf"\b{re.escape(word)}\b", t) and word not in title_l:
            score += penalty
    if artists:
        primary_artist = artists.split(",")[0].strip().lower()
        if primary_artist and primary_artist in ch and "topic" not in ch:
            score += 1.5
    if "cover" in t and artists and artists.split(",")[0].strip().lower() not in ch:
        score -= 2.0  # someone else's cover version
    if "live" in t and "live" not in title_l:
        score -= 2.0

    # Length is a strong signal: official audio and MVs match the track length,
    # while full-album uploads and concert rips do not.
    if duration > 0 and result.duration > 0:
        diff = abs(result.duration - duration)
        if diff <= 15:
            score += 2.0
        elif diff <= 40:
            score += 1.0
        elif diff > 150:
            score -= 3.0
    return score


def rank(
    results: list[ClipResult],
    title: str = "",
    artists: str = "",
    duration: float = 0.0,
) -> list[ClipResult]:
    """Reorder search results best-first for use as a clip."""
    scored = [
        (score_result(r, title, artists, duration), i, r) for i, r in enumerate(results)
    ]
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [r for _s, _i, r in scored]


def _frame(stream: str, at: float, size: int = 64) -> bytes | None:
    """Grab one small grayscale frame at ``at`` seconds (None on failure)."""
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{max(0.0, at):.3f}",
        "-i",
        stream,
        "-frames:v",
        "1",
        "-vf",
        f"scale={size}:{size},format=gray",
        "-f",
        "rawvideo",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=15)
    except Exception:
        return None
    data = proc.stdout or b""
    if proc.returncode != 0 or len(data) < size * size:
        return None
    return data[: size * size]


def looks_static(stream: str, duration: float) -> bool | None:
    """True when the stream barely changes between two distant points.

    Detects "song + static album cover" uploads (official audio, art tracks).
    Returns None when the frames could not be sampled, so callers don't reject
    a video they couldn't check.
    """
    span = duration if duration and duration > 20 else 120.0
    a = _frame(stream, span * 0.25)
    b = _frame(stream, span * 0.7)
    if a is None or b is None:
        return None
    diff = sum(abs(x - y) for x, y in zip(a, b)) / len(a)
    return diff < 2.0


def track_key(track) -> str:
    """Cache key for a track (trackhash, with a readable fallback)."""
    return track.trackhash or f"{track.artists} - {track.title}"


# -- sync offset detection ------------------------------------------------

ENV_RATE = 1000  # audio sample rate used for the envelope
ENV_WINDOW = 100  # samples per energy value -> 10 values per second
ENV_SCALE = ENV_RATE // ENV_WINDOW


def resolve_audio(url: str) -> str:
    """Resolve a watch URL to a direct audio-only stream URL (for ffmpeg)."""
    if not shutil.which("yt-dlp"):
        raise RuntimeError("yt-dlp is not installed")
    cmd = _ytdlp() + ["--no-playlist", "-f", "ba/b", "-g", url]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("yt-dlp timed out") from exc
    if proc.returncode != 0:
        message = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise RuntimeError(message[-1] if message else "yt-dlp failed")
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if line.startswith("http://") or line.startswith("https://"):
            return line
    raise RuntimeError("yt-dlp returned no audio URL")


def _envelope(stream: str, seconds: float, headers: str = "") -> list[float]:
    """Loudness envelope of a stream: 10 values per second."""
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error"]
    if headers:
        cmd += ["-headers", headers]
    cmd += [
        "-t",
        f"{seconds:.1f}",
        "-i",
        stream,
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(ENV_RATE),
        "-f",
        "s16le",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=20)
    except Exception:
        return []
    data = proc.stdout or b""
    usable = len(data) - len(data) % 2
    samples = array.array("h")
    samples.frombytes(data[:usable])
    values: list[float] = []
    for start in range(0, len(samples) - ENV_WINDOW + 1, ENV_WINDOW):
        total = 0
        for value in samples[start : start + ENV_WINDOW]:
            total += value * value
        values.append(math.sqrt(total / ENV_WINDOW))
    return values


def estimate_offset(
    video_url: str,
    song_url: str,
    duration: float = 0.0,
    song_headers: str = "",
    max_lag: float = 45.0,
    window: float = 30.0,
) -> float | None:
    """Estimate how far into the video the song starts (its lead-in).

    Both audio streams are reduced to a loudness envelope; the offset is the
    shift that best aligns them. Returns None when the match is unconvincing,
    so the caller keeps whatever offset it had.
    """
    try:
        video_stream = resolve_audio(video_url)
    except Exception:
        return None

    song_seconds = min(window, duration) if duration and duration > 10 else window
    song = _envelope(song_url, song_seconds, headers=song_headers)
    if len(song) < 10 * 8:  # need at least ~8s of song
        return None
    video = _envelope(video_stream, song_seconds + max_lag)
    if len(video) < len(song) + 10:
        return None

    count = len(song)
    mean = sum(song) / count
    centred = [value - mean for value in song]
    norm = math.sqrt(sum(value * value for value in centred)) or 1.0
    centred = [value / norm for value in centred]

    best_lag = -1
    best_score = -2.0
    for lag in range(0, len(video) - count + 1):
        window_values = video[lag : lag + count]
        window_mean = sum(window_values) / count
        numerator = 0.0
        denominator = 0.0
        for value, reference in zip(window_values, centred):
            delta = value - window_mean
            numerator += delta * reference
            denominator += delta * delta
        if denominator <= 1e-9:
            continue
        score = numerator / math.sqrt(denominator)
        if score > best_score:
            best_score = score
            best_lag = lag

    if best_lag < 0 or best_score < 0.45:
        return None
    return best_lag / ENV_SCALE


def prepare_entry(
    track, song_url: str = "", song_headers: str = "", sync: bool = True
) -> ClipEntry | None:
    """Return a ready clip for a track: picked, verified and sync-aligned.

    Searches YouTube when nothing is cached, rejects static album-cover
    uploads, and estimates the sync offset (the video's lead-in) from the
    audio when it is not known yet. Result is stored in the cache.
    """
    key = track_key(track)
    title = track.title or ""
    artists = track.artists or ""
    duration = float(getattr(track, "duration", 0) or 0)

    entry = get(key)
    if entry is not None and entry.verified and entry.synced:
        return entry

    if entry is None:
        results = rank(
            search(f"{artists} {clean_title(title)}", limit=10), title, artists, duration
        )
        # If nothing looks like a real music video, widen the search once.
        if results and score_result(results[0], title, artists, duration) < 1.0:
            extra = search(
                f"{artists} {clean_title(title)} official video", limit=10
            )
            seen = {r.video_id for r in results}
            results = rank(
                results + [r for r in extra if r.video_id not in seen],
                title,
                artists,
                duration,
            )
        if not results:
            return None

        best = results[0]
        verified = False
        for candidate in results[:4]:
            try:
                stream = resolve_stream(candidate.url)
            except Exception:
                continue
            if looks_static(stream, duration or float(candidate.duration or 0)):
                continue
            best = candidate
            verified = True
            break
        entry = ClipEntry(
            url=best.url,
            title=best.title,
            offset=0.0,
            video_id=best.video_id,
            verified=verified,
        )
        put(key, entry)

    if not entry.verified:
        try:
            if looks_static(resolve_stream(entry.url), duration):
                remove(key)  # static image: forget it
                return None
        except Exception:
            pass
        entry.verified = True
        put(key, entry)

    if sync and not entry.synced:
        if entry.offset < 1.0 and song_url:
            estimate = estimate_offset(
                entry.url, song_url, duration, song_headers=song_headers
            )
            if estimate is not None:
                entry.offset = round(estimate, 1)
        entry.synced = True
        put(key, entry)

    return entry
