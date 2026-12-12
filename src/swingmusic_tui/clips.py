"""YouTube clip lookup and a per-track URL/offset cache.

The cache lives next to the main config in ``~/.config/swingmusic-tui/clips.json``
and maps a track key (trackhash) to the chosen YouTube video plus a sync offset.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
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
    )


def put(key: str, entry: ClipEntry) -> None:
    data = _read_cache()
    data[key] = asdict(entry)
    _write_cache(data)


def video_id_from_url(url: str) -> str:
    match = _WATCH_RE.search(url.strip())
    return match.group(1) if match else ""


def clean_query(text: str) -> str:
    return " ".join(text.split())


def _ytdlp() -> list[str]:
    """Base yt-dlp command, using cookies.txt when the user provided one."""
    args = ["yt-dlp", "--no-warnings"]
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
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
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


def resolve_stream(url: str) -> str:
    """Resolve a watch URL to a direct video stream URL for ffmpeg.

    Raises RuntimeError with a readable message when yt-dlp cannot resolve it.
    """
    if not shutil.which("yt-dlp"):
        raise RuntimeError("yt-dlp is not installed")
    cmd = _ytdlp() + [
        "--no-playlist",
        "-f",
        "bv*[height<=480][ext=mp4]/bv*[height<=480]/b[height<=480]",
        "-g",
        url,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("yt-dlp timed out") from exc
    if proc.returncode != 0:
        message = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise RuntimeError(message[-1] if message else "yt-dlp failed")
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if line.startswith("http://") or line.startswith("https://"):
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
