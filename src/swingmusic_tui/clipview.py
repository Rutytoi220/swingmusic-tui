"""In-terminal YouTube clip overlay, synced to the playing Swing Music track.

Frames are decoded by ffmpeg and drawn through the kitty graphics protocol
(Unicode placeholders), so the video appears inside the TUI. The clip is always
muted; the song's own audio keeps playing.

Sync model:  video_time = song_position + offset
where ``offset`` is the length of the intro in the YouTube video (saved per
track and adjustable live with ``[`` / ``]`` and ``{`` / ``}``).
"""

from __future__ import annotations

import io
import subprocess
import threading
import time
from typing import Callable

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

FPS = 8
FRAME_W = 512
FRAME_H = 288
FRAME_BYTES = FRAME_W * FRAME_H * 3

# Two alternating image ids keep placeholder updates flicker-free.
CLIP_IMAGE_IDS = (0xE0FF01, 0xE0FF02)


def _fmt_time(seconds: float | int) -> str:
    s = max(0, int(seconds))
    m, sec = divmod(s, 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h}:{m:02d}:{sec:02d}"
    return f"{m:02d}:{sec:02d}"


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
        background: #12141c;
        border: round #5c7cfa;
    }
    #clipres-title {
        text-style: bold;
        color: #8c52ff;
        margin-bottom: 1;
    }
    #clipres-table {
        height: auto;
        max-height: 15;
        background: #12141c;
    }
    #clipres-hint {
        color: #858ba3;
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
        background: #12141c;
        border: round #5c7cfa;
    }
    #clipurl-title {
        text-style: bold;
        color: #8c52ff;
        margin-bottom: 1;
    }
    #clipurl-hint {
        color: #858ba3;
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


