"""In-terminal YouTube clip rendered over the now-playing cover.

Frames are decoded by ffmpeg and drawn through the kitty graphics protocol
(Unicode placeholders) straight into the ``#qnp-cover`` panel, so the clip
replaces the album cover instead of opening a popup. The clip is always
muted; the song's own audio keeps playing. While the song is paused a
single frame at the current position stays on screen.

Sync model:  video_time = song_position + offset
where ``offset`` is the length of the intro in the YouTube video (saved per
track and adjustable live with ``,``/``.`` (±1s) and ``{``/``}`` (±10s)).
"""

from __future__ import annotations

import io
import subprocess
import threading
import time
from pathlib import Path

from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import DataTable, Input, Static

from . import clips
from .api import Track
from .graphics import kitty_delete_payload, kitty_placeholder, kitty_png_payload
from .player import AudioPlayer

FPS = 20

# Two alternating image ids keep placeholder updates flicker-free.
CLIP_IMAGE_IDS = (0xE0FF01, 0xE0FF02)


def _fmt_time(seconds: float | int) -> str:
    s = max(0, int(seconds))
    m, sec = divmod(s, 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h}:{m:02d}:{sec:02d}"
    return f"{m:02d}:{sec:02d}"


def frame_dims(px_w: int, px_h: int) -> tuple[int, int]:
    """Clip frame size matching the cover's pixel box (aspect preserved).

    The box is capped so huge terminals don't push oversized frames through
    the kitty protocol; kitty scales the image up to the placeholder grid.
    """
    px_w = max(64, int(px_w))
    px_h = max(64, int(px_h))
    longest = max(px_w, px_h)
    if longest > 640:
        scale = 640 / longest
        px_w = max(64, int(round(px_w * scale)))
        px_h = max(64, int(round(px_h * scale)))
    return px_w, px_h


def intro_span(offset: float, seconds: float, min_lead_in: float = 3.0) -> tuple[float, float]:
    """How long to play the clip at the start, and where the song then resumes.

    Returns ``(clip_seconds, song_position)``. The clip always starts at 0:00
    (with its own audio); the song then continues from the point the clip
    reached, so nothing is played twice. A video that really starts later than
    the song (a lead-in bigger than ``min_lead_in``) needs at least that much
    time, otherwise the configured ``seconds`` are used.
    """
    lead_in = offset if offset >= min_lead_in else 0.0
    length = max(lead_in, max(0.0, seconds))
    return length, max(0.0, length - offset)


def layout_grid(
    panel_cols: int,
    panel_rows: int,
    cell_w: float,
    cell_h: float,
    aspect: float,
) -> tuple[int, int, int, int]:
    """Fit a clip of ``aspect`` inside the cover panel.

    Returns ``(grid_cols, grid_rows, frame_w, frame_h)``: the kitty placeholder
    grid (centred in the panel by the widget) and the matching image pixel size,
    so the video keeps its real shape instead of being cropped to the square.
    """
    panel_cols = max(6, panel_cols)
    panel_rows = max(4, panel_rows)
    cell_w = max(1.0, cell_w)
    cell_h = max(1.0, cell_h)
    aspect = min(4.0, max(0.5, aspect))

    max_w = panel_cols * cell_w
    max_h = panel_rows * cell_h
    if max_w / max_h > aspect:
        px_h = max_h
        px_w = px_h * aspect
    else:
        px_w = max_w
        px_h = px_w / aspect

    grid_cols = max(6, min(panel_cols, int(px_w / cell_w)))
    grid_rows = max(4, min(panel_rows, int(px_h / cell_h)))
    frame_w, frame_h = frame_dims(int(round(grid_cols * cell_w)), int(round(grid_rows * cell_h)))
    return grid_cols, grid_rows, frame_w, frame_h


class ClipResultsModal(ModalScreen["clips.ClipResult | None"]):
    """Pick one of the YouTube search results."""

    CSS = """
    ClipResultsModal {
        align: center middle;
        background: rgba(6, 7, 12, 0.86);
    }
    #clipres-box {
        width: 96;
        max-width: 96%;
        height: auto;
        max-height: 22;
        padding: 1 2;
        background: $sw-panel2;
        border: round $sw-blue;
    }
    #clipres-title {
        text-style: bold;
        color: $sw-accent;
        margin-bottom: 1;
    }
    #clipres-table {
        height: auto;
        max-height: 15;
        background: $sw-panel2;
    }
    #clipres-hint {
        color: $sw-muted;
        margin-top: 1;
    }
    """

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("q", "cancel", "Cancel", show=False),
    ]

    def __init__(self, results: list["clips.ClipResult"], query: str) -> None:
        super().__init__()
        self.results = results
        self.query_text = query

    def compose(self) -> ComposeResult:
        with Vertical(id="clipres-box"):
            yield Static(f"YouTube results for [b]{self.query_text}[/]", id="clipres-title")
            yield DataTable(id="clipres-table", cursor_type="row")
            yield Static("Enter: use this video   Esc / q: cancel", id="clipres-hint")

    def on_mount(self) -> None:
        table = self.query_one("#clipres-table", DataTable)
        table.add_columns("#", "Title", "Channel", "Length")
        for i, result in enumerate(self.results, start=1):
            table.add_row(str(i), result.title, result.channel, _fmt_time(result.duration))
        table.focus()
        if self.results:
            table.move_cursor(row=0, animate=False)

    def action_cancel(self) -> None:
        self.dismiss(None)

    def _choose(self) -> None:
        table = self.query_one("#clipres-table", DataTable)
        row = table.cursor_row
        if 0 <= row < len(self.results):
            self.dismiss(self.results[row])

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        self._choose()

    def on_key(self, event: events.Key) -> None:
        if event.key in ("j", "down"):
            event.stop()
            self.query_one("#clipres-table", DataTable).action_cursor_down()
        elif event.key in ("k", "up"):
            event.stop()
            self.query_one("#clipres-table", DataTable).action_cursor_up()
        elif event.key in ("enter",):
            event.stop()
            self._choose()


class ClipUrlModal(ModalScreen["str | None"]):
    """Paste a YouTube link manually (fallback when the search is wrong)."""

    CSS = """
    ClipUrlModal {
        align: center middle;
        background: rgba(6, 7, 12, 0.86);
    }
    #clipurl-box {
        width: 80;
        max-width: 96%;
        height: auto;
        padding: 1 2;
        background: $sw-panel2;
        border: round $sw-blue;
    }
    #clipurl-title {
        text-style: bold;
        color: $sw-accent;
        margin-bottom: 1;
    }
    #clipurl-hint {
        color: $sw-muted;
        margin-top: 1;
    }
    """

    BINDINGS = [Binding("escape", "cancel", "Cancel", show=False)]

    def __init__(self, current: str = "") -> None:
        super().__init__()
        self.current = current

    def compose(self) -> ComposeResult:
        with Vertical(id="clipurl-box"):
            yield Static("Paste a YouTube link for this track", id="clipurl-title")
            yield Input(
                value=self.current,
                placeholder="https://www.youtube.com/watch?v=…",
                id="clipurl-input",
            )
            yield Static("Enter: use this video   Esc: cancel", id="clipurl-hint")

    def on_mount(self) -> None:
        inp = self.query_one("#clipurl-input", Input)
        inp.focus()
        inp.cursor_position = len(inp.value)

    def action_cancel(self) -> None:
        self.dismiss(None)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        value = event.value.strip()
        self.dismiss(value or None)