class ClipModal(ModalScreen[None]):
    """Full-screen clip overlay: muted YouTube video synced to the song."""

    CSS = """
    ClipModal {
        align: center middle;
        background: rgba(6, 7, 12, 0.94);
    }
    #clip-box {
        width: 70;
        height: 24;
        padding: 0 1;
        background: #0d0f16;
        border: round #5c7cfa;
    }
    #clip-head {
        width: 1fr;
        height: 2;
        color: #8c52ff;
    }
    #clip-canvas {
        width: 64;
        height: 18;
        background: #000000;
    }
    #clip-foot {
        width: 1fr;
        height: 2;
        color: #858ba3;
    }
    """

    def __init__(self, player: AudioPlayer, write: Callable[[str], None]) -> None:
        super().__init__()
        self.player = player
        self.write = write

        self._track: Track | None = player.current_track
        self._entry: clips.ClipEntry | None = None
        self._offset: float = 0.0
        self._stream: str | None = None
        self._stream_url: str = ""
        self._stream_at: float = 0.0
        self._status: str = ""
        self._cols: int = 64
        self._rows: int = 18
        self._frame_parity: int = 0

        self._stop = threading.Event()
        self._restart = threading.Event()
        self._paused_by_overlay = False
        self._proc: subprocess.Popen[bytes] | None = None
        self._proc_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._searching = False

    # -- layout ---------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Vertical(id="clip-box"):
            yield Static("", id="clip-head")
            yield Static("", id="clip-canvas")
            yield Static("", id="clip-foot")

    def on_mount(self) -> None:
        width = max(30, self.app.size.width - 10)
        height = max(10, self.app.size.height - 8)
        cols = min(width, 76)
        rows = max(8, round(cols * 9 / 16 / 2))
        if rows > height:
            rows = height
            cols = max(30, round(rows * 2 * 16 / 9))
        self._cols, self._rows = cols, rows

        self.query_one("#clip-box", Vertical).styles.width = cols + 4
        self.query_one("#clip-box", Vertical).styles.height = rows + 6
        self.query_one("#clip-canvas", Static).styles.width = cols
        self.query_one("#clip-canvas", Static).styles.height = rows

        if self._track is not None:
            self._entry = clips.get(self._key(self._track))
            if self._entry is not None:
                self._offset = self._entry.offset

        self._update_header()
        self._update_footer()
        self.set_interval(1.0, self._update_footer)

        self._thread = threading.Thread(target=self._pump, name="swtui-clip", daemon=True)
        self._thread.start()

    @staticmethod
    def _key(track: Track) -> str:
        return track.trackhash or f"{track.artists} - {track.title}"

    # -- UI updates -----------------------------------------------------

    def _post(self, fn, *args) -> None:
        try:
            self.app.call_from_thread(fn, *args)
        except Exception:
            pass

    def _show_status(self, message: str) -> None:
        if message != self._status:
            self._status = message
            self._update_header()

    def _update_header(self) -> None:
        if self._track is not None:
            first = f"♫  [b]{self._track.title}[/]  [dim]— {self._track.artists}[/]"
        else:
            first = "[dim]Nothing playing[/]"

        parts: list[str] = []
        if self._entry is not None:
            source = self._entry.title or self._entry.url
            parts.append(f"[dim]▶ {source}[/]")
        parts.append(f"offset [#8c52ff]{clips.format_offset(self._offset)}[/]")
        if self._status:
            parts.append(f"[dim]{self._status}[/]")
        try:
            self.query_one("#clip-head", Static).update(first + "\n" + "  •  ".join(parts))
        except Exception:
            pass

    def _update_footer(self) -> None:
        pos = _fmt_time(self.player.position)
        dur = _fmt_time(self.player.duration)
        state = "⏸" if self.player.is_paused else "▶"
        try:
            self.query_one("#clip-foot", Static).update(
                f"{state} {pos} / {dur}   offset {clips.format_offset(self._offset)}\n"
                "[dim]space pause · n/p track · [ ] ±1s · { } ±10s · s source · u URL · r resync · c close[/]"
            )
        except Exception:
            pass

    # -- frames ---------------------------------------------------------

    def _show_frame(self, png: bytes) -> None:
        if self._stop.is_set():
            return
        try:
            if self.app.screen is not self:
                return
        except Exception:
            return
        self._frame_parity ^= 1
        image_id = CLIP_IMAGE_IDS[self._frame_parity]
        payload = kitty_png_payload(png, image_id, self._cols, self._rows)
        if payload:
            self.write(payload)
        try:
            self.query_one("#clip-canvas", Static).update(
                kitty_placeholder(image_id, self._cols, self._rows)
            )
        except Exception:
            pass

    @staticmethod
    def _encode(buf: bytes) -> bytes:
        from PIL import Image

        im = Image.frombytes("RGB", (FRAME_W, FRAME_H), buf)
        out = io.BytesIO()
        im.save(out, "PNG", compress_level=1)
        return out.getvalue()

    def _spawn(self, stream: str, start: float) -> subprocess.Popen[bytes]:
        scale = (
            f"fps={FPS},scale={FRAME_W}:{FRAME_H}:force_original_aspect_ratio=decrease,"
            f"pad={FRAME_W}:{FRAME_H}:(ow-iw)/2:(oh-ih)/2"
        )
        cmd = [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{max(0.0, start):.3f}",
            "-i",
            stream,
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
            stderr=subprocess.DEVNULL,
        )

    def _terminate(self) -> None:
        with self._proc_lock:
            proc, self._proc = self._proc, None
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

    # -- lookup ---------------------------------------------------------

    def _lookup(self, track: Track) -> clips.ClipEntry | None:
        key = self._key(track)
        entry = clips.get(key)
        if entry is not None:
            return entry
        results = clips.search(f"{track.artists} {track.title}")
        if not results:
            return None
        best = results[0]
        entry = clips.ClipEntry(
            url=best.url,
            title=best.title,
            offset=0.0,
            video_id=best.video_id,
        )
        clips.put(key, entry)
        return entry

    # -- playback pump --------------------------------------------------

    def _pump(self) -> None:
        while not self._stop.is_set():
            self._restart.clear()

            if self._paused_by_overlay:
                self._stop.wait(0.2)
                continue

            track = self.player.current_track
            if track is None:
                self._post(self._show_status, "Nothing playing")
                self._stop.wait(0.4)
                continue

            if not (self.player.is_playing or self.player.is_paused):
                self._post(self._show_status, "Song stopped — press space to play")
                self._stop.wait(0.3)
                continue

            if self.player.is_paused:
                self._post(self._show_status, "Paused")
                self._stop.wait(0.3)
                continue

            if self._track is None or track.trackhash != self._track.trackhash:
                self._track = track
                self._entry = None
                self._offset = 0.0
                self._stream = None
                self._post(self._update_header)

            if self._entry is None:
                self._post(self._show_status, "Searching YouTube…")
                entry = self._lookup(track)
                if self._entry is None:
                    self._entry = entry
                if self._entry is None:
                    self._post(self._show_status, "No clip found — s: search, u: paste a URL")
                    self._stop.wait(2.0)
                    continue
                self._offset = self._entry.offset
                self._post(self._update_header)

            self._post(self._show_status, "Buffering…")
            if (
                self._stream is None
                or self._stream_url != self._entry.url
                or time.monotonic() - self._stream_at > 600
            ):
                try:
                    self._stream = clips.resolve_stream(self._entry.url)
                    self._stream_url = self._entry.url
                    self._stream_at = time.monotonic()
                except Exception as exc:
                    self._stream = None
                    self._post(self._show_status, f"Clip unavailable: {exc}")
                    self._stop.wait(4.0)
                    continue
            stream = self._stream

            if self._restart.is_set() or self._stop.is_set():
                continue

            start = max(0.0, self.player.position + self._offset)
            try:
                proc = self._spawn(stream, start)
            except Exception as exc:
                self._post(self._show_status, f"ffmpeg failed: {exc}")
                self._stop.wait(2.0)
                continue
            with self._proc_lock:
                self._proc = proc

            self._post(self._show_status, "Playing")
            frame_idx = 0
            started = time.monotonic()
            try:
                assert proc.stdout is not None
                while not self._stop.is_set():
                    if self._paused_by_overlay or self._restart.is_set():
                        break
                    if not (self.player.is_playing and not self.player.is_paused):
                        break
                    if self.player.current_track is not self._track:
                        break

                    # Periodically correct drift against the song clock (seeks,
                    # pauses and small clock differences).
                    if frame_idx % 8 == 0:
                        expected = start + frame_idx / FPS
                        target = self.player.position + self._offset
                        if abs(expected - target) > 2.5:
                            break

                    # Pace frames against the wall clock so video plays at 1x
                    # instead of ffmpeg decoding the whole pipe as fast as it can.
                    wait = frame_idx / FPS - (time.monotonic() - started)
                    if wait > 0:
                        time.sleep(min(wait, 0.05))
                        continue

                    buf = proc.stdout.read(FRAME_BYTES)
                    if not buf or len(buf) < FRAME_BYTES:
                        break
                    try:
                        png = self._encode(buf)
                    except Exception:
                        frame_idx += 1
                        continue
                    self._post(self._show_frame, png)
                    frame_idx += 1
            finally:
                self._terminate()

            if frame_idx == 0:
                self._post(self._show_status, "Clip ended")
                self._stop.wait(2.0)
            elif self.player.current_track is self._track and self.player.is_playing:
                self._stop.wait(0.2)

    # -- interactions ---------------------------------------------------

    def action_close(self) -> None:
        self.dismiss(None)

    def on_screen_suspend(self, event: events.ScreenSuspend) -> None:
        self._paused_by_overlay = True

    def on_screen_resume(self, event: events.ScreenResume) -> None:
        self._paused_by_overlay = False
        self._restart.set()

    def on_unmount(self) -> None:
        self._stop.set()
        self._terminate()
        for image_id in CLIP_IMAGE_IDS:
            try:
                self.write(kitty_delete_payload(image_id))
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=1.0)

    def on_key(self, event: events.Key) -> None:
        key = event.key
        if key in ("c", "escape", "q"):
            event.stop()
            self.action_close()
            return
        if key == "space":
            event.stop()
            self.player.toggle_pause()
            return
        if key == "n":
            event.stop()
            self.player.next_track()
            return
        if key == "p":
            event.stop()
            self.player.prev_track()
            return
        if key in ("left_square_bracket", "["):
            event.stop()
            self._nudge(-1.0)
            return
        if key in ("right_square_bracket", "]"):
            event.stop()
            self._nudge(1.0)
            return
        if key in ("left_curly_bracket", "{"):
            event.stop()
            self._nudge(-10.0)
            return
        if key in ("right_curly_bracket", "}"):
            event.stop()
            self._nudge(10.0)
            return
        if key == "s":
            event.stop()
            self._start_search_picker()
            return
        if key == "u":
            event.stop()
            self._open_url_input()
            return
        if key == "r":
            event.stop()
            self._update_header()
            self._update_footer()
            self._restart.set()
            self._show_status("Resynced")
            return

    def _nudge(self, delta: float) -> None:
        self._offset = round(self._offset + delta, 1)
        if self._entry is not None:
            self._entry.offset = self._offset
            track = self.player.current_track or self._track
            if track is not None:
                clips.put(self._key(track), self._entry)
        self._update_header()
        self._update_footer()
        self._restart.set()

    def _start_search_picker(self) -> None:
        if self._searching:
            return
        self._searching = True
        self._show_status("Searching YouTube…")
        threading.Thread(target=self._search_then_pick, name="swtui-clip-search", daemon=True).start()

    def _search_then_pick(self) -> None:
        track = self.player.current_track or self._track
        if track is None:
            self._searching = False
            return
        query = f"{track.artists} {track.title}"
        results = clips.search(query)
        self._post(self._open_results, results, query)

    def _open_results(self, results: list["clips.ClipResult"], query: str) -> None:
        self._searching = False
        if not results:
            self._show_status("No YouTube results")
            return
        self.app.push_screen(ClipResultsModal(results, query), self._on_result_picked)

    def _on_result_picked(self, result: "clips.ClipResult | None") -> None:
        if result is None:
            return
        self._stream = None
        track = self.player.current_track or self._track
        entry = clips.ClipEntry(
            url=result.url,
            title=result.title,
            offset=self._offset,
            video_id=result.video_id,
        )
        self._entry = entry
        if track is not None:
            clips.put(self._key(track), entry)
        self._update_header()
        self._show_status("Source changed")
        self._restart.set()

    def _open_url_input(self) -> None:
        current = self._entry.url if self._entry is not None else ""
        self.app.push_screen(ClipUrlModal(current), self._on_url_entered)

    def _on_url_entered(self, url: str | None) -> None:
        if not url:
            return
        self._stream = None
        track = self.player.current_track or self._track
        video_id = clips.video_id_from_url(url)
        entry = clips.ClipEntry(
            url=url,
            title=f"YouTube {video_id}" if video_id else url,
            offset=self._offset,
            video_id=video_id,
        )
        self._entry = entry
        if track is not None:
            clips.put(self._key(track), entry)
        self._update_header()
        self._show_status("Custom URL")
        self._restart.set()