class ClipIntroService:
    """Plays the video's intro (with its own audio) when a track starts.

    Music videos often begin with a lead-in before the music starts; the sync
    offset is exactly that lead-in length (``video_time = song_position +
    offset``). With this service enabled the song is held at 0:00 while the
    clip's intro plays — the clip's audio from 0:00 to the offset, plus the
    video frames when the cover clip is on — and then the downloaded song
    starts at 0:00 with the clip muted and locked to it.
    """

    MIN_INTRO = 3.0  # a detected lead-in shorter than this is not a lead-in

    def __init__(self, app) -> None:
        self.app = app
        self.player: AudioPlayer = app.player
        self.mode: str = "off"  # off | clip | on
        self.active: bool = False
        self.started_at: float = 0.0
        self.duration: float = 0.0
        self._key: str = ""
        self._armed: bool = False
        self._done: set[str] = set()
        self._presynced: str = ""
        self._handover: float = 0.0
        self._arm_until: float = 0.0
        self._prefetching: bool = False
        self._log_path = Path.home() / ".config" / "swingmusic-tui" / "clip-intro.log"
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._audio: subprocess.Popen[bytes] | None = None

    # -- lifecycle ------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        try:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            self._log_path.write_text("", encoding="utf-8")
        except Exception:
            pass
        self._log(f"service start (mode={self.mode})")
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="swtui-clip-intro", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._kill_audio()
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None

    def _log(self, message: str) -> None:
        """Append a line to clip-intro.log (small, overwritten each run)."""
        try:
            stamp = time.strftime("%H:%M:%S")
            with open(self._log_path, "a", encoding="utf-8") as handle:
                handle.write(f"{stamp} {message}\n")
        except Exception:
            pass

    def _status(self, message: str) -> None:
        try:
            self.app.call_from_thread(self.app._set_status, message)
        except Exception:
            pass

    def elapsed(self) -> float | None:
        """Seconds into the intro while it plays, else None."""
        if not self.active:
            return None
        return time.monotonic() - self.started_at

    # -- helpers --------------------------------------------------------

    def _kill_audio(self) -> None:
        proc, self._audio = self._audio, None
        ClipCoverRenderer._kill(proc)

    def _mode_allows(self) -> bool:
        if self.mode == "on":
            return True
        if self.mode == "clip":
            return self.app.clip_renderer.on
        return False

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception as exc:
                import traceback

                self._log(f"tick error: {type(exc).__name__}: {exc}")
                self._log(traceback.format_exc())
                self.active = False
                self._kill_audio()
            self._stop.wait(0.15)

    def _tick(self) -> None:
        track = self.player.current_track
        if track is None:
            self._key = ""
            self._armed = False
            return
        key = clips.track_key(track)
        if key != self._key:
            self._key = key
            self._presynced = ""
            self._armed = False
            self._arm_until = time.monotonic() + 2.5
            self._log(
                f"track {key} pos={self.player.position:.2f} "
                f"playing={self.player.is_playing} paused={self.player.is_paused}"
            )
        # Arm for a track that is just starting from the beginning. Retried for
        # a moment because the player may not have flipped is_playing yet.
        if (
            not self._armed
            and not self.active
            and time.monotonic() < self._arm_until
            and key not in self._done
            and self.player.position <= 1.5
            and self.player.is_playing
            and not self.player.is_paused
        ):
            self._armed = True
            self._log("armed for intro")
        if self._armed and not self.active:
            if not self._mode_allows():
                self._armed = False
                self._log(f"intro skipped: mode {self.mode} not allowed (clip off)")
            else:
                self._play_intro(key, track)
                return
        # While a track plays, prepare the next one so its intro can start
        # instantly (search, verification and offset detection are slow).
        self._maybe_prefetch()

    def _maybe_prefetch(self) -> None:
        if self.active or not self.player.is_playing or self.player.is_paused:
            return
        if self.mode == "off" and not self.app.clip_renderer.on:
            return  # nobody is going to show the clip: don't spend the network
        if self.player.position < 20 or self._presynced == self._key:
            return
        upcoming = self._next_track()
        if upcoming is None:
            return
        self._presynced = self._key
        key = clips.track_key(upcoming)
        entry = clips.get(key)
        if entry is not None and entry.verified and entry.synced:
            return
        if self._prefetching:
            return
        # Never block the tick loop: it has to react within a couple of seconds
        # when the next track starts.
        self._prefetching = True

        def worker() -> None:
            try:
                song_url, song_headers = self.app.clip_song_source(upcoming)
                clips.prepare_entry(upcoming, song_url, song_headers)
                self._log(f"prefetched {key}")
            except Exception as exc:  # pragma: no cover - best effort
                self._log(f"prefetch failed: {exc}")
            finally:
                self._prefetching = False

        threading.Thread(target=worker, name="swtui-clip-prefetch", daemon=True).start()

    def _next_track(self):
        """The track that will play next (queue order, shuffle aware)."""
        try:
            display = self.player.queue_display()
        except Exception:
            return None
        current = self.player.current_track
        if current is None:
            return None
        cur_key = clips.track_key(current)
        for pos, (_index, track) in enumerate(display):
            if clips.track_key(track) == cur_key:
                if pos + 1 < len(display):
                    return display[pos + 1][1]
                break
        return None

    def _play_intro(self, key: str, track) -> None:
        self._armed = False
        self._done.add(key)
        # Hold the song at the start while we work out (or fetch) the clip.
        self.player.pause()
        song_url, song_headers = self.app.clip_song_source(track)
        entry = clips.prepare_entry(track, song_url, song_headers)
        if entry is None:
            self._log("intro skipped: no clip found")
            self._resume(key, 0.0)
            return
        try:
            stream = clips.resolve_stream(entry.url)
        except Exception as exc:
            self._log(f"intro skipped: cannot open the clip ({exc})")
            self._resume(key, 0.0)
            return

        # Play the clip from 0:00 (with its own audio) for ``length`` seconds.
        # A video that genuinely starts later than the song needs at least its
        # own lead-in; otherwise the configured length is used. The song then
        # picks up exactly where the clip left off.
        target = float(getattr(self.app.cfg, "clip_intro_seconds", 10) or 10)
        duration, self._handover = intro_span(float(entry.offset), target, self.MIN_INTRO)
        self._log(
            f"intro start: clip 0..{duration:.1f}s, handover at {self._handover:.1f}s "
            f"(offset {entry.offset})"
        )
        self._status(f"Clip intro: {duration:.0f}s, then the song")
        self.duration = duration
        self.started_at = time.monotonic()
        self.active = True
        self._bump_renderer()
        try:
            cmd = [
                "ffplay",
                "-nodisp",
                "-autoexit",
                "-loglevel",
                "quiet",
                "-ss",
                "0",
                "-t",
                f"{duration + 0.15:.3f}",
                stream,
            ]
            self._audio = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            self._audio = None

        # Wait for the intro to finish (or the user to do something else).
        while not self._stop.is_set():
            if time.monotonic() - self.started_at >= duration:
                break
            if self.player.current_track is None:
                break
            cur_key = (
                self.player.current_track.trackhash
                or f"{self.player.current_track.artists} - {self.player.current_track.title}"
            )
            if cur_key != key:
                break
            self._stop.wait(0.05)

        self._log("intro end")
        self._status(f"Song continues from {self._handover:.0f}s")
        self._kill_audio()
        self._resume(key, self._handover)
        self.active = False
        self._bump_renderer()

    def _resume(self, key: str, position: float = 0.0) -> None:
        """Start the held song (unless the user already skipped elsewhere)."""
        self.active = False
        if self.player.current_track is None:
            return
        if clips.track_key(self.player.current_track) != key:
            return
        if position > 0.1:
            self.player.set_position(position)
        else:
            self.player.set_position(0.0)
        self.player.play()

    def _bump_renderer(self) -> None:
        try:
            self.app.clip_renderer.bump()
        except Exception:
            pass


class ClipCoverRenderer:
    """Background thread drawing the track's clip into the ``#qnp-cover`` panel.

    The app pushes the cover panel geometry (and visibility) with
    :meth:`set_panel_state`; the renderer idles while the panel is hidden and
    resumes when it comes back. Frames always follow ``song_position + offset``
    and a still frame is shown whenever the song is paused.
    """

    def __init__(self, app) -> None:
        self.app = app
        self.player: AudioPlayer = app.player

        self._track: Track | None = None
        self._entry: clips.ClipEntry | None = None
        self._offset: float = 0.0
        self._stream: str | None = None
        self._stream_url: str = ""
        self._stream_at: float = 0.0
        self._aspect: float | None = None
        self._lag: float = 0.0  # measured ffmpeg startup latency, used for sync
        self._lag_attempts: int = 0
        self._seek_mode: int = 0  # 0 = input seek, 1 = output seek (fallback)
        self._fail_streak: int = 0
        self._cover_error: bool = False
        # Song clock interpolation: the cvlc backend reports whole seconds, so
        # the raw position jumps by 1s. Extrapolate from the last change instead.
        self._pos_seen: float = -1.0
        self._pos_at: float = 0.0
        # Frames are shown a moment after their timestamp is computed (encode,
        # kitty upload, terminal write); aim slightly ahead to compensate.
        self._display_lag: float = 0.06

        # (cols, rows, visible, pixel_width, pixel_height) of the cover panel.
        self._state: tuple[int, int, bool, int, int] | None = None
        self._size: tuple[int, int] = (0, 0)
        self._frame_px: tuple[int, int] = (0, 0)

        self._running = False
        self._stop = threading.Event()
        self._restart = threading.Event()
        self._thread: threading.Thread | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._frame_parity = 0
        self._searching = False
        self._status = ""
        self._ui_thread_id: int | None = None

    # -- lifecycle ------------------------------------------------------

    @property
    def on(self) -> bool:
        return self._running

    @property
    def offset(self) -> float:
        return self._offset

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._ui_thread_id = threading.get_ident()
        self._seek_mode = 0
        self._fail_streak = 0
        self._cover_error = False
        # Fresh events per run so a winding-down thread from a previous
        # toggle can't be revived by clearing the current ones.
        stop = self._stop = threading.Event()
        restart = self._restart = threading.Event()
        self._thread = threading.Thread(
            target=self._pump, args=(stop, restart), name="swtui-clip", daemon=True
        )
        self._thread.start()
        self._set_status("Starting…")

    def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        self._stop.set()
        self._kill(self._proc)
        self._proc = None
        for image_id in CLIP_IMAGE_IDS:
            try:
                self.app._terminal_write(kitty_delete_payload(image_id))
            except Exception:
                pass
        # Only join off the UI thread: the pump may be blocked waiting for the
        # UI thread to run a posted update, so joining here would freeze it.
        if self._thread is not None and threading.get_ident() != self._ui_thread_id:
            self._thread.join(timeout=2.0)
        self._thread = None
        self._track = None
        self._entry = None
        self._stream = None
        self._aspect = None
        self._lag = 0.0
        self._status = ""
        self._size = (0, 0)

    def set_panel_state(self, cols: int, rows: int, visible: bool, px_w: int, px_h: int) -> None:
        """Called by the app (UI thread) with the cover panel geometry."""
        self._state = (cols, rows, visible, px_w, px_h)

    # -- thread marshalling ---------------------------------------------

    def _post(self, fn, *args) -> None:
        if self._ui_thread_id is not None and threading.get_ident() == self._ui_thread_id:
            try:
                fn(*args)
            except Exception:
                pass
            return
        try:
            self.app.call_from_thread(fn, *args)
        except Exception:
            pass

    # -- status line ----------------------------------------------------

    def _set_status(self, message: str) -> None:
        """Record the pump's state message and refresh the status line."""
        if message == self._status:
            return
        self._status = message
        self._post(self._refresh_status)

    def _refresh_status(self) -> None:
        if not self._running:
            return
        parts = ["[#8c52ff]clip[/]"]
        if self._entry is not None:
            parts.append(self._entry.title or self._entry.url)
        parts.append(f"offset {clips.format_offset(self._offset)}")
        if self._status:
            parts.append(f"[dim]{self._status}[/]")
        parts.append("[dim], . ±0.1s · { } ±1s · u URL · C source · c off[/]")
        try:
            self.app._set_status("  •  ".join(parts))
        except Exception:
            pass

    # -- lookup ---------------------------------------------------------

    def _song_position(self) -> float:
        """Playing position, smoothly interpolated between backend updates.

        The cvlc backend only reports whole seconds, so using ``position``
        directly makes the clip jump by up to a second. Interpolate from the
        moment the value last changed instead.
        """
        pos = float(self.player.position or 0.0)
        now = time.monotonic()
        playing = self.player.is_playing and not self.player.is_paused
        if not playing or pos != self._pos_seen:
            self._pos_seen = pos
            self._pos_at = now
            return pos
        # Clamp so a stalled backend can't make the clip run away.
        return pos + min(now - self._pos_at, 1.5)

    def _intro_elapsed(self) -> float | None:
        intro = getattr(self.app, "clip_intro", None)
        if intro is None:
            return None
        try:
            return intro.elapsed()
        except Exception:
            return None

    def _video_target(self) -> float:
        """Where the video should be right now, in video time."""
        elapsed = self._intro_elapsed()
        if elapsed is not None:
            return elapsed  # intro: follow the wall clock, the song is held
        return self._song_position() + self._offset

    def bump(self) -> None:
        """Ask the pump to restart (used when the intro starts/ends)."""
        self._restart.set()

    @staticmethod
    def _key(track: Track) -> str:
        return clips.track_key(track)

    def _lookup(self, track: Track) -> clips.ClipEntry | None:
        """Pick/verify/sync the clip for a track (cached after the first time)."""
        cached = clips.get(clips.track_key(track))
        if cached is not None and cached.verified and cached.synced:
            return cached
        song_url, song_headers = self.app.clip_song_source(track)
        self._set_status("Preparing clip…")
        entry = clips.prepare_entry(track, song_url, song_headers)
        if self._stop.is_set():
            return None
        return entry

    # -- frames ---------------------------------------------------------

    def _show_frame(self, png: bytes) -> None:
        if self._stop.is_set():
            return
        cols, rows = self._size
        if cols <= 0 or rows <= 0:
            return
        self._frame_parity ^= 1
        image_id = CLIP_IMAGE_IDS[self._frame_parity]
        payload = kitty_png_payload(png, image_id, cols, rows)
        if not payload:
            self._note_cover_error("could not encode the kitty payload")
            return
        self.app._terminal_write(payload)
        try:
            self.app.query_one("#qnp-cover", Static).update(
                kitty_placeholder(image_id, cols, rows)
            )
        except Exception as exc:
            self._note_cover_error(f"cannot update the cover panel ({type(exc).__name__})")

    def _note_cover_error(self, message: str) -> None:
        """Surface a cover-update failure once instead of silently doing nothing."""
        if self._cover_error:
            return
        self._cover_error = True
        try:
            self.app._set_status(f"[#8c52ff]clip[/]  •  [b]error:[/] {message}")
        except Exception:
            pass

    @staticmethod
    def _encode(buf: bytes, width: int, height: int) -> bytes:
        from PIL import Image

        im = Image.frombytes("RGB", (width, height), buf)
        out = io.BytesIO()
        im.save(out, "PNG", compress_level=1)
        return out.getvalue()

    def _spawn(self, stream: str, start: float, width: int, height: int) -> subprocess.Popen[bytes]:
        # Fit the whole video inside the frame box (letterboxed, never cropped)
        # so the clip keeps its real aspect ratio instead of a square crop.
        scale = (
            f"fps={FPS},scale={width}:{height}:force_original_aspect_ratio=decrease,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1"
        )
        seek = ["-ss", f"{max(0.0, start):.3f}"]
        cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error"]
        if self._seek_mode == 0:
            # Fast input seek (default).
            cmd += seek + ["-i", stream]
        else:
            # Slower but more compatible output seek, used after a failure.
            cmd += ["-i", stream] + seek
        cmd += [
            "-an",
            "-sn",
            "-dn",
            "-vf",
            scale,
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "pipe:1",
        ]
        return subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    @staticmethod
    def _read_stderr(proc: subprocess.Popen[bytes]) -> str:
        """Reap ``proc`` and return its last stderr line (readable explanation)."""
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=1.0)
        except Exception:
            pass
        try:
            data = proc.stderr.read() if proc.stderr is not None else b""
        except Exception:
            data = b""
        text = (data or b"").decode("utf-8", "replace").strip()
        return text.splitlines()[-1][:140] if text else ""

    @staticmethod
    def _kill(proc: subprocess.Popen[bytes] | None) -> None:
        if proc is None:
            return
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=1.0)
        except Exception:
            pass

    # -- playback pump --------------------------------------------------

    def _pump(self, stop: threading.Event, restart: threading.Event) -> None:
        try:
            self._pump_loop(stop, restart)
        except BaseException as exc:  # never die silently with the cover stale
            import traceback

            traceback.print_exc()
            self._set_status(f"Clip crashed: {type(exc).__name__}: {exc}")

    def _pump_loop(self, stop: threading.Event, restart: threading.Event) -> None:
        while not stop.is_set():
            restart.clear()

            track = self.player.current_track
            if track is None:
                self._set_status("Nothing playing")
                stop.wait(0.4)
                continue

            if not (self.player.is_playing or self.player.is_paused):
                self._set_status("Song stopped — press space to play")
                stop.wait(0.3)
                continue

            if self._track is None or track.trackhash != self._track.trackhash:
                self._track = track
                self._entry = None
                self._offset = 0.0
                self._stream = None
                self._aspect = None
                self._lag = 0.0
                self._lag_attempts = 0
                self._seek_mode = 0
                self._fail_streak = 0
                self._post(self._refresh_status)

            if self._entry is None:
                self._set_status("Searching YouTube…")
                entry = self._lookup(track)
                if stop.is_set():
                    return
                if entry is None:
                    self._set_status("No clip found — C: pick source, u: paste URL")
                    stop.wait(10.0)
                    continue
                self._entry = entry
                self._offset = entry.offset
                self._post(self._refresh_status)

            self._set_status("Buffering…")
            if (
                self._stream is None
                or self._stream_url != self._entry.url
                or time.monotonic() - self._stream_at > 600
            ):
                try:
                    self._stream = clips.resolve_stream(self._entry.url)
                    self._stream_url = self._entry.url
                    self._stream_at = time.monotonic()
                    self._aspect = clips.probe_aspect(self._stream)
                except Exception as exc:
                    self._stream = None
                    self._set_status(f"Clip unavailable: {exc}")
                    stop.wait(4.0)
                    continue
            stream = self._stream

            state = self._state
            if state is None or not state[2]:
                # Cover panel hidden (another view) — idle until it returns.
                stop.wait(0.5)
                continue
            panel_cols, panel_rows, _visible, px_w, px_h = state
            if panel_cols <= 0 or panel_rows <= 0 or px_w <= 0 or px_h <= 0:
                stop.wait(0.4)
                continue
            cell_w = px_w / panel_cols
            cell_h = px_h / panel_rows
            grid_cols, grid_rows, frame_w, frame_h = layout_grid(
                panel_cols,
                panel_rows,
                cell_w,
                cell_h,
                self._aspect or 16 / 9,
            )
            self._size = (grid_cols, grid_rows)
            self._frame_px = (frame_w, frame_h)

            if restart.is_set() or stop.is_set():
                continue

            intro_on = self._intro_elapsed() is not None
            still = self.player.is_paused and not intro_on
            start = max(0.0, self._video_target())
            stream_start = max(0.0, start + self._lag)
            # Video time of the first decoded frame (what -ss seeks to).
            video_start = start if still else stream_start
            try:
                spawned_at = time.monotonic()
                proc = self._spawn(stream, video_start, frame_w, frame_h)
            except Exception as exc:
                self._set_status(f"ffmpeg failed: {exc}")
                stop.wait(2.0)
                continue
            self._proc = proc
            if stop.is_set():
                self._kill(proc)
                self._proc = None
                return

            # If ffmpeg opens the stream but never delivers a frame, kill it so
            # the blocked read below can't wedge the renderer forever.
            watchdog = threading.Timer(8.0, self._kill, args=(proc,))
            watchdog.daemon = True
            watchdog.start()

            try:
                assert proc.stdout is not None
                if still:
                    # Paused: decode one frame at the song position and hold it.
                    frame_bytes = frame_w * frame_h * 3
                    buf = proc.stdout.read(frame_bytes)
                    if not buf or len(buf) < frame_bytes:
                        err = self._read_stderr(proc)
                        self._fail_streak += 1
                        self._seek_mode = 1 - self._seek_mode
                        self._stream = None  # force a fresh resolve next time
                        self._set_status(f"Clip failed: {err or 'ffmpeg produced no frame'}")
                        stop.wait(0.5 if self._fail_streak < 3 else 6.0)
                        continue
                    self._fail_streak = 0
                    watchdog.cancel()
                    try:
                        png = self._encode(buf, frame_w, frame_h)
                    except Exception as exc:
                        self._set_status(f"Clip encode failed: {exc}")
                        stop.wait(2.0)
                        continue
                    self._post(self._show_frame, png)
                    self._set_status("Paused")
                    last_check = time.monotonic()
                    while not stop.is_set():
                        if restart.is_set():
                            break
                        if not self.player.is_paused:
                            break
                        if self.player.current_track is not self._track:
                            break
                        if abs(self._song_position() - start) > 1.0:
                            break  # seeked while paused: redraw at the new spot
                        if time.monotonic() - last_check > 1.0:
                            last_check = time.monotonic()
                            st = self._state
                            if st is None or not st[2] or (st[0], st[1]) != (panel_cols, panel_rows):
                                break
                        stop.wait(0.2)
                    continue

                self._set_status("Intro" if intro_on else "Playing")
                frame_idx = 0
                frame_bytes = frame_w * frame_h * 3
                first_frame = True
                respawning = False
                failed = False
                while not stop.is_set():
                    if restart.is_set():
                        break
                    in_intro = self._intro_elapsed() is not None
                    if not in_intro and not (self.player.is_playing and not self.player.is_paused):
                        break
                    if self.player.current_track is not self._track:
                        break
                    if frame_idx % 16 == 0:
                        st = self._state
                        if st is None or not st[2] or (st[0], st[1]) != (panel_cols, panel_rows):
                            break

                    # Drive playback off the song clock rather than the wall
                    # clock: compare the timestamp of the next frame with where
                    # the song should be and hold or drop frames to stay locked.
                    err = (video_start + frame_idx / FPS) - (
                        self._video_target() + self._display_lag
                    )
                    self._last_err = err
                    if err > 1.2 or err < -1.2:
                        break  # too far gone (seek / stall): reseek below
                    if err > 0.06:
                        # Ahead of the song: hold this frame until it catches up.
                        time.sleep(min(err, 0.12))
                        continue

                    buf = proc.stdout.read(frame_bytes)
                    if not buf or len(buf) < frame_bytes:
                        if frame_idx == 0:
                            # No frame at all: ffmpeg died. Report why and retry
                            # with the other seek strategy.
                            err_text = self._read_stderr(proc)
                            self._fail_streak += 1
                            self._seek_mode = 1 - self._seek_mode
                            self._stream = None  # force a fresh resolve next time
                            self._set_status(
                                f"Clip failed: {err_text or 'ffmpeg produced no frame'}"
                            )
                            failed = True
                            stop.wait(0.5 if self._fail_streak < 3 else 6.0)
                        break
                    frame_idx += 1
                    if first_frame:
                        # ffmpeg needs a moment to open the stream and seek;
                        # measure it so the next spawn starts ahead by that much
                        # and the clip stays aligned with the song. Cap the
                        # retries so jittery startup times can't loop forever.
                        first_frame = False
                        watchdog.cancel()
                        self._fail_streak = 0
                        lag = time.monotonic() - spawned_at
                        applied = self._lag
                        self._lag = lag
                        if abs(lag - applied) > 0.35 and self._lag_attempts < 2:
                            self._lag_attempts += 1
                            respawning = True
                            break
                    if err < -0.06:
                        # Behind the song: drop this frame to catch up (a few
                        # frames at most, so the skip is imperceptible).
                        continue
                    try:
                        png = self._encode(buf, frame_w, frame_h)
                    except Exception:
                        continue
                    self._post(self._show_frame, png)

                if frame_idx == 0 and not respawning and not failed and not stop.is_set():
                    self._set_status("Clip ended")
                    stop.wait(2.0)
            finally:
                watchdog.cancel()
                self._kill(proc)
                if self._proc is proc:
                    self._proc = None

    # -- interactions (UI thread) ---------------------------------------

    def nudge(self, delta: float) -> None:
        self._offset = round(self._offset + delta, 1)
        if self._entry is not None:
            self._entry.offset = self._offset
            self._entry.synced = True  # a manual offset beats auto-detection
            track = self.player.current_track or self._track
            if track is not None:
                clips.put(self._key(track), self._entry)
        self._refresh_status()
        self._restart.set()

    def set_entry(self, entry: clips.ClipEntry) -> None:
        entry.verified = True  # a manual pick always wins over the auto search
        if entry.offset >= 1.0:
            entry.synced = True
        self._entry = entry
        self._offset = entry.offset
        self._stream = None
        self._aspect = None
        track = self.player.current_track or self._track
        if track is not None:
            clips.put(self._key(track), entry)
        self._refresh_status()
        self._restart.set()

    def open_source_picker(self) -> None:
        if self._searching:
            return
        track = self.player.current_track or self._track
        if track is None:
            return
        self._searching = True
        self._set_status("Searching YouTube…")
        query = f"{track.artists} {clips.clean_title(track.title)}"
        threading.Thread(
            target=self._search_then_pick,
            args=(query, track.title, track.artists, float(track.duration or 0)),
            name="swtui-clip-search",
            daemon=True,
        ).start()

    def _search_then_pick(self, query: str, title: str, artists: str, duration: float) -> None:
        # Ranked best-first so the picker leads with actual music videos.
        results = clips.rank(clips.search(query, limit=10), title, artists, duration)
        self._post(self._open_results, results, query)

    def _open_results(self, results: list["clips.ClipResult"], query: str) -> None:
        self._searching = False
        if not self._running:
            return
        if not results:
            self._set_status("No YouTube results")
            return
        self.app.push_screen(ClipResultsModal(results, query), self._on_result_picked)

    def _on_result_picked(self, result: "clips.ClipResult | None") -> None:
        if result is None:
            return
        self.set_entry(
            clips.ClipEntry(
                url=result.url,
                title=result.title,
                offset=self._offset,
                video_id=result.video_id,
            )
        )

    def open_url_input(self) -> None:
        current = self._entry.url if self._entry is not None else ""
        self.app.push_screen(ClipUrlModal(current), self._on_url_entered)

    def _on_url_entered(self, url: str | None) -> None:
        if not url:
            return
        video_id = clips.video_id_from_url(url)
        self.set_entry(
            clips.ClipEntry(
                url=url,
                title=f"YouTube {video_id}" if video_id else url,
                offset=self._offset,
                video_id=video_id,
            )
        )
