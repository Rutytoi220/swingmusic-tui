"""Textual TUI application for Swing Music."""

from __future__ import annotations

import datetime
import io
import os
import time
import zlib
from dataclasses import asdict
from typing import Any

from rich.text import Text
from textual import events, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.coordinate import Coordinate
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Input, Label, ListItem, ListView, Static

from .api import (
    SORT_LABELS,
    SORT_MODES,
    Album,
    Artist,
    ArtistPage,
    Folder,
    Playlist,
    SwingMusicAPI,
    TopSearchResult,
    Track,
    extract_local_cover_bytes,
    group_local_albums,
    local_album_tracks,
    resolve_local_path,
    scan_local_tracks,
    sort_tracks,
)
from .clipview import CLIP_IMAGE_IDS, ClipCoverRenderer
from .clips import available as clips_available
from .theme import C, PALETTES, THEME_NAMES, css_variables as theme_css_variables, label as theme_label, set_theme
from .config import AppConfig, load_library_cache, parse_server_urls, save_library_cache
from .graphics import (
    KITTY_PLACEHOLDER_CELL,
    kitty_delete_payload,
    kitty_graphics_enabled,
    kitty_image_payload,
    kitty_placeholder,
)
from .mpris import MPRISService
from .player import AudioPlayer
from . import scrobble as scrobble_mod
from .subsonic import NavidromeBridge, SubsonicClient


def fmt_time(seconds: float | int) -> str:
    s = max(0, int(seconds))
    m, sec = divmod(s, 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h}:{m:02d}:{sec:02d}"
    return f"{m:02d}:{sec:02d}"


def fmt_year(ts: int) -> str:
    if not ts or ts <= 0:
        return ""
    if 1000 <= ts <= 2999:
        return str(ts)
    try:
        return str(datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).year)
    except Exception:
        return ""


def fmt_total_duration(seconds: int) -> str:
    s = max(0, int(seconds))
    m = s // 60
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h}h {m:02d}m"
    return f"{m}m"


def render_cover_art(img_bytes: bytes, cols: int = 16, rows: int = 8) -> Text:
    """Render an image as crisp truecolor half-block pixels (works in any terminal)."""
    if not img_bytes:
        return Text("")
    try:
        from PIL import Image

        im = Image.open(io.BytesIO(img_bytes)).convert("RGB")
        # Center-crop to square so portrait/landscape artist photos don't stretch
        w, h = im.size
        side = min(w, h)
        left = (w - side) // 2
        top = (h - side) // 2
        im = im.crop((left, top, left + side, top + side))
        im = im.resize((cols, rows * 2), Image.Resampling.LANCZOS)
        px = im.load()
        out = Text()
        for y in range(0, rows * 2, 2):
            for x in range(cols):
                r1, g1, b1 = px[x, y]
                r2, g2, b2 = px[x, y + 1]
                out.append("▀", style=f"rgb({r1},{g1},{b1}) on rgb({r2},{g2},{b2})")
            if y + 2 < rows * 2:
                out.append("\n")
        return out
    except Exception:
        return Text("")


def make_progress_bar(pos: float, dur: float, width: int = 28) -> str:
    if dur <= 0:
        return "─" * width
    ratio = max(0.0, min(1.0, pos / dur))
    filled = int(round(ratio * width))
    if filled >= width:
        return "━" * width
    return "━" * filled + "●" + "─" * max(0, width - filled - 1)


NAV_ITEMS: list[tuple[str, str]] = [
    ("home", "󰋜 Home"),
    ("favorites", "󰋑 Favorites"),
    ("albums", "󰀥 Albums"),
    ("artists", "󰠃 Artists"),
    ("playlists", "󰲸 Playlists"),
    ("queue", "󰎈 Queue"),
]


class LoginModal(ModalScreen[tuple[str, str, str] | None]):
    """Modal dialog to connect & authenticate with a Swing Music server."""

    CSS = """
    LoginModal {
        align: center middle;
        background: rgba(8, 9, 14, 0.80);
    }
    #login-box {
        width: 58;
        height: auto;
        padding: 1 2;
        background: $sw-panel;
        border: round $sw-blue;
    }
    #login-title {
        text-style: bold;
        color: $sw-fg;
        margin-bottom: 1;
    }
    .login-label {
        color: $sw-muted;
        margin-top: 1;
    }
    #login-error {
        color: $sw-pink;
        margin-top: 1;
        height: auto;
    }
    #login-buttons {
        margin-top: 1;
        height: 3;
        align-horizontal: right;
    }
    #login-buttons Button {
        margin-left: 1;
    }
    """

    def __init__(self, server_url: str = "", username: str = "", error_msg: str = "") -> None:
        super().__init__()
        self._server_url = server_url
        self._username = username
        self._error_msg = error_msg

    def compose(self) -> ComposeResult:
        with Vertical(id="login-box"):
            yield Static("♫  Connect to Swing Music", id="login-title")
            yield Label("Server URL(s) — comma-separated for failover", classes="login-label")
            yield Input(value=self._server_url, placeholder="http://192.0.2.10:4534, http://music.example.com:4534", id="server-input")
            yield Label("Username", classes="login-label")
            yield Input(value=self._username, placeholder="admin", id="user-input")
            yield Label("Password", classes="login-label")
            yield Input(password=True, placeholder="••••••••", id="pass-input")
            yield Static(self._error_msg, id="login-error")
            with Horizontal(id="login-buttons"):
                yield Button("Cancel", variant="default", id="btn-cancel")
                yield Button("Connect", variant="primary", id="btn-connect")

    def on_mount(self) -> None:
        if not self._server_url:
            self.query_one("#server-input", Input).focus()
        elif not self._username:
            self.query_one("#user-input", Input).focus()
        else:
            self.query_one("#pass-input", Input).focus()

    def _submit(self) -> None:
        raw_url = self.query_one("#server-input", Input).value.strip()
        user = self.query_one("#user-input", Input).value.strip()
        pw = self.query_one("#pass-input", Input).value
        urls = parse_server_urls(raw_url)
        if not urls:
            self.query_one("#login-error", Static).update("Please enter at least one server URL.")
            return
        self.dismiss((", ".join(urls), user, pw))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "btn-connect":
            self._submit()
        else:
            self.dismiss(None)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "server-input":
            self.query_one("#user-input", Input).focus()
        elif event.input.id == "user-input":
            self.query_one("#pass-input", Input).focus()
        else:
            self._submit()

    def on_key(self, event: events.Key) -> None:
        if event.key == "escape":
            self.dismiss(None)


class SortModal(ModalScreen[str | None]):
    """HJKL-navigable modal to pick sort order."""

    CSS = """
    SortModal {
        align: center middle;
        background: rgba(8, 9, 14, 0.75);
    }
    #sort-box {
        width: 40;
        height: auto;
        padding: 1 2;
        background: $sw-panel;
        border: round $sw-accent;
    }
    #sort-title {
        text-style: bold;
        color: $sw-fg;
        margin-bottom: 1;
    }
    #sort-list {
        height: auto;
        max-height: 14;
        background: $sw-panel;
    }
    #sort-hint {
        color: $sw-muted;
        margin-top: 1;
    }
    """

    def __init__(self, current_mode: str) -> None:
        super().__init__()
        self._current_mode = current_mode
        self._pending_g_time: float = 0.0

    def compose(self) -> ComposeResult:
        with Vertical(id="sort-box"):
            yield Static("⇅  Sort Tracks", id="sort-title")
            items = []
            for key, label in SORT_MODES:
                prefix = "● " if key == self._current_mode else "  "
                items.append(ListItem(Label(f"{prefix}{label}"), id=f"sort-{key}"))
            yield ListView(*items, id="sort-list")
            yield Static("j/k: Move   Enter/l: Apply   Esc/q: Close", id="sort-hint")

    def on_mount(self) -> None:
        lv = self.query_one("#sort-list", ListView)
        lv.focus()
        for idx, (key, _) in enumerate(SORT_MODES):
            if key == self._current_mode:
                lv.index = idx
                break

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        if event.item.id and event.item.id.startswith("sort-"):
            self.dismiss(event.item.id[5:])

    def on_key(self, event: events.Key) -> None:
        lv = self.query_one("#sort-list", ListView)
        now = time.monotonic()
        if event.key == "g":
            event.stop()
            if now - self._pending_g_time <= 0.7:
                self._pending_g_time = 0.0
                if len(lv.children) > 0:
                    lv.index = 0
            else:
                self._pending_g_time = now
            return
        self._pending_g_time = 0.0

        if event.key in ("escape", "q", "h"):
            event.stop()
            self.dismiss(None)
        elif event.key == "j":
            event.stop()
            lv.action_cursor_down()
        elif event.key == "k":
            event.stop()
            lv.action_cursor_up()
        elif event.key == "G":
            event.stop()
            if len(lv.children) > 0:
                lv.index = len(lv.children) - 1
        elif event.key in ("D", "ctrl+d"):
            event.stop()
            if len(lv.children) > 0:
                cur = lv.index or 0
                lv.index = min(len(lv.children) - 1, cur + max(1, len(lv.children) // 2))
        elif event.key in ("U", "ctrl+u"):
            event.stop()
            if len(lv.children) > 0:
                cur = lv.index or 0
                lv.index = max(0, cur - max(1, len(lv.children) // 2))
        elif event.key == "l":
            event.stop()
            lv.action_select_cursor()


class PlaylistPickerModal(ModalScreen[tuple[str, str] | None]):
    """HJKL-navigable modal to add a track to an existing or new playlist."""

    CSS = """
    PlaylistPickerModal {
        align: center middle;
        background: rgba(8, 9, 14, 0.75);
    }
    #pl-box {
        width: 50;
        max-width: 92%;
        height: auto;
        padding: 1 2;
        background: $sw-panel;
        border: round $sw-accent;
    }
    #pl-title {
        text-style: bold;
        color: $sw-fg;
        margin-bottom: 1;
    }
    #pl-list {
        height: auto;
        max-height: 14;
        background: $sw-panel;
    }
    #pl-new-input {
        display: none;
        margin-top: 1;
        background: $sw-panel;
        border: tall $sw-accent;
    }
    #pl-new-input.visible {
        display: block;
    }
    #pl-hint {
        color: $sw-muted;
        margin-top: 1;
    }
    """

    def __init__(self, track_title: str, playlists: list[Playlist]) -> None:
        super().__init__()
        self._track_title = track_title
        self._playlists = playlists
        self._pending_g_time: float = 0.0

    def compose(self) -> ComposeResult:
        with Vertical(id="pl-box"):
            title = self._track_title if len(self._track_title) <= 36 else self._track_title[:35] + "…"
            yield Static(f"＋  Add to Playlist — {title}", id="pl-title")
            items = [ListItem(Label("＋  New playlist…"), id="pl-new")]
            for pl in self._playlists:
                items.append(ListItem(Label(f"≡  {pl.name}  ({pl.count})"), id=f"pl-{pl.id}"))
            yield ListView(*items, id="pl-list")
            yield Input(placeholder="New playlist name… (Enter to create, Esc to cancel)", id="pl-new-input")
            yield Static("j/k: Move   Enter/l: Add   Esc/q: Close", id="pl-hint")

    def on_mount(self) -> None:
        lv = self.query_one("#pl-list", ListView)
        lv.focus()
        if self._playlists:
            lv.index = 1

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        if not event.item.id:
            return
        if event.item.id == "pl-new":
            inp = self.query_one("#pl-new-input", Input)
            inp.add_class("visible")
            inp.focus()
            return
        if event.item.id.startswith("pl-"):
            pid = event.item.id[3:]
            name = next((p.name for p in self._playlists if p.id == pid), pid)
            self.dismiss((pid, name))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "pl-new-input":
            name = event.value.strip()
            if name:
                self.dismiss(("__new__", name))
            else:
                event.input.remove_class("visible")
                self.query_one("#pl-list", ListView).focus()

    def on_key(self, event: events.Key) -> None:
        inp = self.query_one("#pl-new-input", Input)
        if inp.has_focus:
            if event.key == "escape":
                event.stop()
                inp.value = ""
                inp.remove_class("visible")
                self.query_one("#pl-list", ListView).focus()
            return

        lv = self.query_one("#pl-list", ListView)
        now = time.monotonic()
        if event.key == "g":
            event.stop()
            if now - self._pending_g_time <= 0.7:
                self._pending_g_time = 0.0
                if len(lv.children) > 0:
                    lv.index = 0
            else:
                self._pending_g_time = now
            return
        self._pending_g_time = 0.0

        if event.key in ("escape", "q", "h"):
            event.stop()
            self.dismiss(None)
        elif event.key == "j":
            event.stop()
            lv.action_cursor_down()
        elif event.key == "k":
            event.stop()
            lv.action_cursor_up()
        elif event.key == "G":
            event.stop()
            if len(lv.children) > 0:
                lv.index = len(lv.children) - 1
        elif event.key in ("D", "ctrl+d"):
            event.stop()
            if len(lv.children) > 0:
                cur = lv.index or 0
                lv.index = min(len(lv.children) - 1, cur + max(1, len(lv.children) // 2))
        elif event.key in ("U", "ctrl+u"):
            event.stop()
            if len(lv.children) > 0:
                cur = lv.index or 0
                lv.index = max(0, cur - max(1, len(lv.children) // 2))
        elif event.key == "l":
            event.stop()
            lv.action_select_cursor()


REPEAT_MODES = [("off", "Off"), ("all", "All"), ("one", "One")]
TOGGLE_MODES = [("off", "Off"), ("on", "On")]


class SettingsModal(ModalScreen[None]):
    """Settings screen: each row is a switcher you can cycle in place."""

    CSS = """
    SettingsModal {
        align: center middle;
        background: rgba(8, 9, 14, 0.75);
    }
    #settings-box {
        width: 60;
        height: auto;
        padding: 1 2;
        background: $sw-panel;
        border: round $sw-accent;
    }
    #settings-title {
        text-style: bold;
        color: $sw-fg;
        margin-bottom: 1;
    }
    #settings-table {
        height: auto;
        max-height: 16;
        background: $sw-panel;
        color: $sw-muted;
    }
    #settings-table > .datatable--cursor {
        background: $sw-sel;
        color: $sw-fg-bright;
        text-style: bold;
    }
    #settings-hint {
        color: $sw-muted;
        margin-top: 1;
    }
    """

    ROWS = [
        ("theme", "Theme"),
        ("shuffle", "Shuffle"),
        ("repeat", "Repeat"),
        ("volume", "Volume"),
    ]

    def __init__(self, app) -> None:
        super().__init__()
        self.music_app = app

    # -- values ---------------------------------------------------------

    def _choices(self, key: str) -> list[str]:
        if key == "theme":
            return list(THEME_NAMES)
        if key == "shuffle":
            return [k for k, _ in TOGGLE_MODES]
        if key == "repeat":
            return [k for k, _ in REPEAT_MODES]
        if key == "volume":
            return [str(v) for v in range(0, 101, 5)]
        return []

    def _value(self, key: str) -> str:
        return self.music_app.setting_value(key)

    def _value_text(self, key: str) -> str:
        value = self._value(key)
        if key == "theme":
            shown = theme_label(value)
        elif key == "shuffle":
            shown = dict(TOGGLE_MODES).get(value, value.title())
        elif key == "repeat":
            shown = dict(REPEAT_MODES).get(value, value.title())
        elif key == "volume":
            shown = f"{value}%"
        else:
            shown = value
        return f"‹ {shown} ›"

    # -- compose --------------------------------------------------------

    def compose(self) -> ComposeResult:
        with Vertical(id="settings-box"):
            yield Static("⚙  Settings", id="settings-title")
            yield DataTable(id="settings-table", cursor_type="row", show_header=False)
            yield Static(
                "j/k: Move   h/l or Enter: Change   Esc/q: Close", id="settings-hint"
            )

    def on_mount(self) -> None:
        table = self.query_one("#settings-table", DataTable)
        table.add_column("setting", key="setting")
        table.add_column("value", key="value")
        for key, label in self.ROWS:
            table.add_row(label, self._value_text(key), key=key)
        table.focus()
        table.move_cursor(row=0, animate=False)

    # -- interaction ----------------------------------------------------

    def _cycle(self, delta: int) -> None:
        table = self.query_one("#settings-table", DataTable)
        row = table.cursor_row
        if not (0 <= row < len(self.ROWS)):
            return
        key = self.ROWS[row][0]
        choices = self._choices(key)
        if not choices:
            return
        current = self._value(key)
        try:
            index = choices.index(current)
        except ValueError:
            index = 0
        new_value = choices[(index + delta) % len(choices)]
        self.music_app.apply_setting(key, new_value)
        table.update_cell_at(Coordinate(row, 1), self._value_text(key))

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        self._cycle(1)

    def on_key(self, event: events.Key) -> None:
        table = self.query_one("#settings-table", DataTable)
        key = event.key
        if key in ("escape", "q", "ctrl+l"):
            event.stop()
            self.dismiss(None)
        elif key in ("j", "down"):
            event.stop()
            table.action_cursor_down()
        elif key in ("k", "up"):
            event.stop()
            table.action_cursor_up()
        elif key in ("l", "right", "enter", "space"):
            event.stop()
            self._cycle(1)
        elif key in ("h", "left"):
            event.stop()
            self._cycle(-1)


class HelpModal(ModalScreen[None]):
    """Quick keyboard reference modal."""

    CSS = """
    HelpModal {
        align: center middle;
        background: rgba(8, 9, 14, 0.78);
    }
    #help-box {
        width: 72;
        max-width: 94%;
        height: auto;
        max-height: 90%;
        padding: 1 2;
        background: $sw-panel;
        border: round $sw-blue;
    }
    #help-scroll {
        height: auto;
        max-height: 100%;
        background: $sw-panel;
    }
    #help-text {
        color: $sw-fg;
    }
    #help-footer {
        color: $sw-muted;
        margin-top: 1;
    }
    """

    HELP_BODY = (
        f"[b {C.accent}]♫  Swing Music TUI — Keybindings[/]\n\n"
        "[b]Navigation (Neovim)[/]\n"
        "  j / k              Move cursor down / up\n"
        "  D / U  or  ^d / ^u Half-page down / up\n"
        "  ^f / ^b            Full-page down / up\n"
        "  ^e / ^y            Scroll viewport down / up 1 line\n"
        "  gg / G             Jump to top / bottom\n"
        "  H / M              Jump to top / middle of visible screen\n"
        "  h / l              Go back (or sidebar) / Open or Play\n"
        "  ^h / ^w w          Switch Sidebar ↔ Track list (also Tab)\n"
        "  ^l                 Toggle lyrics for the current track\n"
        "  c  (or ^⇧c)        YouTube clip synced to the playing track (kitty)\n"
        "  ^o / Backspace     Jump back in navigation history\n"
        "  Enter              Open album/artist/playlist or Play track\n"
        "  1 – 6              Home / Favorites / Albums / Artists / Playlists / Queue\n\n"
        "[b]Sorting & Search[/]\n"
        "  s / S              Open Sort Picker / Flip sort direction\n"
        "  v / V              Switch Artist tabs (Songs / Albums / Singles)\n"
        "  /  (Esc to clear)  Search current view (tracks, albums, artists, playlists)\n\n"
        "[b]Playback & Library[/]\n"
        "  Space              Play / Pause\n"
        "  P                  Push queue to Navidrome (Subsonic bridge)\n"
        "  Ctrl+p             Pull play queue from Navidrome\n"
        "  n / p              Next / Previous track\n"
        "  [ / ]              Seek -10s / +10s\n"
        "  - / +              Volume -5% / +5%\n"
        "  a / A              Add to Queue / Add to Playlist\n"
        "  d                  Download track to ~/Music (or show local path)\n"
        "  f                  Toggle Favorite (♥)\n"
        "  b / R              Go to Album / Go to Artist (selected or playing track)\n"
        "  z / r              Toggle Shuffle / Cycle Repeat (off → all → one)\n"
        "  L / q              Server Login / Quit\n\n"
        "[b]Clip overlay[/]\n"
        "  c  (or Ctrl+Shift+C)  Show the YouTube clip in the now-playing cover\n"
        "  , / .  { / }          Nudge clip offset by ±0.1s / ±1s (saved per track)\n"
        "  u / C                 Paste a YouTube URL / pick another search result\n"
        "  i                     Settings (theme, shuffle, repeat, volume)\n"
    )

    def __init__(self) -> None:
        super().__init__()
        self._pending_g_time: float = 0.0

    def compose(self) -> ComposeResult:
        with Vertical(id="help-box"):
            with VerticalScroll(id="help-scroll"):
                yield Static(self.HELP_BODY, id="help-text")
            yield Static("j/k, D/U, gg/G: Scroll   Esc / q / ?: Close", id="help-footer")

    def on_key(self, event: events.Key) -> None:
        sc = self.query_one("#help-scroll", VerticalScroll)
        now = time.monotonic()
        if event.key == "g":
            event.stop()
            if now - self._pending_g_time <= 0.7:
                self._pending_g_time = 0.0
                sc.scroll_home(animate=False)
            else:
                self._pending_g_time = now
            return
        self._pending_g_time = 0.0

        if event.key in ("escape", "q", "question_mark", "?"):
            event.stop()
            self.dismiss(None)
        elif event.key == "j":
            event.stop()
            sc.scroll_down(animate=False)
        elif event.key == "k":
            event.stop()
            sc.scroll_up(animate=False)
        elif event.key == "G":
            event.stop()
            sc.scroll_end(animate=False)
        elif event.key in ("D", "ctrl+d"):
            event.stop()
            sc.scroll_relative(y=max(1, sc.size.height // 2), animate=False)
        elif event.key in ("U", "ctrl+u"):
            event.stop()
            sc.scroll_relative(y=-max(1, sc.size.height // 2), animate=False)
        elif event.key == "ctrl+f":
            event.stop()
            sc.scroll_page_down(animate=False)
        elif event.key == "ctrl+b":
            event.stop()
            sc.scroll_page_up(animate=False)


class LyricsModal(ModalScreen[None]):
    """Lyrics for the current track, opened/closed with Ctrl+L."""

    CSS = """
    LyricsModal {
        align: center middle;
        background: rgba(8, 9, 14, 0.86);
    }
    #lyrics-box {
        width: 86;
        max-width: 96%;
        height: 88%;
        padding: 1 2;
        background: $sw-panel2;
        border: round $sw-blue;
    }
    #lyrics-head {
        color: $sw-accent;
        text-style: bold;
    }
    #lyrics-meta {
        color: $sw-muted;
    }
    #lyrics-scroll {
        height: 1fr;
        margin-top: 1;
        background: $sw-panel2;
    }
    #lyrics-body {
        color: $sw-fg;
        width: 1fr;
    }
    #lyrics-hint {
        color: $sw-dim;
        margin-top: 1;
    }
    """

    def __init__(self, api: SwingMusicAPI, track: Track, player: AudioPlayer) -> None:
        super().__init__()
        self.api = api
        self.track = track
        self.player = player
        self._lines: list[tuple[int, str]] = []
        self._synced = False
        self._current = -1
        self._timer = None

    def compose(self) -> ComposeResult:
        with Vertical(id="lyrics-box"):
            yield Static(f"♫  {self.track.title}  [dim]— {self.track.artists}[/]", id="lyrics-head")
            yield Static("Loading lyrics…", id="lyrics-meta")
            with VerticalScroll(id="lyrics-scroll"):
                yield Static("", id="lyrics-body")
            yield Static("Ctrl+L / Esc: close   j/k: scroll   g / G: top / bottom", id="lyrics-hint")

    def on_mount(self) -> None:
        self.query_one("#lyrics-scroll", VerticalScroll).focus()
        self._load_lyrics()

    def on_unmount(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None

    @work(thread=True)
    def _load_lyrics(self) -> None:
        try:
            synced, lines = self.api.get_lyrics(self.track)
        except Exception as exc:
            self.app.call_from_thread(self._show_lyrics, False, [], str(exc))
            return
        self.app.call_from_thread(self._show_lyrics, synced, lines, "")

    def _show_lyrics(self, synced: bool, lines: list[tuple[int, str]], error: str) -> None:
        meta = self.query_one("#lyrics-meta", Static)
        body = self.query_one("#lyrics-body", Static)
        self._synced = synced
        self._lines = [(ts, txt.strip()) for ts, txt in lines]
        if not any(txt for _, txt in self._lines):
            meta.update("")
            if error:
                body.update(f"[{C.pink}]Could not load lyrics: {error}[/]")
            else:
                body.update("[dim]No lyrics found for this track.[/]")
            return
        meta.update("Synced lyrics • follows playback" if synced else "Plain lyrics")
        self._draw(force=True)
        if synced:
            self._timer = self.set_interval(0.5, self._draw)

    def _draw(self, force: bool = False) -> None:
        if not self._lines:
            return
        pos_ms = int(max(0.0, self.player.position) * 1000)
        current = -1
        if self._synced:
            for i, (ts, _) in enumerate(self._lines):
                if ts <= pos_ms:
                    current = i
                else:
                    break
        changed = current != self._current
        if not force and not changed:
            return
        self._current = current

        text = Text()
        for i, (_, line) in enumerate(self._lines):
            if self._synced and i == current:
                text.append((line or "♪") + "\n", style=f"bold {C.accent}")
            elif self._synced:
                text.append((line or " ") + "\n", style=f"{C.text_soft}")
            else:
                text.append((line or " ") + "\n", style=f"{C.fg}")
        self.query_one("#lyrics-body", Static).update(text)

        if self._synced and changed and current >= 0:
            sc = self.query_one("#lyrics-scroll", VerticalScroll)
            sc.scroll_to(y=max(0, current - sc.size.height // 3), animate=False)

    def _close(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        self.dismiss(None)

    def on_key(self, event: events.Key) -> None:
        if event.key in ("ctrl+l", "escape", "q"):
            event.stop()
            self._close()
            return
        sc = self.query_one("#lyrics-scroll", VerticalScroll)
        if event.key == "j":
            event.stop()
            sc.scroll_down(animate=False)
        elif event.key == "k":
            event.stop()
            sc.scroll_up(animate=False)
        elif event.key == "G":
            event.stop()
            sc.scroll_end(animate=False)
        elif event.key == "g":
            event.stop()
            sc.scroll_home(animate=False)
        elif event.key in ("D", "ctrl+d"):
            event.stop()
            sc.scroll_relative(y=max(1, sc.size.height // 2), animate=False)
        elif event.key in ("U", "ctrl+u"):
            event.stop()
            sc.scroll_relative(y=-max(1, sc.size.height // 2), animate=False)
        elif event.key == "ctrl+f":
            event.stop()
            sc.scroll_page_down(animate=False)
        elif event.key == "ctrl+b":
            event.stop()
            sc.scroll_page_up(animate=False)


class SwingMusicApp(App):
    """Swing Music TUI styled after the Swing Music web client with HJKL controls."""

    TITLE = "Swing Music"
    CSS = """
    Screen {
        background: ansi_default;
        color: $sw-fg;
    }

    #body {
        height: 1fr;
        background: transparent;
    }

    #sidebar {
        width: 17;
        background: transparent;
        border-right: solid $sw-border;
        padding: 1 0;
    }

    #nav-list {
        background: transparent;
        border: none;
        height: 1fr;
    }

    #nav-list > ListItem {
        padding: 0 1;
        height: 2;
        content-align: left middle;
        color: $sw-muted;
        background: transparent;
    }

    #nav-list > ListItem.--highlight {
        background: $sw-sel;
        color: $sw-fg;
        text-style: bold;
    }

    #nav-list:focus > ListItem.--highlight {
        background: $sw-blue;
        color: $sw-fg-bright;
        text-style: bold;
    }

    #server-badge {
        padding: 1 1 0 1;
        color: $sw-dim;
        height: auto;
        background: transparent;
    }

    #main-pane {
        width: 1fr;
        background: transparent;
    }

    #top-bar {
        height: 3;
        background: transparent;
        border-bottom: solid $sw-border;
        padding: 0 2;
        align-vertical: middle;
    }

    #view-title {
        width: 1fr;
        color: $sw-fg;
        text-style: bold;
        content-align: left middle;
        background: transparent;
    }

    #sort-badge {
        width: auto;
        color: $sw-accent-soft;
        background: transparent;
        border: round $sw-accent-border;
        padding: 0 1;
        content-align: right middle;
    }

    #search-bar {
        display: none;
        height: 3;
        margin: 0 1;
        background: transparent;
        border: round $sw-blue;
    }

    #search-bar.visible {
        display: block;
    }

    #best-match-header {
        display: none;
        height: 6;
        padding: 0 1;
        margin: 0 1;
        background: transparent;
        border: round $sw-border;
    }

    #best-match-header.visible {
        display: block;
    }

    #best-match-header.--selected {
        border: round $sw-blue;
        background: $sw-sel;
    }

    #artist-header {
        display: none;
        height: 10;
        padding: 1 2 0 2;
        background: transparent;
        border-bottom: solid $sw-border;
    }

    #artist-header.visible {
        display: block;
    }

    #album-header {
        display: none;
        height: 10;
        padding: 1 2 0 2;
        background: transparent;
        border-bottom: solid $sw-border;
    }

    #album-header.visible {
        display: block;
    }

    #album-header-row {
        height: 8;
        background: transparent;
    }

    #album-detail-cover {
        width: 18;
        height: 8;
        padding: 0 2 0 0;
        background: transparent;
    }

    #album-detail-meta {
        width: 1fr;
        height: 8;
        background: transparent;
    }

    #album-detail-title {
        color: $sw-fg-bright;
        text-style: bold;
        height: 1;
        margin-top: 1;
        background: transparent;
    }

    #album-detail-artist {
        color: $sw-accent-soft;
        height: 1;
        margin-top: 1;
        background: transparent;
    }

    #album-detail-stats {
        color: $sw-muted;
        height: 1;
        margin-top: 1;
        background: transparent;
    }

    #album-detail-hint {
        color: $sw-dim;
        height: 1;
        margin-top: 1;
        background: transparent;
    }

    #album-grid {
        display: none;
        width: 1fr;
        height: 1fr;
        padding: 1 1 0 2;
        background: transparent;
    }

    #album-grid.visible {
        display: block;
    }

    .album-grid-row {
        height: auto;
        width: 100%;
        background: transparent;
    }

    .album-card {
        height: auto;
        padding: 0 1;
        margin: 0 1 1 0;
        background: transparent;
        border: round $sw-border;
    }

    .album-card.--selected {
        border: round $sw-blue;
        background: $sw-sel;
    }

    .album-card-cover {
        width: 100%;
        text-align: center;
        content-align: center middle;
        background: transparent;
    }

    .album-card-title {
        width: 100%;
        height: 1;
        color: $sw-fg-bright;
        text-style: bold;
        background: transparent;
    }

    .album-card-artist {
        width: 100%;
        height: 1;
        color: $sw-accent-soft;
        background: transparent;
    }

    .album-card-meta {
        width: 100%;
        height: 1;
        color: $sw-dim;
        background: transparent;
    }

    #content-table.hidden {
        display: none;
    }

    #artist-header-row {
        height: 8;
        background: transparent;
    }

    #best-match-row {
        height: 4;
        background: transparent;
    }

    #artist-cover {
        width: 18;
        height: 8;
        padding: 0 2 0 0;
        background: transparent;
    }

    #best-match-cover {
        width: 10;
        height: 4;
        padding: 0 2 0 0;
        background: transparent;
    }

    #artist-meta {
        width: 1fr;
        height: 8;
        background: transparent;
    }

    #best-match-meta {
        width: 1fr;
        height: 4;
        background: transparent;
        content-align: left middle;
    }

    #best-match-badge {
        color: $sw-yellow;
        text-style: bold;
        height: 1;
        background: transparent;
    }

    #best-match-title {
        color: $sw-fg-bright;
        text-style: bold;
        height: 1;
        background: transparent;
    }

    #best-match-sub {
        color: $sw-muted;
        height: 1;
        background: transparent;
    }

    #best-match-hint {
        color: $sw-accent-soft;
        height: 1;
        background: transparent;
    }

    #artist-name {
        color: $sw-fg-bright;
        text-style: bold;
        height: 1;
        margin-top: 1;
        background: transparent;
    }

    #artist-stats {
        color: $sw-muted;
        height: 1;
        margin-top: 1;
        background: transparent;
    }

    #artist-tabs {
        height: 3;
        margin-top: 1;
        background: transparent;
    }

    .artist-tab {
        width: auto;
        height: 3;
        padding: 0 2;
        margin-right: 1;
        color: $sw-muted;
        border: round $sw-border;
        background: transparent;
        content-align: center middle;
    }

    .artist-tab.--active {
        color: $sw-fg-bright;
        text-style: bold;
        border: round $sw-blue;
        background: $sw-sel;
    }

    #content-split {
        height: 1fr;
        background: transparent;
    }

    #queue-now-playing {
        display: none;
        width: 46%;
        min-width: 44;
        max-width: 90;
        height: 1fr;
        padding: 0 2;
        overflow: hidden;
        border-right: solid $sw-border;
        background: transparent;
        align: center middle;
    }

    #queue-now-playing.visible {
        display: block;
    }

    #qnp-cover {
        width: 100%;
        height: auto;
        content-align: center middle;
        background: transparent;
    }

    #qnp-title {
        width: 100%;
        height: auto;
        content-align: center middle;
        text-align: center;
        color: $sw-fg-bright;
        text-style: bold;
        margin-top: 1;
        background: transparent;
    }

    #qnp-artist {
        width: 100%;
        height: auto;
        content-align: center middle;
        text-align: center;
        color: $sw-accent-soft;
        background: transparent;
    }

    #content-table {
        width: 1fr;
        height: 1fr;
        background: transparent;
        border: none;
        padding: 0 1;
    }

    #content-table > .datatable--header {
        background: transparent;
        color: $sw-muted;
        text-style: bold;
    }

    #content-table > .datatable--cursor {
        background: $sw-sel;
        color: $sw-fg-bright;
        text-style: bold;
    }

    #content-table:focus > .datatable--cursor {
        background: $sw-blue;
        color: $sw-fg-bright;
        text-style: bold;
    }

    #status-line {
        height: 1;
        padding: 0 2;
        background: transparent;
        color: $sw-dim;
    }

    #player-bar {
        height: 4;
        background: transparent;
        border-top: solid $sw-border;
        padding: 0 2;
        align-vertical: middle;
    }

    #now-playing-left {
        width: 1fr;
        height: 3;
        content-align: left middle;
        background: transparent;
        text-wrap: nowrap;
        text-overflow: ellipsis;
    }

    #now-playing-center {
        width: 40;
        height: 3;
        content-align: center middle;
        background: transparent;
    }

    #now-playing-right {
        width: 24;
        height: 3;
        content-align: right middle;
        color: $sw-muted;
        background: transparent;
    }
    """

    BINDINGS = [
        Binding("q", "quit_app", "Quit", show=False),
        Binding("ctrl+c", "quit_app", "Quit", show=False, priority=True),
        Binding("question_mark", "show_help", "Help", show=False),
        Binding("s", "open_sort", "Sort", show=False),
        Binding("S", "flip_sort", "Reverse Sort", show=False),
        Binding("v", "next_artist_tab", "Next Tab", show=False),
        Binding("V", "prev_artist_tab", "Prev Tab", show=False),
        Binding("slash", "open_search", "Search", show=False),
        Binding("space", "toggle_pause", "Play/Pause", show=False),
        Binding("n", "next_track", "Next", show=False),
        Binding("p", "prev_track", "Prev", show=False),
        Binding("[", "seek_back", "Seek -10s", show=False),
        Binding("]", "seek_forward", "Seek +10s", show=False),
        Binding("-", "vol_down", "Vol -5", show=False),
        Binding("+", "vol_up", "Vol +5", show=False),
        Binding("=", "vol_up", "Vol +5", show=False),
        Binding("z", "toggle_shuffle", "Shuffle", show=False),
        Binding("r", "cycle_repeat", "Repeat", show=False),
        Binding("a", "enqueue_selected", "Queue", show=False),
        Binding("A", "add_to_playlist", "Add to Playlist", show=False),
        Binding("d", "download_selected", "Download", show=False),
        Binding("b", "go_to_album", "Go to Album", show=False),
        Binding("R", "go_to_artist", "Go to Artist", show=False),
        Binding("f", "favorite_selected", "Favorite", show=False),
        Binding("L", "open_login", "Login", show=False),
        Binding("1", "nav_1", "Home", show=False),
        Binding("2", "nav_2", "Favorites", show=False),
        Binding("3", "nav_3", "Albums", show=False),
        Binding("4", "nav_4", "Artists", show=False),
        Binding("5", "nav_5", "Playlists", show=False),
        Binding("6", "nav_6", "Queue", show=False),
        Binding("tab", "toggle_sidebar", "Switch Pane", show=False),
        Binding("P", "push_navidrome", "Push to Navidrome", show=False),
        Binding("ctrl+p", "pull_navidrome", "Pull from Navidrome", show=False),
    ]

    def __init__(self) -> None:
        super().__init__(ansi_color=True)
        self.cfg = AppConfig.load()
        self.api = SwingMusicAPI(self.cfg.server_url, self.cfg.access_token)
        self.player = AudioPlayer(
            self.api,
            volume=self.cfg.volume,
            shuffle=self.cfg.shuffle,
            repeat=self.cfg.repeat,
            quality=self.cfg.quality,
            local_music_dir=self.cfg.local_music_dir,
            on_change=self._on_player_change,
        )
        self.mpris = MPRISService(self.player)
        # Renders the YouTube clip in place of the now-playing cover (toggled with "c").
        self.clip_renderer = ClipCoverRenderer(self)
        # Activate the saved colour palette before the stylesheet is built.
        self.cfg.theme = set_theme(getattr(self.cfg, "theme", "midnight"))

        # Subsonic/Navidrome bridge configuration (optional).
        self.subsonic_client: SubsonicClient | None = None
        self.navidrome_bridge: NavidromeBridge | None = None
        self._sub_target_cfg = self.cfg.subsonic or self.cfg.navidrome
        if self._sub_target_cfg is not None and self._sub_target_cfg.url:
            self.subsonic_client = SubsonicClient(
                self._sub_target_cfg.url,
                username=self._sub_target_cfg.username,
                password=self._sub_target_cfg.password,
                token=self._sub_target_cfg.token,
                salt=self._sub_target_cfg.salt,
            )
            self.navidrome_bridge = NavidromeBridge(self.subsonic_client)

        self.current_view: str = "favorites"
        self.current_folder_path: str = "$home"
        self.folder_stack: list[str] = []
        self.subview_stack: list[tuple[str, str]] = []  # e.g. [("album", hash)]
        self.rows_meta: list[tuple[str, Any]] = []  # ("folder"|"track"|"album"|"artist"|"playlist"|"parent", obj)
        self.current_tracks: list[Track] = []
        # Full (unfiltered) track list backing the current view. When a filter is
        # active, current_tracks only holds the matches, but playback should
        # continue through this list so the queue keeps the normal order.
        self.playback_context: list[Track] = []
        self.last_search_query: str = ""
        self.artist_tab: str = "songs"
        self.artist_sort_mode: str = "popularity"
        self.artist_cache: dict[str, ArtistPage] = {}
        self.cover_cache: dict[str, bytes] = {}
        self.kitty_images: bool = kitty_graphics_enabled()
        self._kitty_sent: dict[tuple[str, int, int], int] = {}
        self._kitty_order: list[tuple[str, int, int]] = []
        self._qnp_cover_key: str = ""
        self._qnp_rendered_size: tuple[int, int] = (0, 0)
        self._qnp_labels: tuple[str, str] = ("", "")
        self._queue_marker_index: int = -2
        self._list_marker_row: int = -1
        self._row_numbers: dict[int, str] = {}
        self._pending_key: str = ""
        self._pending_key_time: float = 0.0
        self._last_pushed_trackhash: str = ""
        self._bm_kind: str = ""
        self._bm_item: Artist | Album | Track | None = None
        self._bm_selected: bool = False
        self._offline_mode: bool = False
        self._scrobbled_key: str = ""
        self._sync_in_progress: bool = False
        self._last_nav_activate: float = 0.0
        self._last_layout_key: tuple[bool, ...] | None = None
        self._rendered_fav_sig: tuple[tuple[str, bool], ...] | None = None
        self._local_tracks_cache: list[Track] | None = None
        self.albums_view_mode: str = "grid"
        self._album_grid_items: list[Album] = []
        self._album_grid_index: int = 0
        self._album_grid_cols: int = 4
        self._album_grid_gen: int = 0
        self._album_cache: dict[str, Album] = {}
        self._albums_list_cache: dict[tuple[bool, str], list[Album]] = {}
        self._playlist_names: dict[str, str] = {}
        self._kitty_grid_sent: dict[tuple[str, int, int], int] = {}
        self._kitty_grid_order: list[tuple[str, int, int]] = []
        self._album_grid_title: str = ""
        self._album_grid_last_width: int = 0

    def get_css_variables(self) -> dict[str, str]:
        variables = super().get_css_variables()
        # Called during App.__init__, before self.cfg exists.
        theme = getattr(getattr(self, "cfg", None), "theme", "midnight")
        variables.update(theme_css_variables(theme))
        return variables

    def compose(self) -> ComposeResult:
        with Horizontal(id="body"):
            with Vertical(id="sidebar"):
                yield ListView(
                    *[ListItem(Label(label), id=f"nav-{key}") for key, label in NAV_ITEMS],
                    id="nav-list",
                )
                yield Static("Not connected", id="server-badge")
            with Vertical(id="main-pane"):
                with Horizontal(id="top-bar"):
                    yield Static("♥ Favorites", id="view-title")
                    yield Static(f"⇅ {SORT_LABELS.get(self.cfg.sort_mode, 'Newest → Oldest')}  [s]", id="sort-badge")
                yield Input(placeholder="Search tracks on Swing Music... (Enter to search, Esc to cancel)", id="search-bar")
                with Container(id="artist-header"):
                    with Horizontal(id="artist-header-row"):
                        yield Static("", id="artist-cover")
                        with Vertical(id="artist-meta"):
                            yield Static("", id="artist-name")
                            yield Static("", id="artist-stats")
                            with Horizontal(id="artist-tabs"):
                                yield Static("Songs", id="atab-songs", classes="artist-tab --active")
                                yield Static("Albums", id="atab-albums", classes="artist-tab")
                                yield Static("Singles & EPs", id="atab-singles", classes="artist-tab")
                with Container(id="album-header"):
                    with Horizontal(id="album-header-row"):
                        yield Static("", id="album-detail-cover")
                        with Vertical(id="album-detail-meta"):
                            yield Static("", id="album-detail-title")
                            yield Static("", id="album-detail-artist")
                            yield Static("", id="album-detail-stats")
                            yield Static("", id="album-detail-hint")
                with Container(id="best-match-header"):
                    with Horizontal(id="best-match-row"):
                        yield Static("", id="best-match-cover")
                        with Vertical(id="best-match-meta"):
                            yield Static("★ BEST MATCH", id="best-match-badge")
                            yield Static("", id="best-match-title")
                            yield Static("", id="best-match-sub")
                            yield Static("", id="best-match-hint")
                with Horizontal(id="content-split"):
                    with Vertical(id="queue-now-playing"):
                        yield Static("", id="qnp-cover")
                        yield Static("[dim]Nothing playing[/]", id="qnp-title")
                        yield Static("", id="qnp-artist")
                    yield VerticalScroll(id="album-grid")
                    yield DataTable(id="content-table", cursor_type="row")
                yield Static("j/k: Move   h/l: Back/Open   s: Sort   /: Search   Space: Play/Pause   c: Clip   P: Push to Navidrome   Ctrl+p: Pull from Navidrome   ?: Help", id="status-line")
        with Horizontal(id="player-bar"):
            yield Static("[dim]Nothing playing[/]", id="now-playing-left")
            yield Static("", id="now-playing-center")
            yield Static("", id="now-playing-right")

    def on_mount(self) -> None:
        self.mpris.start()
        table = self.query_one("#content-table", DataTable)
        table.zebra_stripes = False
        table.focus()
        self.player.restore_saved_session()
        self.set_interval(0.5, self._refresh_player_bar)
        self.set_interval(60.0, self._auto_sync_tick)
        self._apply_responsive_layout(self.size.width, self.size.height)
        self._refresh_player_bar()

        if not self.cfg.server_url or not self.cfg.access_token:
            self.action_open_login()
        else:
            # Show cached favorites immediately on frame 1 while verifying server in background
            try:
                cache = load_library_cache()
                raw_favs = cache.get("favorites")
                if isinstance(raw_favs, list) and raw_favs:
                    cached_tracks = [
                        Track(**{k: v for k, v in d.items() if k in Track.__dataclass_fields__})
                        for d in raw_favs
                        if isinstance(d, dict)
                    ]
                    cached_tracks = sort_tracks(cached_tracks, self.cfg.sort_mode)
                    self._rendered_fav_sig = tuple((t.trackhash or t.title, bool(t.is_favorite)) for t in cached_tracks)
                    self._render_tracks(f"♥ Favorites ({len(cached_tracks)})", cached_tracks, False)
            except Exception:
                pass
            self._verify_and_load()
        target_cfg = self._sub_target_cfg
        if (
            self.subsonic_client is not None
            and self._sub_target_cfg is not None
            and not self.subsonic_client.token
            and self._sub_target_cfg.username
            and self._sub_target_cfg.password
        ):
            self._init_subsonic_auth()
        elif target_cfg is not None and getattr(target_cfg, "auto_pull_on_start", False) and self.subsonic_client is not None:
            self._pull_navidrome_worker()

    @work(thread=True)
    def _init_subsonic_auth(self) -> None:
        client = self.subsonic_client
        if client is None:
            return
        try:
            # Navidrome (and Subsonic >= 1.16) authenticate via salt.view
            client.fetch_salt()
        except Exception:
            try:
                client.login()
            except Exception:
                return
        if (
            self._sub_target_cfg is not None
            and getattr(self._sub_target_cfg, "auto_pull_on_start", False)
        ):
            self._pull_navidrome_worker()

    def _on_player_change(self) -> None:
        # Called from the player's monitor thread while it holds the player lock.
        # Never block here waiting on the UI thread (it may be re-rendering the
        # queue and waiting for that same lock -> deadlock at track changes).
        # The 0.5s player-bar timer picks up state changes instead.
        self.mpris.emit_update()
        self._maybe_auto_push()

    def _refresh_player_bar(self) -> None:
        t = self.player.current_track
        if t is not None and self.player.is_playing and not self.player.is_paused:
            dur = float(self.player.duration or t.duration or 0.0)
            pos = float(self.player.position or 0.0)
            skey = f"{t.trackhash or t.title}:{self.player.index}"
            if self.cfg.scrobblers and dur >= 30.0 and skey != self._scrobbled_key and pos >= min(240.0, dur * 0.5):
                self._scrobbled_key = skey
                artists = [a.strip() for a in (t.artists or "").split(",") if a.strip()] or ["Unknown Artist"]
                scrobble_mod.queue_scrobble(
                    title=t.title,
                    artists=artists,
                    album=t.album or "",
                    duration=dur,
                )
                if not self._offline_mode:
                    self._flush_scrobbles_worker()
        elif t is None:
            self._scrobbled_key = ""
        left = self.query_one("#now-playing-left", Static)
        center = self.query_one("#now-playing-center", Static)
        right = self.query_one("#now-playing-right", Static)

        if t is None:
            left.update("[dim]Nothing playing — press Enter on a track[/]")
            center.update(f"[dim]00:00  {'─' * 26}  00:00[/]")
        else:
            icon = f"[{C.green}]▶[/]" if self.player.is_playing else f"[{C.yellow}]⏸[/]"
            fav = f" [{C.pink}]♥[/]" if t.is_favorite else ""
            title = t.title[:38] + ("…" if len(t.title) > 38 else "")
            artist = t.artists[:38] + ("…" if len(t.artists) > 38 else "")
            left.update(f"{icon} [b]{title}[/]{fav}\n[dim]{artist}[/]")
            bar = make_progress_bar(self.player.position, self.player.duration, width=24)
            center.update(
                f"[b]{fmt_time(self.player.position)}[/]  [{C.blue}]{bar}[/]  [dim]{fmt_time(self.player.duration)}[/]"
            )

        shf = f"[{C.accent}]SHF[/]" if self.player.shuffle else "[dim]shf[/]"
        rpt_map = {"off": "[dim]rpt[/]", "all": f"[{C.accent}]RPT[/]", "one": f"[{C.green}]RPT1[/]"}
        rpt = rpt_map.get(self.player.repeat, "[dim]rpt[/]")
        right.update(f"{shf} {rpt}  🔊 {self.player.volume:>3}%\n[dim]{self.player.backend_name} • Q:{len(self.player.queue)}[/]")

        if self.current_view == "queue" and not self.subview_stack:
            self._update_queue_now_playing()
        else:
            self._update_list_marker()

    def _terminal_write(self, data: str) -> None:
        """Write raw escape sequences (kitty image data) to the terminal."""
        driver = getattr(self, "_driver", None)
        if driver is None:
            return
        try:
            driver.write(data)
        except Exception:
            pass

    def _cover_text(self, ckey: str, img_bytes: bytes, cols: int, rows: int) -> Text | None:
        """Return a cover renderable: kitty image when supported, else half-blocks."""
        if self.kitty_images:
            text = self._kitty_cover(ckey, img_bytes, cols, rows)
            if text is not None:
                return text
        art = render_cover_art(img_bytes, cols=cols, rows=rows)
        return art if art.plain else None

    def _kitty_grid_cover_id(self, ckey: str, cols: int, rows: int) -> int:
        image_id = zlib.crc32(f"grid:{ckey}:{cols}x{rows}".encode()) & 0xFFFFFF or 1
        while image_id in CLIP_IMAGE_IDS or image_id in self._kitty_sent.values():
            image_id = (image_id + 1) & 0xFFFFFF or 1
        return image_id

    def _apply_kitty_grid_cover(self, key: tuple[str, int, int], image_id: int, payload: str, cols: int, rows: int) -> Text | None:
        if key in self._kitty_grid_sent:
            return kitty_placeholder(self._kitty_grid_sent[key], cols, rows)
        if not payload:
            return None
        self._terminal_write(payload)
        self._kitty_grid_sent[key] = image_id
        self._kitty_grid_order.append(key)
        while len(self._kitty_grid_order) > 64:
            old_key = self._kitty_grid_order.pop(0)
            old_id = self._kitty_grid_sent.pop(old_key, None)
            if old_id:
                self._terminal_write(kitty_delete_payload(old_id))
        return kitty_placeholder(image_id, cols, rows)

    def _kitty_cover(self, ckey: str, img_bytes: bytes, cols: int, rows: int) -> Text | None:
        """Send the image to kitty (once) and return a placeholder grid."""
        key = (ckey, cols, rows)
        image_id = self._kitty_sent.get(key)
        if image_id is None:
            image_id = zlib.crc32(f"{ckey}:{cols}x{rows}".encode()) & 0xFFFFFF or 1
            # Never collide with the clip renderer's image ids, or the cover
            # would show (and later lose) the video's frames.
            while image_id in CLIP_IMAGE_IDS:
                image_id = (image_id + 1) & 0xFFFFFF or 1
            payload = kitty_image_payload(img_bytes, image_id, cols, rows)
            if not payload:
                return None
            self._terminal_write(payload)
            self._kitty_sent[key] = image_id
            self._kitty_order.append(key)
            while len(self._kitty_order) > 8:
                old_key = self._kitty_order.pop(0)
                old_id = self._kitty_sent.pop(old_key, None)
                if old_id:
                    self._terminal_write(kitty_delete_payload(old_id))
        return kitty_placeholder(image_id, cols, rows)

    def _update_queue_now_playing(self) -> None:
        # Auto-advance changes the current queue index; rebuild the table so the
        # ▶ marker (and the shuffled upcoming order) stays in sync.
        if (
            self.current_view == "queue"
            and not self.subview_stack
            and self.player.index != self._queue_marker_index
        ):
            self._render_queue()
            return

        t = self.player.current_track
        cover_w = self.query_one("#qnp-cover", Static)
        title_w = self.query_one("#qnp-title", Static)
        artist_w = self.query_one("#qnp-artist", Static)

        # Keep the clip renderer posted with the cover panel geometry; it owns
        # the cover artwork while the clip is on.
        self._push_clip_panel_state(True)

        if t is None:
            if not self.clip_renderer.on and self._qnp_cover_key != "__none__":
                self._qnp_cover_key = "__none__"
                cover_w.update(Text("\n\n\n       ♪\n\n\n", style=f"bold {C.blue}"))
            if self._qnp_labels != ("[dim]Nothing playing[/]", ""):
                self._qnp_labels = ("[dim]Nothing playing[/]", "")
                title_w.update("[dim]Nothing playing[/]")
                artist_w.update("")
            return

        fav = f" [{C.pink}]♥[/]" if t.is_favorite else ""
        icon = f"[{C.green}]▶[/]" if self.player.is_playing else f"[{C.yellow}]⏸[/]"
        try:
            label_width = max(12, self.query_one("#queue-now-playing", Vertical).size.width - 4)
        except Exception:
            label_width = 24
        title = t.title[:label_width] + ("…" if len(t.title) > label_width else "")
        artist = t.artists[:label_width] + ("…" if len(t.artists) > label_width else "")
        title_text = f"{icon}  [b]{title}[/]{fav}"
        if (title_text, artist) != self._qnp_labels:
            self._qnp_labels = (title_text, artist)
            title_w.update(title_text)
            artist_w.update(artist)

        if self.clip_renderer.on:
            return  # the clip renderer owns the cover panel

        cover_size = self._qnp_cover_size()
        if cover_size != self._qnp_rendered_size:
            self._qnp_rendered_size = cover_size
            self._qnp_cover_key = ""
        ckey = t.image or t.albumhash or t.trackhash
        if ckey != self._qnp_cover_key:
            self._qnp_cover_key = ckey
            cached = self.cover_cache.get(ckey)
            if cached is not None:
                art = self._cover_text(ckey, cached, *self._qnp_cover_size())
                cover_w.update(art if art is not None else Text("\n\n\n       ♪\n\n\n", style=f"bold {C.blue}"))
            else:
                cover_w.update(Text("\n\n\n     Loading…\n\n\n", style="dim"))
                self._fetch_qnp_cover(t, ckey)

    def _cell_px(self) -> tuple[float, float]:
        """Terminal cell size in pixels (width, height) via TIOCGWINSZ."""
        try:
            import fcntl
            import struct
            import termios

            data = fcntl.ioctl(0, termios.TIOCGWINSZ, b"\0" * 8)
            rows, cols, xpix, ypix = struct.unpack("HHHH", data)
            if rows and cols and xpix and ypix:
                return (xpix / cols), (ypix / rows)
        except Exception:
            pass
        return 8.0, 16.0

    def _cell_aspect(self) -> float:
        """Terminal cell height/width ratio (kitty reports this via TIOCGWINSZ)."""
        cell_w, cell_h = self._cell_px()
        return cell_h / cell_w if cell_w else 2.0

    def _qnp_metrics(self) -> tuple[int, int]:
        """Largest square cover that fits the now-playing panel."""
        try:
            panel = self.query_one("#queue-now-playing", Vertical)
            width, height = panel.size.width, panel.size.height
        except Exception:
            width, height = 0, 0
        if width < 10 or height < 8:
            main = max(30, self.size.width - 22)
            width = int(main * 0.46)
            height = max(12, self.size.height - 10)
        avail_w = max(10, width)
        avail_h = max(6, height - 3)  # title + artist + blank line
        aspect = self._cell_aspect()
        rows = max(6, min(avail_h, int(avail_w / aspect)))
        cols = max(10, int(rows * aspect))
        return cols, rows

    def _qnp_cover_size(self) -> tuple[int, int]:
        return self._qnp_metrics()

    def _push_clip_panel_state(self, visible: bool) -> None:
        """Tell the clip renderer the cover panel's geometry (and visibility)."""
        cols, rows = self._qnp_cover_size()
        cell_w, cell_h = self._cell_px()
        self.clip_renderer.set_panel_state(
            cols,
            rows,
            visible,
            int(cols * cell_w),
            int(rows * cell_h),
        )

    def _show_qnp_cover(self, ckey: str, raw: bytes) -> None:
        if self.clip_renderer.on:
            return  # the clip owns the cover panel while it's on
        if self._qnp_cover_key != ckey:
            return
        art = self._cover_text(ckey, raw, *self._qnp_cover_size())
        self.query_one("#qnp-cover", Static).update(
            art if art is not None else Text("\n\n\n       ♪\n\n\n", style=f"bold {C.blue}")
        )

    @work(thread=True)
    def _fetch_qnp_cover(self, track: Track, ckey: str) -> None:
        raw = self.api.get_track_cover_bytes(track)
        self.cover_cache[ckey] = raw
        self.call_from_thread(self._show_qnp_cover, ckey, raw)

    @work(thread=True)
    def _verify_and_load(self) -> None:
        urls = self.cfg.effective_server_urls()
        ok, active_url, info = self.api.check_auth_multi(urls, timeout=4.0)
        if ok:
            self._offline_mode = False
            if active_url != self.cfg.server_url:
                self.cfg.server_url = active_url
                self.cfg.save()
            self.call_from_thread(
                self.query_one("#server-badge", Static).update,
                f"[{C.green}]●[/] {info}\n[dim]{active_url.replace('http://', '').replace('https://', '')}[/]",
            )
            self._flush_pending_playlist_adds()
            if self.cfg.scrobblers:
                scrobble_mod.flush_pending(self.cfg.scrobblers)
            self.call_from_thread(self._load_current_view)
        elif info in ("HTTP 401", "HTTP 403"):
            self.call_from_thread(self._open_login_with_error, f"Session expired ({info})")
        else:
            # Server unreachable (offline) -> stay usable with local ~/Music & saved queue
            self._offline_mode = True
            self.call_from_thread(
                self.query_one("#server-badge", Static).update,
                f"[{C.yellow}]●[/] Offline\n[dim]{self.cfg.local_music_dir}[/]",
            )
            self.call_from_thread(self._load_current_view)

    @work(thread=True)
    def _flush_scrobbles_worker(self) -> None:
        if not self.cfg.scrobblers:
            return
        sent = scrobble_mod.flush_pending(self.cfg.scrobblers)
        if sent > 0:
            self.call_from_thread(self._set_status, f"Scrobbled {sent} track{'s' if sent != 1 else ''}")

    @work(thread=True)
    def _auto_sync_tick(self) -> None:
        """Periodically refresh online/offline state and flush queued adds & scrobbles."""
        if self._sync_in_progress or not self.cfg.access_token:
            return
        urls = self.cfg.effective_server_urls()
        if not urls:
            return
        self._sync_in_progress = True
        try:
            was_offline = self._offline_mode
            ok, active_url, info = self.api.check_auth_multi(urls, timeout=3.0)
            if ok:
                self._offline_mode = False
                if active_url != self.cfg.server_url:
                    self.cfg.server_url = active_url
                    self.cfg.save()
                self.call_from_thread(
                    self.query_one("#server-badge", Static).update,
                    f"[{C.green}]●[/] {info}\n[dim]{active_url.replace('http://', '').replace('https://', '')}[/]",
                )
                self._flush_pending_playlist_adds()
                if self.cfg.scrobblers:
                    scrobble_mod.flush_pending(self.cfg.scrobblers)
                if was_offline:
                    self.call_from_thread(self._load_current_view)
            elif info not in ("HTTP 401", "HTTP 403"):
                self._offline_mode = True
                self.call_from_thread(
                    self.query_one("#server-badge", Static).update,
                    f"[{C.yellow}]●[/] Offline\n[dim]{self.cfg.local_music_dir}[/]",
                )
        finally:
            self._sync_in_progress = False

    def _open_login_with_error(self, msg: str) -> None:
        joined = ", ".join(self.cfg.effective_server_urls()) or self.cfg.server_url
        self.push_screen(LoginModal(joined, self.cfg.username, msg), self._handle_login_result)

    def action_open_login(self) -> None:
        joined = ", ".join(self.cfg.effective_server_urls()) or self.cfg.server_url
        self.push_screen(LoginModal(joined, self.cfg.username), self._handle_login_result)

    def _handle_login_result(self, result: tuple[str, str, str] | None) -> None:
        if result is None:
            return
        url, user, pw = result
        self._do_login(url, user, pw)

    @work(thread=True)
    def _do_login(self, raw_urls: str, user: str, pw: str) -> None:
        urls = parse_server_urls(raw_urls)
        ok = False
        token = ""
        msg = "No server URL configured"
        active_url = urls[0] if urls else ""
        for u in urls:
            ok, token, msg = self.api.login(u, user, pw)
            if ok:
                active_url = u
                break
        if ok:
            self._offline_mode = False
            self.cfg.server_urls = urls
            self.cfg.server_url = active_url
            self.cfg.username = user
            self.cfg.access_token = token
            self.cfg.save()
            self.call_from_thread(
                self.query_one("#server-badge", Static).update,
                f"[{C.green}]●[/] {user}\n[dim]{active_url.replace('http://', '').replace('https://', '')}[/]",
            )
            self.call_from_thread(self._set_status, f"Connected to {active_url} as {user}")
            self.call_from_thread(self._load_current_view)
        else:
            self.call_from_thread(self._open_login_with_error, f"Login failed: {msg}")

    def _set_status(self, msg: str) -> None:
        self.query_one("#status-line", Static).update(msg)

    def _apply_responsive_layout(self, width: int, height: int) -> None:
        """Adapt chrome smoothly down to tiny terminals (~10x10 cells)."""
        tiny = width < 30 or height < 12
        narrow = width < 64
        key = (tiny, narrow, width < 40, width < 46, width < 80, width < 92, width < 100, height < 5, height < 16, height < 18)
        if key == self._last_layout_key:
            return
        self._last_layout_key = key
        try:
            sidebar = self.query_one("#sidebar", Vertical)
            top_bar = self.query_one("#top-bar", Horizontal)
            sort_badge = self.query_one("#sort-badge", Static)
            status = self.query_one("#status-line", Static)
            player_bar = self.query_one("#player-bar", Horizontal)
            np_left = self.query_one("#now-playing-left", Static)
            np_center = self.query_one("#now-playing-center", Static)
            np_right = self.query_one("#now-playing-right", Static)
        except Exception:
            return

        if tiny:
            sidebar.styles.display = "none"
            top_bar.styles.display = "none"
            status.styles.display = "none"
            np_center.styles.display = "none"
            np_right.styles.display = "none"
            player_bar.styles.display = "block" if height >= 5 else "none"
            player_bar.styles.height = 1
            player_bar.styles.padding = (0, 0)
            np_left.styles.height = 1
            return

        top_bar.styles.display = "block"
        top_bar.styles.height = 2 if height < 18 else 3
        status.styles.display = "none" if height < 16 else "block"
        player_bar.styles.display = "block"
        player_bar.styles.height = 2 if height < 18 else 4
        player_bar.styles.padding = (0, 1) if narrow else (0, 2)
        np_left.styles.height = 1 if height < 18 else 3

        if narrow:
            sidebar.styles.display = "none" if width < 40 else "block"
            sidebar.styles.width = 14
            sort_badge.styles.display = "none"
            np_right.styles.display = "none"
            np_center.styles.display = "none" if width < 46 else "block"
            np_center.styles.width = 24
        else:
            sidebar.styles.display = "block"
            sidebar.styles.width = 17
            sort_badge.styles.display = "block"
            np_center.styles.display = "block"
            np_center.styles.width = 34 if width < 92 else 40
            np_right.styles.display = "none" if width < 80 else "block"
            np_right.styles.width = 22 if width < 100 else 24

    def on_resize(self, event: events.Resize) -> None:
        self._apply_responsive_layout(event.size.width, event.size.height)
        if self.current_view == "queue" and not self.subview_stack:
            # Drop the cover's intrinsic width so the panel can shrink back to
            # its percentage width, then re-render once the new layout settles.
            try:
                self.query_one("#qnp-cover", Static).update("")
                self._qnp_cover_key = ""
                self._qnp_rendered_size = (0, 0)
            except Exception:
                pass
            self.call_after_refresh(self._queue_after_resize)
        elif self._in_album_grid() and self._album_grid_items:
            try:
                sidebar_w = self.query_one("#sidebar").size.width or 17
            except Exception:
                sidebar_w = 17
            est_w = max(20, event.size.width - sidebar_w)
            if abs(est_w - self._album_grid_last_width) >= 6:
                self.call_after_refresh(self._reflow_album_grid_if_needed, est_w)

    def _reflow_album_grid_if_needed(self, est_w: int = 0) -> None:
        if not self._in_album_grid() or not self._album_grid_items:
            return
        w = est_w or self.query_one("#content-split", Horizontal).size.width
        if w > 0 and abs(w - self._album_grid_last_width) >= 6:
            self._render_album_grid(self._album_grid_items, self._album_grid_title or None, force_width=w)

    def _queue_after_resize(self) -> None:
        if self.current_view == "queue" and not self.subview_stack:
            try:
                self._render_queue()
            except Exception:
                pass

    def _is_current_track(self, track: Track) -> bool:
        current = self.player.current_track
        if current is None:
            return False
        if track.trackhash and current.trackhash:
            return track.trackhash == current.trackhash
        return track.title == current.title and track.artists == current.artists

    def _track_marker(self, track: Track, position: int) -> Text | str:
        if self._is_current_track(track):
            return Text("▶", style=f"bold {C.green}")
        return str(position)

    def _update_list_marker(self) -> None:
        """Move the ▶ marker when playback moves to another track in this list."""
        if not self.rows_meta:
            return
        new_row = -1
        for row, (kind, obj) in enumerate(self.rows_meta):
            if kind == "track" and isinstance(obj, Track) and self._is_current_track(obj):
                new_row = row
                break
        if new_row == self._list_marker_row:
            return
        table = self.query_one("#content-table", DataTable)
        try:
            for row, (kind, _obj) in enumerate(self.rows_meta):
                if kind == "track":
                    number = self._row_numbers.get(row)
                    if number is not None:
                        table.update_cell_at(
                            Coordinate(row, 0),
                            Text("▶", style=f"bold {C.green}") if row == new_row else number,
                        )
        except Exception:
            return
        self._list_marker_row = new_row

    def _in_artist_view(self) -> bool:
        return bool(self.subview_stack and self.subview_stack[-1][0] == "artist")

    def _in_album_view(self) -> bool:
        return bool(self.subview_stack and self.subview_stack[-1][0] == "album")

    def _in_album_grid(self) -> bool:
        return self.current_view == "albums" and not self.subview_stack and self.albums_view_mode == "grid"

    def _update_sort_badge(self) -> None:
        if self.subview_stack and self.subview_stack[-1][0] == "album" and self.cfg.sort_mode in ("newest", "oldest", "default"):
            label = "Track Order"
        elif self._in_artist_view():
            label = SORT_LABELS.get(self.artist_sort_mode, self.artist_sort_mode)
        else:
            label = SORT_LABELS.get(self.cfg.sort_mode, self.cfg.sort_mode)
        self.query_one("#sort-badge", Static).update(f"⇅ {label}  [s]")

    def _select_nav(self, view_key: str) -> None:
        self.current_view = view_key
        self.subview_stack.clear()
        self.last_search_query = ""
        sb = self.query_one("#search-bar", Input)
        sb.remove_class("visible")
        sb.value = ""
        lv = self.query_one("#nav-list", ListView)
        for idx, (k, _) in enumerate(NAV_ITEMS):
            if k == view_key:
                lv.index = idx
                break
        self._load_current_view()
        self.query_one("#content-table", DataTable).focus()

    def action_nav_1(self) -> None:
        self._select_nav("home")

    def action_nav_2(self) -> None:
        self._select_nav("favorites")

    def action_nav_3(self) -> None:
        self._select_nav("albums")

    def action_nav_4(self) -> None:
        self._select_nav("artists")

    def action_nav_5(self) -> None:
        self._select_nav("playlists")

    def action_nav_6(self) -> None:
        self._select_nav("queue")

    def action_toggle_sidebar(self) -> None:
        nav = self.query_one("#nav-list", ListView)
        table = self.query_one("#content-table", DataTable)
        if nav.has_focus:
            table.focus()
        else:
            nav.focus()

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        if event.list_view.id == "nav-list" and event.item.id and event.item.id.startswith("nav-"):
            self._select_nav(event.item.id[4:])

    def _load_current_view(self) -> None:
        self._update_sort_badge()
        if not self._in_artist_view():
            self.query_one("#artist-header", Container).remove_class("visible")
        if not self._in_album_view():
            self.query_one("#album-header", Container).remove_class("visible")
        if not self._in_album_grid():
            self._album_grid_gen += 1
            self.query_one("#album-grid", VerticalScroll).remove_class("visible")
            self.query_one("#content-table", DataTable).remove_class("hidden")
        if not (self.current_view == "home" and not self.subview_stack and self.last_search_query.strip()):
            self._set_bm_selected(False)
            self._bm_kind = ""
            self._bm_item = None
            self.query_one("#best-match-header", Container).remove_class("visible")
        qnp = self.query_one("#queue-now-playing", Vertical)
        if self.current_view == "queue" and not self.subview_stack:
            qnp.add_class("visible")
            self._render_queue()
            return
        qnp.remove_class("visible")
        self._push_clip_panel_state(False)
        if self._in_artist_view():
            ahash = self.subview_stack[-1][1]
            cached = self.artist_cache.get(ahash)
            if cached is not None:
                self._render_artist_page(cached)
                return
        self._fetch_view_worker(self.current_view, self.current_folder_path, list(self.subview_stack), self.cfg.sort_mode)

    @work(thread=True, exclusive=True)
    def _fetch_view_worker(
        self,
        view: str,
        folder_path: str,
        subview_stack: list[tuple[str, str]],
        sort_mode: str,
    ) -> None:
        self.call_from_thread(self._set_status, "Loading…")
        q = self.last_search_query.strip()
        ql = q.lower()
        if subview_stack:
            kind, key = subview_stack[-1]
            if kind == "album" and key.startswith("local_album:"):
                if self._local_tracks_cache is None:
                    self._local_tracks_cache = scan_local_tracks(self.cfg.local_music_dir)
                tracks = local_album_tracks(self._local_tracks_cache, key)
                if sort_mode not in ("newest", "oldest", "default"):
                    tracks = sort_tracks(tracks, sort_mode)
                alb = self._album_cache.get(key)
                if alb is None:
                    first = tracks[0] if tracks else None
                    alb = Album(
                        albumhash=key,
                        title=first.album if first and first.album else key.split("/")[-1],
                        artists=first.artists if first else "Unknown Artist",
                        trackcount=len(tracks),
                        duration=sum(t.duration for t in tracks),
                        image=first.filepath if first else "",
                    )
                self.call_from_thread(self._render_album_header, alb, tracks, True)
                if ql:
                    full = tracks
                    tracks = [t for t in full if ql in t.title.lower() or ql in t.artists.lower() or ql in t.album.lower()]
                    self.call_from_thread(self._render_tracks, f"Album • {alb.title} • Filter: \"{q}\" ({len(tracks)})", tracks, True, full)
                else:
                    self.call_from_thread(self._render_tracks, f"Album • {alb.title}", tracks, True)
                return

        if self._offline_mode:
            cache = load_library_cache()
            if subview_stack:
                kind, key = subview_stack[-1]
                if kind == "playlist":
                    raw_pl = (cache.get("playlist_tracks") or {}).get(key) or []
                    tracks = [Track(**{k: v for k, v in d.items() if k in Track.__dataclass_fields__}) for d in raw_pl if isinstance(d, dict)]
                    tracks = sort_tracks(tracks, sort_mode)
                    pl_name = self._playlist_names.get(key) or next(
                        (p.name for p in self._load_cached_playlists() if p.id == key),
                        "",
                    )
                    pl_label = f"{pl_name} (Offline)" if pl_name else "Offline Playlist"
                    if ql:
                        full = tracks
                        tracks = [t for t in full if ql in t.title.lower() or ql in t.artists.lower() or ql in t.album.lower()]
                        self.call_from_thread(self._render_tracks, f"{pl_label} • Filter: \"{q}\" ({len(tracks)})", tracks, True, full)
                    else:
                        self.call_from_thread(self._render_tracks, f"{pl_label} ({len(tracks)} tracks)", tracks, True)
                    return

            if view == "albums":
                if self._local_tracks_cache is None:
                    self._local_tracks_cache = scan_local_tracks(self.cfg.local_music_dir)
                albums = group_local_albums(self._local_tracks_cache)
                for a in albums:
                    self._album_cache[a.albumhash] = a
                albums = self._sort_albums_list(albums, sort_mode)
                if ql:
                    albums = [a for a in albums if ql in a.title.lower() or ql in a.artists.lower()]
                    self.call_from_thread(self._render_albums, albums, f"Albums (Offline) • Search: \"{q}\" ({len(albums)})")
                else:
                    self.call_from_thread(self._render_albums, albums, f"Albums (Offline) ({len(albums)})")
                return

            if view == "favorites" and isinstance(cache.get("favorites"), list) and cache["favorites"]:
                tracks = [Track(**{k: v for k, v in d.items() if k in Track.__dataclass_fields__}) for d in cache["favorites"] if isinstance(d, dict)]
                tracks = sort_tracks(tracks, sort_mode)
                if ql:
                    full = tracks
                    tracks = [t for t in full if ql in t.title.lower() or ql in t.artists.lower() or ql in t.album.lower()]
                    self.call_from_thread(self._render_tracks, f"♥ Favorites (Offline) • Filter: \"{q}\" ({len(tracks)})", tracks, False, full)
                else:
                    self.call_from_thread(self._render_tracks, f"♥ Favorites (Offline) ({len(tracks)})", tracks, False)
                return

            if view == "playlists" and isinstance(cache.get("playlists"), list):
                playlists = [Playlist(**{k: v for k, v in d.items() if k in Playlist.__dataclass_fields__}) for d in cache["playlists"] if isinstance(d, dict)]
                if ql:
                    playlists = [p for p in playlists if ql in p.name.lower()]
                self.call_from_thread(self._render_playlists, playlists, f"Playlists (Offline) ({len(playlists)})")
                return

            if self._local_tracks_cache is None:
                self._local_tracks_cache = scan_local_tracks(self.cfg.local_music_dir)
            tracks = sort_tracks(list(self._local_tracks_cache), sort_mode)
            if ql:
                full = tracks
                tracks = [t for t in full if ql in t.title.lower() or ql in t.artists.lower() or ql in t.album.lower()]
                self.call_from_thread(self._render_tracks, f"Offline • {self.cfg.local_music_dir} • Filter: \"{q}\" ({len(tracks)})", tracks, False, full)
            else:
                self.call_from_thread(self._render_tracks, f"Offline • {self.cfg.local_music_dir} ({len(tracks)} local tracks)", tracks, False)
            return
        try:
            if subview_stack:
                kind, key = subview_stack[-1]
                if kind == "artist":
                    page = self.api.get_artist_page(key)
                    self.artist_cache[key] = page
                    self.call_from_thread(self._render_artist_page, page)
                    return
                if kind == "album":
                    tracks = self.api.get_album_tracks(key)
                    if sort_mode not in ("newest", "oldest", "default"):
                        tracks = sort_tracks(tracks, sort_mode)
                    alb = self._album_cache.get(key)
                    album_name = (alb.title if alb else "") or (tracks[0].album if tracks and tracks[0].album else "")
                    if alb is None:
                        first = tracks[0] if tracks else None
                        alb = Album(
                            albumhash=key,
                            title=album_name or "Album",
                            artists=first.artists if first else "Unknown Artist",
                            trackcount=len(tracks),
                            date=first.date if first else 0,
                            duration=sum(t.duration for t in tracks),
                            image=first.image if first else "",
                        )
                    self.call_from_thread(self._render_album_header, alb, tracks, False)
                    label = f"Album • {album_name}" if album_name else "Album"
                else:
                    tracks = sort_tracks(self.api.get_playlist_tracks(key), sort_mode)
                    try:
                        save_library_cache("playlist_tracks", [asdict(t) for t in tracks], key=key)
                    except Exception:
                        pass
                    pl_name = self._playlist_names.get(key, "")
                    if not pl_name:
                        try:
                            for pl in self.api.get_playlists():
                                self._playlist_names[pl.id] = pl.name
                            pl_name = self._playlist_names.get(key, "")
                        except Exception:
                            pass
                    label = pl_name or "Playlist"
                if ql:
                    full = tracks
                    tracks = [t for t in full if ql in t.title.lower() or ql in t.artists.lower() or ql in t.album.lower()]
                    self.call_from_thread(self._render_tracks, f"{label} • Filter: \"{q}\" ({len(tracks)})", tracks, True, full)
                else:
                    self.call_from_thread(self._render_tracks, f"{label}  ({len(tracks)} tracks)", tracks, True)
                return

            if view == "home":
                if q:
                    top_res = self.api.search_top(q)
                    extra_tracks = self.api.search_tracks(q, limit=40)
                    seen_th = {t.trackhash for t in top_res.tracks if t.trackhash}
                    for t in extra_tracks:
                        if t.trackhash not in seen_th:
                            top_res.tracks.append(t)
                            seen_th.add(t.trackhash)
                    if sort_mode not in ("default", "popularity"):
                        top_res.tracks = sort_tracks(top_res.tracks, sort_mode)
                    self.call_from_thread(self._render_top_search, q, top_res)
                else:
                    tracks = sort_tracks(self.api.get_recently_added(80), sort_mode)
                    self.call_from_thread(self._render_tracks, f"Home • Recently Added ({len(tracks)})", tracks, False)
            elif view == "folders":
                res = self.api.get_folder(folder_path, sort_mode=sort_mode)
                self.current_folder_path = res.path
                self.call_from_thread(self._render_folder, res)
            elif view == "favorites":
                tracks = sort_tracks(self.api.get_favorites(5000), sort_mode)
                sig = tuple((t.trackhash or t.title, bool(t.is_favorite)) for t in tracks)
                unchanged = not ql and self._rendered_fav_sig == sig
                if not unchanged:
                    self._rendered_fav_sig = sig
                    try:
                        save_library_cache("favorites", [asdict(t) for t in tracks])
                    except Exception:
                        pass
                if ql:
                    full = tracks
                    tracks = [t for t in full if ql in t.title.lower() or ql in t.artists.lower() or ql in t.album.lower()]
                    self.call_from_thread(self._render_tracks, f"♥ Favorites • Filter: \"{q}\" ({len(tracks)})", tracks, False, full)
                elif not unchanged:
                    self.call_from_thread(self._render_tracks, f"♥ Favorites ({len(tracks)})", tracks, False)
                else:
                    self.call_from_thread(self._set_status, f"{len(tracks)} tracks  •  Enter/l: Play  a: Queue  A: Playlist  d: Download  f: Fav  s: Sort")
            elif view == "albums":
                if q:
                    albums = self.api.search_albums(q)
                    self.call_from_thread(self._render_albums, albums, f"Albums • Search: \"{q}\" ({len(albums)})")
                else:
                    cache_key = (False, sort_mode)
                    cached_albs = self._albums_list_cache.get(cache_key)
                    if cached_albs is not None:
                        self.call_from_thread(self._render_albums, cached_albs)
                    else:
                        rev = sort_mode in ("newest", "title_desc", "duration_desc")
                        sby = "title" if sort_mode.startswith("title") else ("duration" if sort_mode.startswith("duration") else "created_date")
                        albums = self.api.get_albums(5000, sort_by=sby, reverse=rev)
                        self._albums_list_cache[cache_key] = albums
                        self.call_from_thread(self._render_albums, albums)
            elif view == "artists":
                if q:
                    artists = self.api.search_artists(q)
                    self.call_from_thread(self._render_artists, artists, f"Artists • Search: \"{q}\" ({len(artists)})")
                else:
                    rev = sort_mode in ("newest", "title_desc")
                    artists = self.api.get_artists(5000, sort_by="name", reverse=rev)
                    self.call_from_thread(self._render_artists, artists)
            elif view == "playlists":
                playlists = self.api.get_playlists()
                try:
                    save_library_cache("playlists", [asdict(p) for p in playlists])
                except Exception:
                    pass
                if ql:
                    playlists = [p for p in playlists if ql in p.name.lower()]
                    self.call_from_thread(self._render_playlists, playlists, f"Playlists • Filter: \"{q}\" ({len(playlists)})")
                else:
                    self.call_from_thread(self._render_playlists, playlists)
        except Exception as exc:
            self.call_from_thread(self._set_status, f"[{C.pink}]Error: {exc}[/]")

    def _reset_table(self, columns: list[str]) -> DataTable:
        table = self.query_one("#content-table", DataTable)
        table.clear(columns=True)
        for col in columns:
            table.add_column(col)
        self.rows_meta.clear()
        self.current_tracks.clear()
        self.playback_context.clear()
        self._list_marker_row = -1
        self._row_numbers.clear()
        return table

    def _render_folder(self, res) -> None:
        title = f"Folders  •  {res.path}"
        self.query_one("#view-title", Static).update(title)
        table = self._reset_table(["#", "Title / Folder", "Artist", "Album", "Time", "♥"])

        if self.folder_stack or (res.path and res.path not in ("$home", "/")):
            table.add_row("..", "↰  .. (Parent Folder)", "", "", "", "")
            self.rows_meta.append(("parent", None))

        for f in res.folders:
            info = f"{f.trackcount} tracks" if f.trackcount else f"{f.foldercount} folders"
            table.add_row("▤", f"{f.name}/", info, "", "", "")
            self.rows_meta.append(("folder", f))

        self.current_tracks = list(res.tracks)
        self.playback_context = list(res.tracks)
        for i, t in enumerate(res.tracks, start=1):
            fav = "♥" if t.is_favorite else ""
            table.add_row(self._track_marker(t, i), t.title, t.artists, t.album, fmt_time(t.duration), fav)
            self.rows_meta.append(("track", t))
            self._row_numbers[table.row_count - 1] = str(i)
            if self._is_current_track(t):
                self._list_marker_row = table.row_count - 1

        self._set_status(f"{len(res.folders)} folders, {len(res.tracks)} tracks  •  j/k: Move  l/Enter: Open/Play  h: Up  s: Sort")

    def _track_badges(self, track: Track) -> str:
        fav = "♥" if track.is_favorite else ""
        local = "↓" if resolve_local_path(track.filepath, self.cfg.local_music_dir) is not None else ""
        return f"{fav}{local}"

    def _set_bm_selected(self, selected: bool) -> None:
        self._bm_selected = selected and (self._bm_item is not None)
        bm = self.query_one("#best-match-header", Container)
        table = self.query_one("#content-table", DataTable)
        if self._bm_selected:
            bm.add_class("--selected")
            table.show_cursor = False
        else:
            bm.remove_class("--selected")
            table.show_cursor = True

    def _activate_best_match(self) -> None:
        kind, obj = self._bm_kind, self._bm_item
        if obj is None:
            return
        self._last_nav_activate = time.monotonic()
        self._set_bm_selected(False)
        if kind == "artist" and isinstance(obj, Artist):
            self.last_search_query = ""
            self.artist_tab = "songs"
            self.artist_sort_mode = "popularity"
            self.subview_stack.append(("artist", obj.artisthash))
            self._load_current_view()
        elif kind == "album" and isinstance(obj, Album):
            self.last_search_query = ""
            self.subview_stack.append(("album", obj.albumhash))
            self._load_current_view()
        elif kind == "track" and isinstance(obj, Track):
            ctx = [obj] + [t for t in self.current_tracks if t.trackhash != obj.trackhash]
            self.player.play_tracks(ctx, start_index=0)
            self._set_status(f"Playing: {obj.title} — {obj.artists}")

    def _render_top_search(self, query: str, res: TopSearchResult) -> None:
        self.query_one("#view-title", Static).update(f"Search: \"{query}\"")

        table = self._reset_table(["#", "Title / Match", "Artist / Info", "Album / Type", "Time", "♥"])
        self.current_tracks = list(res.tracks)
        self.playback_context = list(res.tracks)

        # Compact, selectable Best Match header card with artwork (no duplicate row in table)
        bm_header = self.query_one("#best-match-header", Container)
        self._bm_kind = res.top_kind
        self._bm_item = res.top_item
        if res.top_item is not None:
            bm_header.add_class("visible")
            bm_cover = self.query_one("#best-match-cover", Static)
            bm_badge = self.query_one("#best-match-badge", Static)
            bm_title = self.query_one("#best-match-title", Static)
            bm_sub = self.query_one("#best-match-sub", Static)
            bm_hint = self.query_one("#best-match-hint", Static)

            if res.top_kind == "artist" and isinstance(res.top_item, Artist):
                a = res.top_item
                ckey = f"bm:artist:{a.artisthash or a.name}"
                fallback = Text("\n  ♪\n", style=f"bold {C.accent}")
                bm_badge.update("★ BEST MATCH · ARTIST")
                bm_title.update(a.name)
                bm_sub.update(f"{a.trackcount} songs · {a.albumcount} albums")
                bm_hint.update("Enter/l: Open Artist  •  j: Tracks below")
            elif res.top_kind == "album" and isinstance(res.top_item, Album):
                alb = res.top_item
                ckey = f"bm:album:{alb.albumhash or alb.title}"
                fallback = Text("\n  ◎\n", style=f"bold {C.accent}")
                bm_badge.update("★ BEST MATCH · ALBUM")
                bm_title.update(alb.title)
                yr = fmt_year(alb.date)
                bm_sub.update(f"{alb.artists}" + (f" · {yr}" if yr else ""))
                bm_hint.update("Enter/l: Open Album  •  j: Tracks below")
            elif res.top_kind == "track" and isinstance(res.top_item, Track):
                t = res.top_item
                ckey = f"bm:track:{t.trackhash or t.title}"
                fallback = Text("\n  ♫\n", style=f"bold {C.accent}")
                bm_badge.update("★ BEST MATCH · TRACK")
                bm_title.update(t.title)
                dur = fmt_time(t.duration)
                bm_sub.update(f"{t.artists}" + (f" · {t.album}" if t.album else "") + f" · {dur}")
                bm_hint.update("Enter/l: Play  •  a: Queue  A: Playlist  d: Download  •  j: More")
            else:
                ckey = "bm:none"
                fallback = Text("\n  ♪\n", style=f"bold {C.accent}")

            art_text = self._cover_text(ckey, res.top_image_bytes, 8, 4) if res.top_image_bytes else None
            bm_cover.update(art_text if art_text is not None else fallback)
            self._set_bm_selected(True)
        else:
            self._set_bm_selected(False)
            bm_header.remove_class("visible")

        # Tracks section (right under Best Match card)
        if res.tracks:
            for i, t in enumerate(res.tracks, start=1):
                table.add_row(
                    self._track_marker(t, i),
                    t.title,
                    t.artists,
                    t.album,
                    fmt_time(t.duration),
                    self._track_badges(t),
                )
                self.rows_meta.append(("track", t))
                self._row_numbers[table.row_count - 1] = str(i)
                if self._is_current_track(t):
                    self._list_marker_row = table.row_count - 1

        # Albums section
        if res.albums:
            table.add_row("", Text("── Albums ──", style=f"bold {C.muted}"), "", "", "", "")
            self.rows_meta.append(("header", None))
            for alb in res.albums[:12]:
                table.add_row("◎", alb.title, alb.artists, "Album", fmt_year(alb.date), "")
                self.rows_meta.append(("album", alb))

        # Artists section
        if res.artists:
            table.add_row("", Text("── Artists ──", style=f"bold {C.muted}"), "", "", "", "")
            self.rows_meta.append(("header", None))
            for a in res.artists[:12]:
                table.add_row("♪", a.name, f"{a.trackcount} tracks · {a.albumcount} albums", "Artist", "", "")
                self.rows_meta.append(("artist", a))

        self._set_status(f"Search \"{query}\"  •  Enter/l: Open/Play  j/k: Navigate  a: Queue  A: Playlist  d: Download  Esc: Clear")

    def _render_tracks(
        self,
        title: str,
        tracks: list[Track],
        has_back: bool,
        playback_tracks: list[Track] | None = None,
    ) -> None:
        self.query_one("#view-title", Static).update(title)
        table = self._reset_table(["#", "Title", "Artist", "Album", "Time", "♥"])
        if has_back:
            table.add_row("..", "↰  .. (Back)", "", "", "", "")
            self.rows_meta.append(("parent", None))
        self.current_tracks = list(tracks)
        self.playback_context = list(playback_tracks) if playback_tracks is not None else list(tracks)
        for i, t in enumerate(tracks, start=1):
            table.add_row(self._track_marker(t, i), t.title, t.artists, t.album, fmt_time(t.duration), self._track_badges(t))
            self.rows_meta.append(("track", t))
            self._row_numbers[table.row_count - 1] = str(i)
            if self._is_current_track(t):
                self._list_marker_row = table.row_count - 1
        self._set_status(f"{len(tracks)} tracks  •  Enter/l: Play  a: Queue  A: Playlist  d: Download  f: Fav  s: Sort  /: Search")

    def _sort_albums_list(self, albums: list[Album], mode: str) -> list[Album]:
        if mode in ("oldest", "release_asc"):
            return sorted(albums, key=lambda a: (a.date or 9999999999, a.title.lower()))
        if mode == "title_asc":
            return sorted(albums, key=lambda a: a.title.lower())
        if mode == "title_desc":
            return sorted(albums, key=lambda a: a.title.lower(), reverse=True)
        if mode == "duration_asc":
            return sorted(albums, key=lambda a: a.duration)
        if mode == "duration_desc":
            return sorted(albums, key=lambda a: a.duration, reverse=True)
        # popularity / newest / release_desc / default -> newest release first
        return sorted(albums, key=lambda a: (a.date, a.title.lower()), reverse=True)

    def _render_artist_page(self, page: ArtistPage) -> None:
        header = self.query_one("#artist-header", Container)
        header.add_class("visible")

        cover = self.query_one("#artist-cover", Static)
        cover_key = f"artist:{page.artist.artisthash or page.image or page.artist.name}"
        art_text = self._cover_text(cover_key, page.image_bytes, 16, 8)
        cover.update(art_text if art_text is not None else Text("\n\n   ♪\n", style=f"bold {C.accent}"))

        self.query_one("#artist-name", Static).update(page.artist.name)
        parts = [f"{len(page.tracks)} songs"]
        if page.albums:
            parts.append(f"{len(page.albums)} albums")
        if page.singles:
            parts.append(f"{len(page.singles)} singles")
        if page.duration:
            parts.append(fmt_total_duration(page.duration))
        if page.genres:
            parts.append(", ".join(page.genres))
        self.query_one("#artist-stats", Static).update("  •  ".join(parts))

        tab_defs = [
            ("songs", f"Songs ({len(page.tracks)})"),
            ("albums", f"Albums ({len(page.albums)})"),
            ("singles", f"Singles & EPs ({len(page.singles)})"),
        ]
        for key, label in tab_defs:
            w = self.query_one(f"#atab-{key}", Static)
            w.update(label)
            if self.artist_tab == key:
                w.add_class("--active")
            else:
                w.remove_class("--active")

        q = self.last_search_query.strip()
        ql = q.lower()
        self._update_sort_badge()

        if self.artist_tab == "songs":
            tracks = sort_tracks(page.tracks, self.artist_sort_mode)
            full_tracks = tracks
            if ql:
                tracks = [t for t in tracks if ql in t.title.lower() or ql in t.album.lower() or ql in t.artists.lower()]
            title = f"Artist • {page.artist.name} • Filter: \"{q}\" ({len(tracks)})" if ql else f"Artist • {page.artist.name}"
            self.query_one("#view-title", Static).update(title)
            table = self._reset_table(["#", "Title", "Album", "Year", "Time", "♥"])
            table.add_row("..", "↰  .. (Back)", "", "", "", "")
            self.rows_meta.append(("parent", None))
            self.current_tracks = list(tracks)
            self.playback_context = list(full_tracks)
            for i, t in enumerate(tracks, start=1):
                fav = "♥" if t.is_favorite else ""
                table.add_row(self._track_marker(t, i), t.title, t.album, fmt_year(t.date), fmt_time(t.duration), fav)
                self.rows_meta.append(("track", t))
                self._row_numbers[table.row_count - 1] = str(i)
                if self._is_current_track(t):
                    self._list_marker_row = table.row_count - 1
            self._set_status(f"{len(tracks)} songs  •  v: Switch tab  s: Sort  Enter/l: Play  a: Queue  f: Fav  /: Filter")
        else:
            is_singles = self.artist_tab == "singles"
            src = page.singles if is_singles else page.albums
            items = self._sort_albums_list(src, self.artist_sort_mode)
            if ql:
                items = [a for a in items if ql in a.title.lower()]
            kind_lbl = "Singles & EPs" if is_singles else "Albums"
            title = f"Artist • {page.artist.name} • {kind_lbl}" + (f" • Filter: \"{q}\"" if ql else "")
            self.query_one("#view-title", Static).update(title)
            table = self._reset_table(["#", "Single / EP" if is_singles else "Album", "Year", "Tracks", "Duration"])
            table.add_row("..", "↰  .. (Back)", "", "", "")
            self.rows_meta.append(("parent", None))
            for i, a in enumerate(items, start=1):
                table.add_row(str(i), a.title, fmt_year(a.date), str(a.trackcount), fmt_time(a.duration))
                self.rows_meta.append(("album", a))
            self._set_status(f"{len(items)} {kind_lbl.lower()}  •  v: Switch tab  s: Sort  Enter/l: Open  /: Filter")

    def on_click(self, event: events.Click) -> None:
        widget = event.widget
        if widget and widget.id and widget.id.startswith("atab-") and self._in_artist_view():
            tab = widget.id[5:]
            if tab in ("songs", "albums", "singles") and tab != self.artist_tab:
                self.artist_tab = tab
                self.last_search_query = ""
                self._load_current_view()
            return
        cur = widget
        while cur is not None:
            if getattr(cur, "id", None) == "best-match-header":
                if self._bm_item is not None:
                    self._activate_best_match()
                return
            cur = getattr(cur, "parent", None)
        if self._in_album_grid():
            cur = widget
            while cur is not None:
                cid = getattr(cur, "id", None) or ""
                if cid.startswith("albcard-"):
                    try:
                        idx = int(cid[len("albcard-") :])
                    except ValueError:
                        return
                    if idx == self._album_grid_index:
                        self._open_selected_album_grid()
                    else:
                        self._set_album_grid_index(idx, scroll=False)
                    return
                cur = getattr(cur, "parent", None)

    def action_next_artist_tab(self) -> None:
        if self.current_view == "albums" and not self.subview_stack:
            self.albums_view_mode = "list" if self.albums_view_mode == "grid" else "grid"
            self._load_current_view()
            return
        if not self._in_artist_view():
            return
        tabs = ["songs", "albums", "singles"]
        self.artist_tab = tabs[(tabs.index(self.artist_tab) + 1) % len(tabs)]
        self.last_search_query = ""
        self._load_current_view()

    def action_prev_artist_tab(self) -> None:
        if self.current_view == "albums" and not self.subview_stack:
            self.albums_view_mode = "list" if self.albums_view_mode == "grid" else "grid"
            self._load_current_view()
            return
        if not self._in_artist_view():
            return
        tabs = ["songs", "albums", "singles"]
        self.artist_tab = tabs[(tabs.index(self.artist_tab) - 1) % len(tabs)]
        self.last_search_query = ""
        self._load_current_view()

    def _render_album_header(self, album: Album, tracks: list[Track], offline: bool = False) -> None:
        self._album_grid_gen += 1
        self.query_one("#album-grid", VerticalScroll).remove_class("visible")
        self.query_one("#content-table", DataTable).remove_class("hidden")
        header = self.query_one("#album-header", Container)
        header.add_class("visible")
        cover = self.query_one("#album-detail-cover", Static)
        ckey = f"album:{album.albumhash or album.title}"
        cached = self.cover_cache.get(ckey)
        if cached:
            art = self._cover_text(ckey, cached, 16, 8)
            cover.update(art if art is not None else Text("\n\n   ◎\n", style=f"bold {C.accent}"))
        else:
            cover.update(Text("\n\n   ◎\n", style=f"bold {C.accent}"))
            self._fetch_album_header_cover(album, offline)

        self.query_one("#album-detail-title", Static).update(album.title)
        self.query_one("#album-detail-artist", Static).update(album.artists)
        parts: list[str] = []
        yr = fmt_year(album.date) if album.date and album.date < 3000 else ""
        if yr:
            parts.append(yr)
        parts.append(f"{len(tracks)} track{'s' if len(tracks) != 1 else ''}")
        total_dur = album.duration or sum(t.duration for t in tracks)
        if total_dur:
            parts.append(fmt_total_duration(total_dur))
        if offline:
            parts.append("Offline")
        self.query_one("#album-detail-stats", Static).update("  •  ".join(parts))
        self.query_one("#album-detail-hint", Static).update("Enter/l: Play  •  a: Queue  •  A: Playlist  •  d: Download  •  h: Back")

    @work(thread=True, exclusive=False)
    def _fetch_album_header_cover(self, album: Album, offline: bool) -> None:
        ckey = f"album:{album.albumhash or album.title}"
        raw = self.cover_cache.get(ckey)
        if not raw:
            try:
                if offline or album.albumhash.startswith("local_album:"):
                    raw = extract_local_cover_bytes(album.image)
                else:
                    raw = self.api.get_album_cover_bytes(album)
            except Exception:
                raw = b""
            if raw:
                self.cover_cache[ckey] = raw
        if not raw:
            return
        self.call_from_thread(self._apply_album_header_cover, album.albumhash, ckey, raw)

    def _apply_album_header_cover(self, albumhash: str, ckey: str, raw: bytes) -> None:
        if not self._in_album_view() or self.subview_stack[-1][1] != albumhash:
            return
        art = self._cover_text(ckey, raw, 16, 8)
        if art is not None:
            try:
                self.query_one("#album-detail-cover", Static).update(art)
            except Exception:
                pass

    def _album_placeholder_art(self, cols: int, rows: int) -> Text:
        t = Text()
        mid = rows // 2
        for r in range(rows):
            if r == mid:
                line = "◎".center(cols)
                t.append(line, style=f"bold {C.dim}")
            else:
                t.append(" " * cols)
            if r < rows - 1:
                t.append("\n")
        return t

    def _trunc(self, s: str, width: int) -> str:
        s = (s or "").replace("\n", " ").strip()
        if width <= 1:
            return s[:1]
        return s if len(s) <= width else s[: width - 1] + "…"

    def _render_album_grid(self, albums: list[Album], title: str | None = None, force_width: int = 0) -> None:
        if not self._in_album_grid():
            return
        self._album_grid_gen += 1
        gen = self._album_grid_gen
        self._album_grid_items = list(albums)
        for a in albums:
            self._album_cache[a.albumhash] = a
        if self._album_grid_index >= len(albums):
            self._album_grid_index = max(0, len(albums) - 1)
        if self._album_grid_index < 0:
            self._album_grid_index = 0

        display_title = title or f"Albums ({len(albums)})"
        self._album_grid_title = display_title
        self.query_one("#view-title", Static).update(display_title)

        table = self.query_one("#content-table", DataTable)
        table.add_class("hidden")
        grid = self.query_one("#album-grid", VerticalScroll)
        grid.add_class("visible")

        avail_w = force_width or self.query_one("#content-split", Horizontal).size.width
        if avail_w <= 0:
            avail_w = max(40, self.size.width - 26)
        self._album_grid_last_width = avail_w
        usable_w = max(20, avail_w - 4)

        # Pick responsive card width & column count (works from narrow panes to ultrawide)
        if usable_w < 34:
            cols = 1
            card_w = min(28, usable_w - 1)
        elif usable_w < 54:
            cols = 2
            card_w = max(18, (usable_w - 2) // 2)
        else:
            target_card_w = 22
            cols = max(2, min(6, usable_w // target_card_w))
            card_w = max(18, (usable_w - cols) // cols)

        inner_w = max(12, card_w - 4)  # border (2) + horizontal padding (2)
        cover_cols = inner_w
        cover_rows = max(4, min(9, round(cover_cols * 0.45)))
        self._album_grid_cols = cols

        grid.remove_children()
        placeholder = self._album_placeholder_art(cover_cols, cover_rows)

        if not albums:
            grid.mount(Static("No albums found.", classes="album-card-meta"))
            self._set_status("0 albums  •  v: List view  /: Search  s: Sort")
            return

        # Mount cards in rows (cap DOM mount at 60 cards for instant navigation)
        visible_albums = albums[:60]
        self._album_grid_items = visible_albums
        rows_widgets: list[Horizontal] = []
        for r_start in range(0, len(visible_albums), cols):
            chunk = visible_albums[r_start : r_start + cols]
            cards: list[Vertical] = []
            for offset, alb in enumerate(chunk):
                idx = r_start + offset
                ckey = f"album:{alb.albumhash or alb.title}"
                gkey = (ckey, cover_cols, cover_rows)
                if self.kitty_images and gkey in self._kitty_grid_sent:
                    art = kitty_placeholder(self._kitty_grid_sent[gkey], cover_cols, cover_rows)
                else:
                    cached = self.cover_cache.get(ckey)
                    art = render_cover_art(cached, cols=cover_cols, rows=cover_rows) if (cached and not self.kitty_images) else None
                cover_w = Static(art if (art is not None and art.plain) else placeholder, id=f"albcover-{idx}", classes="album-card-cover")
                yr = fmt_year(alb.date) if alb.date and alb.date < 3000 else ""
                meta_parts = [p for p in (yr, f"{alb.trackcount} trk" if alb.trackcount > 0 else "") if p]
                title_w = Static(self._trunc(alb.title, inner_w), classes="album-card-title")
                artist_w = Static(self._trunc(alb.artists, inner_w), classes="album-card-artist")
                meta_w = Static(self._trunc(" • ".join(meta_parts), inner_w), classes="album-card-meta")

                card = Vertical(cover_w, title_w, artist_w, meta_w, id=f"albcard-{idx}", classes="album-card")
                card.styles.width = card_w
                if idx == self._album_grid_index:
                    card.add_class("--selected")
                cards.append(card)
            rows_widgets.append(Horizontal(*cards, classes="album-grid-row"))

        grid.mount(*rows_widgets)
        extra = f" (showing {len(visible_albums)}/{len(albums)} — /: search)" if len(albums) > len(visible_albums) else ""
        self._set_status(
            f"{len(albums)} albums{extra}  •  hjkl: Move  Enter: Open  v: List view  /: Search  s: Sort"
        )
        self._load_album_grid_covers(gen, list(visible_albums), cover_cols, cover_rows, self._album_grid_index)

    def _set_album_grid_index(self, new_idx: int, scroll: bool = True) -> None:
        items = self._album_grid_items
        if not items:
            return
        new_idx = max(0, min(len(items) - 1, new_idx))
        old_idx = self._album_grid_index
        self._album_grid_index = new_idx
        if old_idx != new_idx:
            try:
                self.query_one(f"#albcard-{old_idx}", Vertical).remove_class("--selected")
            except Exception:
                pass
        try:
            card = self.query_one(f"#albcard-{new_idx}", Vertical)
            card.add_class("--selected")
            if scroll:
                card.scroll_visible(animate=False)
        except Exception:
            pass

    def _open_selected_album_grid(self) -> None:
        if not self._album_grid_items:
            return
        idx = max(0, min(len(self._album_grid_items) - 1, self._album_grid_index))
        alb = self._album_grid_items[idx]
        if alb.albumhash:
            self._last_nav_activate = time.monotonic()
            self._album_cache[alb.albumhash] = alb
            self.subview_stack.append(("album", alb.albumhash))
            self.last_search_query = ""
            self._load_current_view()

    @work(thread=True, exclusive=True, group="album_grid_covers")
    def _load_album_grid_covers(
        self,
        gen: int,
        albums: list[Album],
        cover_cols: int,
        cover_rows: int,
        focus_idx: int,
    ) -> None:
        # Prioritize cards near the current cursor first so visible covers pop in right away.
        order = sorted(range(len(albums)), key=lambda i: abs(i - focus_idx))
        for idx in order:
            if not self.is_running or gen != self._album_grid_gen:
                return
            alb = albums[idx]
            ckey = f"album:{alb.albumhash or alb.title}"
            gkey = (ckey, cover_cols, cover_rows)
            if self.kitty_images and gkey in self._kitty_grid_sent:
                continue
            raw = self.cover_cache.get(ckey)
            if raw is None:
                try:
                    if self._offline_mode or alb.albumhash.startswith("local_album:"):
                        raw = extract_local_cover_bytes(alb.image)
                    else:
                        raw = self.api.get_album_cover_bytes(alb)
                except Exception:
                    raw = b""
                if raw:
                    self.cover_cache[ckey] = raw
            if not raw:
                continue
            if self.kitty_images:
                image_id = self._kitty_grid_cover_id(ckey, cover_cols, cover_rows)
                payload = kitty_image_payload(raw, image_id, cover_cols, cover_rows)
                if payload and self.is_running and gen == self._album_grid_gen:
                    self.call_from_thread(
                        self._update_album_card_kitty, gen, idx, gkey, image_id, payload, cover_cols, cover_rows
                    )
                continue
            art = render_cover_art(raw, cols=cover_cols, rows=cover_rows)
            if art is not None and art.plain:
                if not self.is_running or gen != self._album_grid_gen:
                    return
                self.call_from_thread(self._update_album_card_cover, gen, idx, art)

    def _update_album_card_kitty(
        self,
        gen: int,
        idx: int,
        gkey: tuple[str, int, int],
        image_id: int,
        payload: str,
        cols: int,
        rows: int,
    ) -> None:
        if gen != self._album_grid_gen or not self._in_album_grid():
            return
        art = self._apply_kitty_grid_cover(gkey, image_id, payload, cols, rows)
        if art is None:
            return
        try:
            self.query_one(f"#albcover-{idx}", Static).update(art)
        except Exception:
            pass

    def _update_album_card_cover(self, gen: int, idx: int, art: Text) -> None:
        if gen != self._album_grid_gen or not self._in_album_grid():
            return
        try:
            self.query_one(f"#albcover-{idx}", Static).update(art)
        except Exception:
            pass

    def _render_albums(self, albums: list[Album], title: str | None = None) -> None:
        for a in albums:
            self._album_cache[a.albumhash] = a
        if self.albums_view_mode == "grid" and self.current_view == "albums" and not self.subview_stack:
            self._render_album_grid(albums, title)
            return
        self.query_one("#album-grid", VerticalScroll).remove_class("visible")
        self.query_one("#content-table", DataTable).remove_class("hidden")
        self.query_one("#view-title", Static).update(title or f"Albums ({len(albums)})")
        table = self._reset_table(["#", "Album", "Artist", "Tracks", "Duration"])
        for i, a in enumerate(albums, start=1):
            table.add_row(str(i), a.title, a.artists, str(a.trackcount), fmt_time(a.duration))
            self.rows_meta.append(("album", a))
        self._set_status(f"{len(albums)} albums  •  Enter/l: Open album  v: Cover grid  /: Search  s: Sort")

    def _render_artists(self, artists: list[Artist], title: str | None = None) -> None:
        self.query_one("#view-title", Static).update(title or f"Artists ({len(artists)})")
        table = self._reset_table(["#", "Artist", "Albums", "Tracks"])
        for i, a in enumerate(artists, start=1):
            table.add_row(str(i), a.name, str(a.albumcount), str(a.trackcount))
            self.rows_meta.append(("artist", a))
        self._set_status(f"{len(artists)} artists  •  Enter/l: Open artist  /: Search artists  s: Sort")

    def _render_playlists(self, playlists: list[Playlist], title: str | None = None) -> None:
        self.query_one("#view-title", Static).update(title or f"Playlists ({len(playlists)})")
        table = self._reset_table(["#", "Playlist", "Tracks", "Duration"])
        for i, p in enumerate(playlists, start=1):
            self._playlist_names[p.id] = p.name
            table.add_row(str(i), p.name, str(p.count), fmt_time(p.duration))
            self.rows_meta.append(("playlist", p))
        self._set_status(f"{len(playlists)} playlists  •  Enter/l: Open playlist  /: Filter playlists")

    def _render_queue(self) -> None:
        q = self.last_search_query.strip()
        ql = q.lower()
        base_title = f"Now Playing & Queue ({len(self.player.queue)} tracks)"
        if self.player.shuffle:
            base_title += f"  •  [{C.accent}]Shuffled[/]"
        title = f"Queue • Filter: \"{q}\"" if q else base_title
        self.query_one("#view-title", Static).update(title)
        table = self._reset_table(["#", "Title", "Artist", "Time", "♥"])
        self.current_tracks = list(self.player.queue)
        self.playback_context = list(self.player.queue)
        self._queue_marker_index = self.player.index
        self._row_numbers = {}
        self._list_marker_row = -1
        display = self.player.queue_display()
        for pos, (qidx, t) in enumerate(display, start=1):
            if ql and ql not in t.title.lower() and ql not in t.artists.lower() and ql not in t.album.lower():
                continue
            row_idx = len(self.rows_meta)
            self._row_numbers[row_idx] = str(pos)
            is_cur = qidx == self.player.index
            if is_cur:
                self._list_marker_row = row_idx
            marker = Text("▶", style=f"bold {C.green}") if is_cur else str(pos)
            fav = "♥" if t.is_favorite else ""
            table.add_row(marker, t.title, t.artists, fmt_time(t.duration), fav)
            self.rows_meta.append(("track", t))
        self._update_queue_now_playing()
        self._set_status(f"{len(self.rows_meta)} tracks in queue  •  Enter/l: Play  A: Go to Album  R: Go to Artist  f: Fav  /: Filter")

    def _activate_row(self) -> None:
        table = self.query_one("#content-table", DataTable)
        if not self.rows_meta:
            return
        idx = table.cursor_row
        if not (0 <= idx < len(self.rows_meta)):
            return
        kind, obj = self.rows_meta[idx]

        if kind == "parent":
            self._go_back()
        elif kind == "folder" and isinstance(obj, Folder):
            self.folder_stack.append(self.current_folder_path)
            self.current_folder_path = obj.path
            self._load_current_view()
        elif kind == "album" and isinstance(obj, Album):
            self.last_search_query = ""
            self.subview_stack.append(("album", obj.albumhash))
            self._load_current_view()
        elif kind == "artist" and isinstance(obj, Artist):
            self.last_search_query = ""
            self.artist_tab = "songs"
            self.artist_sort_mode = "popularity"
            self.subview_stack.append(("artist", obj.artisthash))
            self._load_current_view()
        elif kind == "playlist" and isinstance(obj, Playlist):
            self.last_search_query = ""
            self._playlist_names[obj.id] = obj.name
            self.subview_stack.append(("playlist", obj.id))
            self._load_current_view()
        elif kind == "track" and isinstance(obj, Track):
            ctx = self.playback_context or self.current_tracks
            try:
                t_idx = next(i for i, t in enumerate(ctx) if t is obj)
            except StopIteration:
                try:
                    t_idx = ctx.index(obj)
                except ValueError:
                    ctx = self.current_tracks
                    try:
                        t_idx = ctx.index(obj)
                    except ValueError:
                        t_idx = 0
            self.player.play_tracks(ctx, start_index=t_idx)
            self._set_status(f"Playing: {obj.title} — {obj.artists}")
            if self.current_view == "queue":
                self._render_queue()

    def _go_back(self) -> bool:
        if self.subview_stack:
            self.subview_stack.pop()
            self._load_current_view()
            return True
        if self.current_view == "folders":
            if self.folder_stack:
                self.current_folder_path = self.folder_stack.pop()
                self._load_current_view()
                return True
            if self.current_folder_path not in ("$home", "/", ""):
                parent = os.path.dirname(self.current_folder_path.rstrip("/")) or "$home"
                self.current_folder_path = parent
                self._load_current_view()
                return True
        return False

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if (time.monotonic() - self._last_nav_activate) < 0.45:
            event.stop()
            event.prevent_default()
            return
        if self._in_album_grid():
            event.stop()
            event.prevent_default()
            self._open_selected_album_grid()
            return
        if self._bm_selected and self._bm_item is not None:
            event.stop()
            event.prevent_default()
            self._activate_best_match()
            return
        self._activate_row()

    def _move_table_by(self, table: DataTable, delta: int) -> None:
        if table.row_count <= 0:
            return
        target = max(0, min(table.row_count - 1, table.cursor_row + delta))
        table.move_cursor(row=target, animate=False)

    def _table_visible_rows(self, table: DataTable) -> int:
        header_h = 1 if table.show_header else 0
        return max(1, table.size.height - header_h)

    def on_key(self, event: events.Key) -> None:
        if event.key == "ctrl+l":
            event.stop()
            self._pending_key = ""
            self.action_toggle_lyrics()
            return

        search_bar = self.query_one("#search-bar", Input)
        if search_bar.has_focus:
            self._pending_key = ""
            if event.key == "escape":
                event.stop()
                search_bar.remove_class("visible")
                if self.last_search_query:
                    self.last_search_query = ""
                    search_bar.value = ""
                    self._load_current_view()
                self.query_one("#content-table", DataTable).focus()
            return

        # Support Vim-style :q / :wq / :q! / :wq! / :x to quit cleanly
        vim_cmd = getattr(self, "_vim_cmd", "")
        if vim_cmd:
            event.stop()
            if event.key == "escape":
                self._vim_cmd = ""
                self._set_status("")
                return
            if event.key == "backspace":
                self._vim_cmd = vim_cmd[:-1]
                self._set_status(self._vim_cmd)
                return
            if event.key == "enter":
                cmd = vim_cmd.strip().lower()
                self._vim_cmd = ""
                if cmd in (":q", ":q!", ":wq", ":wq!", ":x", ":quit", ":exit"):
                    self.action_quit_app()
                else:
                    self._set_status(f"Unknown command: {cmd}")
                return
            ch = event.character or ""
            if ch and ch.isprintable():
                self._vim_cmd = vim_cmd + ch
                self._set_status(self._vim_cmd)
            return
        if event.character == ":" and len(self.screen_stack) == 1:
            event.stop()
            self._pending_key = ""
            self._vim_cmd = ":"
            self._set_status(":")
            return

        if event.key in ("c", "ctrl+shift+c") and len(self.screen_stack) == 1:
            event.stop()
            self._pending_key = ""
            self.action_toggle_clip()
            return

        if event.key == "i" and len(self.screen_stack) == 1:
            event.stop()
            self._pending_key = ""
            self.action_show_settings()
            return

        # Clip controls while the clip is showing over the cover.
        if len(self.screen_stack) == 1 and self.clip_renderer.on:
            key = event.key
            nudge: float | None = None
            if key in (",", "comma"):
                nudge = -0.1
            elif key in (".", "full_stop"):
                nudge = 0.1
            elif key in ("{", "left_curly_bracket"):
                nudge = -1.0
            elif key in ("}", "right_curly_bracket"):
                nudge = 1.0
            if nudge is not None:
                event.stop()
                self._pending_key = ""
                self.clip_renderer.nudge(nudge)
                return
            if key == "u":
                event.stop()
                self._pending_key = ""
                self.clip_renderer.open_url_input()
                return
            if key == "C":
                event.stop()
                self._pending_key = ""
                self.clip_renderer.open_source_picker()
                return

        nav = self.query_one("#nav-list", ListView)
        table = self.query_one("#content-table", DataTable)
        now = time.monotonic()

        # Expire stale multi-key sequences (gg, ctrl+w ...)
        if self._pending_key and (now - self._pending_key_time > 0.7):
            self._pending_key = ""

        # Handle <C-w> window switching prefix
        if self._pending_key == "ctrl+w":
            self._pending_key = ""
            if event.key in ("h", "left"):
                event.stop()
                nav.focus()
                return
            if event.key in ("l", "right"):
                event.stop()
                table.focus()
                return
            if event.key in ("w", "ctrl+w"):
                event.stop()
                if nav.has_focus:
                    table.focus()
                else:
                    nav.focus()
                return

        if event.key == "ctrl+w":
            event.stop()
            self._pending_key = "ctrl+w"
            self._pending_key_time = now
            return

        # Direct pane focus (<C-h>)
        if event.key == "ctrl+h":
            event.stop()
            self._pending_key = ""
            nav.focus()
            return

        if nav.has_focus:
            if event.key == "g":
                event.stop()
                if self._pending_key == "g":
                    self._pending_key = ""
                    if len(nav.children) > 0:
                        nav.index = 0
                else:
                    self._pending_key = "g"
                    self._pending_key_time = now
                return
            self._pending_key = ""

            if event.key == "j":
                event.stop()
                nav.action_cursor_down()
            elif event.key == "k":
                event.stop()
                nav.action_cursor_up()
            elif event.key == "G":
                event.stop()
                if len(nav.children) > 0:
                    nav.index = len(nav.children) - 1
            elif event.key in ("D", "ctrl+d"):
                event.stop()
                if len(nav.children) > 0:
                    cur = nav.index or 0
                    nav.index = min(len(nav.children) - 1, cur + max(1, len(nav.children) // 2))
            elif event.key in ("U", "ctrl+u"):
                event.stop()
                if len(nav.children) > 0:
                    cur = nav.index or 0
                    nav.index = max(0, cur - max(1, len(nav.children) // 2))
            elif event.key == "l":
                event.stop()
                nav.action_select_cursor()
        elif self._in_album_grid():
            cols = max(1, self._album_grid_cols)
            count = len(self._album_grid_items)
            if event.key == "g":
                event.stop()
                if self._pending_key == "g":
                    self._pending_key = ""
                    self._set_album_grid_index(0)
                else:
                    self._pending_key = "g"
                    self._pending_key_time = now
                return
            self._pending_key = ""

            if event.key in ("l", "right"):
                event.stop()
                if count > 0 and (self._album_grid_index + 1) < count:
                    self._set_album_grid_index(self._album_grid_index + 1)
            elif event.key in ("h", "left"):
                event.stop()
                if self._album_grid_index % cols == 0:
                    nav.focus()
                else:
                    self._set_album_grid_index(self._album_grid_index - 1)
            elif event.key in ("j", "down"):
                event.stop()
                if count > 0:
                    self._set_album_grid_index(min(count - 1, self._album_grid_index + cols))
            elif event.key in ("k", "up"):
                event.stop()
                if count > 0:
                    self._set_album_grid_index(max(0, self._album_grid_index - cols))
            elif event.key == "G":
                event.stop()
                if count > 0:
                    self._set_album_grid_index(count - 1)
            elif event.key in ("D", "ctrl+d"):
                event.stop()
                if count > 0:
                    self._set_album_grid_index(min(count - 1, self._album_grid_index + cols * 2))
            elif event.key in ("U", "ctrl+u"):
                event.stop()
                if count > 0:
                    self._set_album_grid_index(max(0, self._album_grid_index - cols * 2))
            elif event.key == "enter":
                event.stop()
                self._open_selected_album_grid()
            elif event.key in ("ctrl+o", "backspace"):
                event.stop()
                nav.focus()
            elif event.key == "escape" and self.last_search_query:
                event.stop()
                self.last_search_query = ""
                search_bar.value = ""
                self._load_current_view()
        elif table.has_focus:
            if self._bm_selected and self._bm_item is not None:
                if event.key in ("j", "down"):
                    event.stop()
                    self._pending_key = ""
                    self._set_bm_selected(False)
                    if table.row_count > 0:
                        table.move_cursor(row=0, animate=False)
                    return
                if event.key in ("enter", "l"):
                    event.stop()
                    event.prevent_default()
                    self._pending_key = ""
                    self._activate_best_match()
                    return
                if event.key == "h":
                    event.stop()
                    self._pending_key = ""
                    self._set_bm_selected(False)
                    nav.focus()
                    return
                if event.key == "G":
                    event.stop()
                    self._pending_key = ""
                    self._set_bm_selected(False)
                    if table.row_count > 0:
                        table.move_cursor(row=table.row_count - 1, animate=False)
                    return
                if event.key in ("a", "A", "d") and self._bm_kind == "track" and isinstance(self._bm_item, Track):
                    event.stop()
                    self._pending_key = ""
                    if event.key == "a":
                        self.player.enqueue(self._bm_item)
                        self._set_status(f"Queued: {self._bm_item.title} — {self._bm_item.artists}")
                    elif event.key == "A":
                        self._open_playlist_picker(self._bm_item)
                    elif event.key == "d":
                        self._download_track_worker(self._bm_item)
                    return

            if event.key == "g":
                event.stop()
                if self._pending_key == "g":
                    self._pending_key = ""
                    if self._bm_item is not None and self.query_one("#best-match-header", Container).has_class("visible"):
                        self._set_bm_selected(True)
                    elif table.row_count > 0:
                        table.move_cursor(row=0, animate=False)
                else:
                    self._pending_key = "g"
                    self._pending_key_time = now
                return
            self._pending_key = ""

            if event.key == "j":
                event.stop()
                table.action_cursor_down()
            elif event.key in ("k", "up"):
                if (
                    table.cursor_row == 0
                    and self._bm_item is not None
                    and self.query_one("#best-match-header", Container).has_class("visible")
                ):
                    event.stop()
                    self._set_bm_selected(True)
                    return
                if event.key == "k":
                    event.stop()
                    table.action_cursor_up()
            elif event.key == "G":
                event.stop()
                if table.row_count > 0:
                    table.move_cursor(row=table.row_count - 1, animate=False)
            elif event.key in ("D", "ctrl+d"):
                event.stop()
                half = max(1, self._table_visible_rows(table) // 2)
                self._move_table_by(table, half)
            elif event.key in ("U", "ctrl+u"):
                event.stop()
                half = max(1, self._table_visible_rows(table) // 2)
                self._move_table_by(table, -half)
            elif event.key == "ctrl+f":
                event.stop()
                table.action_page_down()
            elif event.key == "ctrl+b":
                event.stop()
                table.action_page_up()
            elif event.key == "ctrl+e":
                event.stop()
                table.scroll_down(animate=False)
            elif event.key == "ctrl+y":
                event.stop()
                table.scroll_up(animate=False)
            elif event.key == "H":
                event.stop()
                if table.row_count > 0:
                    top_row = max(0, min(table.row_count - 1, int(table.scroll_offset.y)))
                    table.move_cursor(row=top_row, animate=False)
            elif event.key == "M":
                event.stop()
                if table.row_count > 0:
                    vis = self._table_visible_rows(table)
                    mid_row = max(0, min(table.row_count - 1, int(table.scroll_offset.y) + vis // 2))
                    table.move_cursor(row=mid_row, animate=False)
            elif event.key == "l":
                event.stop()
                self._activate_row()
            elif event.key == "h":
                event.stop()
                if not self._go_back():
                    nav.focus()
            elif event.key in ("ctrl+o", "backspace"):
                event.stop()
                self._go_back()
            elif event.key == "escape" and self.last_search_query:
                event.stop()
                self.last_search_query = ""
                search_bar.value = ""
                self._load_current_view()

    def action_open_sort(self) -> None:
        cur = self.artist_sort_mode if self._in_artist_view() else self.cfg.sort_mode
        self.push_screen(SortModal(cur), self._apply_sort_mode)

    def _apply_sort_mode(self, mode: str | None) -> None:
        if not mode:
            return
        if self._in_artist_view():
            if mode == self.artist_sort_mode:
                return
            self.artist_sort_mode = mode
            self._load_current_view()
            return
        if mode == self.cfg.sort_mode:
            return
        self.cfg.sort_mode = mode
        self.cfg.save()
        self._load_current_view()

    def action_flip_sort(self) -> None:
        flips = {
            "popularity": "release_desc",
            "release_desc": "release_asc",
            "release_asc": "release_desc",
            "newest": "oldest",
            "oldest": "newest",
            "title_asc": "title_desc",
            "title_desc": "title_asc",
            "duration_asc": "duration_desc",
            "duration_desc": "duration_asc",
        }
        cur = self.artist_sort_mode if self._in_artist_view() else self.cfg.sort_mode
        self._apply_sort_mode(flips.get(cur, "newest"))

    def action_open_search(self) -> None:
        search_bar = self.query_one("#search-bar", Input)
        if self.subview_stack:
            ph = f"Filter {self.subview_stack[-1][0]} tracks… (Enter to apply, Esc to clear)"
        elif self.current_view == "albums":
            ph = "Search albums… (Enter to search, Esc to clear)"
        elif self.current_view == "artists":
            ph = "Search artists… (Enter to search, Esc to clear)"
        elif self.current_view == "playlists":
            ph = "Filter playlists… (Enter to filter, Esc to clear)"
        elif self.current_view == "favorites":
            ph = "Filter favorites… (Enter to filter, Esc to clear)"
        elif self.current_view == "queue":
            ph = "Filter queue… (Enter to filter, Esc to clear)"
        else:
            ph = "Search tracks… (Enter to search, Esc to clear)"
        search_bar.placeholder = ph
        search_bar.add_class("visible")
        search_bar.focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "search-bar":
            q = event.value.strip()
            event.input.remove_class("visible")
            self.query_one("#content-table", DataTable).focus()
            self.last_search_query = q
            self._load_current_view()

    def action_toggle_pause(self) -> None:
        self.player.toggle_pause()
        target_cfg = self._sub_target_cfg
        if target_cfg is not None and getattr(target_cfg, "auto_sync_on_pause", False) and self.subsonic_client is not None:
            if self.player.current_track is not None and not self.player.is_playing and self.player.is_paused:
                self._push_navidrome_worker()

    def action_next_track(self) -> None:
        self.player.next_track()

    def action_prev_track(self) -> None:
        self.player.prev_track()

    def action_seek_back(self) -> None:
        self.player.seek(-10.0)

    def action_seek_forward(self) -> None:
        self.player.seek(10.0)

    def action_vol_down(self) -> None:
        self.player.set_volume(self.player.volume - 5)
        self.cfg.volume = self.player.volume
        self.cfg.save()

    def action_vol_up(self) -> None:
        self.player.set_volume(self.player.volume + 5)
        self.cfg.volume = self.player.volume
        self.cfg.save()

    def action_toggle_shuffle(self) -> None:
        self.cfg.shuffle = self.player.toggle_shuffle()
        self.cfg.save()
        if self.current_view == "queue" and not self.subview_stack:
            self._render_queue()
        self._set_status(f"Shuffle {'on — queue shows shuffled order' if self.player.shuffle else 'off'}")

    def action_cycle_repeat(self) -> None:
        self.cfg.repeat = self.player.cycle_repeat()
        self.cfg.save()

    def _target_track(self) -> Track | None:
        table = self.query_one("#content-table", DataTable)
        if 0 <= table.cursor_row < len(self.rows_meta):
            kind, obj = self.rows_meta[table.cursor_row]
            if kind == "track" and isinstance(obj, Track):
                return obj
        return self.player.current_track

    def action_go_to_album(self) -> None:
        t = self._target_track()
        if t is None:
            self._set_status("No track selected or playing")
            return
        if t.albumhash:
            self.last_search_query = ""
            self.subview_stack.append(("album", t.albumhash))
            self._load_current_view()
        elif t.album:
            self._resolve_and_open_album(t.album)
        else:
            self._set_status("No album info for this track")

    @work(thread=True)
    def _resolve_and_open_album(self, album_name: str) -> None:
        self.call_from_thread(self._set_status, f"Finding album: {album_name}…")
        try:
            albs = self.api.search_albums(album_name, limit=5)
            if albs:
                self.last_search_query = ""
                self.subview_stack.append(("album", albs[0].albumhash))
                self.call_from_thread(self._load_current_view)
            else:
                self.call_from_thread(self._set_status, f"Album not found: {album_name}")
        except Exception as exc:
            self.call_from_thread(self._set_status, f"[{C.pink}]Error: {exc}[/]")

    def action_go_to_artist(self) -> None:
        t = self._target_track()
        if t is None:
            self._set_status("No track selected or playing")
            return
        if t.artisthash:
            self.last_search_query = ""
            self.artist_tab = "songs"
            self.artist_sort_mode = "popularity"
            self.subview_stack.append(("artist", t.artisthash))
            self._load_current_view()
        elif t.artists:
            first_artist = t.artists.split(",")[0].strip()
            self._resolve_and_open_artist(first_artist)
        else:
            self._set_status("No artist info for this track")

    @work(thread=True)
    def _resolve_and_open_artist(self, artist_name: str) -> None:
        self.call_from_thread(self._set_status, f"Finding artist: {artist_name}…")
        try:
            arts = self.api.search_artists(artist_name, limit=5)
            if arts:
                self.last_search_query = ""
                self.artist_tab = "songs"
                self.artist_sort_mode = "popularity"
                self.subview_stack.append(("artist", arts[0].artisthash))
                self.call_from_thread(self._load_current_view)
            else:
                self.call_from_thread(self._set_status, f"Artist not found: {artist_name}")
        except Exception as exc:
            self.call_from_thread(self._set_status, f"[{C.pink}]Error: {exc}[/]")

    def action_enqueue_selected(self) -> None:
        table = self.query_one("#content-table", DataTable)
        if 0 <= table.cursor_row < len(self.rows_meta):
            kind, obj = self.rows_meta[table.cursor_row]
            if kind == "track" and isinstance(obj, Track):
                self.player.enqueue(obj)
                self._set_status(f"Queued: {obj.title} — {obj.artists}")

    def action_add_to_playlist(self) -> None:
        t = self._target_track()
        if t is None:
            self._set_status("No track selected or playing")
            return
        self._open_playlist_picker(t)

    def _pending_adds_path(self) -> Path:
        return Path.home() / ".config" / "swingmusic-tui" / "pending_playlist_adds.json"

    def _cached_playlists_path(self) -> Path:
        return Path.home() / ".config" / "swingmusic-tui" / "cached_playlists.json"

    def _load_pending_adds(self) -> list[dict[str, Any]]:
        try:
            p = self._pending_adds_path()
            if p.is_file():
                data = json.loads(p.read_text(encoding="utf-8"))
                return data if isinstance(data, list) else []
        except Exception:
            pass
        return []

    def _save_pending_adds(self, items: list[dict[str, Any]]) -> None:
        try:
            p = self._pending_adds_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(items, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _save_cached_playlists(self, playlists: list[Playlist]) -> None:
        try:
            p = self._cached_playlists_path()
            p.parent.mkdir(parents=True, exist_ok=True)
            raw = [{"id": pl.id, "name": pl.name, "count": pl.count} for pl in playlists]
            p.write_text(json.dumps(raw, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _load_cached_playlists(self) -> list[Playlist]:
        try:
            p = self._cached_playlists_path()
            if p.is_file():
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, list):
                    return [
                        Playlist(id=str(d.get("id") or ""), name=str(d.get("name") or "Playlist"), count=int(d.get("count") or 0))
                        for d in raw
                        if isinstance(d, dict) and d.get("name")
                    ]
        except Exception:
            pass
        return []

    def _queue_offline_playlist_add(self, track: Track, pid: str, name: str) -> None:
        items = self._load_pending_adds()
        key = (pid, name, track.trackhash)
        if not any((it.get("pid"), it.get("name"), it.get("itemhash")) == key for it in items):
            items.append({
                "pid": pid,
                "name": name,
                "itemhash": track.trackhash,
                "title": track.title,
            })
            self._save_pending_adds(items)
        self.call_from_thread(
            self._set_status,
            f"Added offline to {name}: {track.title} (will sync when online)",
        )

    def _flush_pending_playlist_adds(self) -> None:
        items = self._load_pending_adds()
        if not items:
            return
        created_ids: dict[str, str] = {}
        remaining: list[dict[str, Any]] = []
        synced = 0
        for it in items:
            pid = str(it.get("pid") or "")
            name = str(it.get("name") or "")
            itemhash = str(it.get("itemhash") or "")
            if not itemhash:
                continue
            try:
                if pid == "__new__":
                    if name in created_ids:
                        pid = created_ids[name]
                    else:
                        created = self.api.create_playlist(name)
                        if not created or not created.id:
                            remaining.append(it)
                            continue
                        pid = created.id
                        created_ids[name] = pid
                ok, _err = self.api.add_to_playlist(pid, itemhash, itemtype="tracks")
                if ok:
                    synced += 1
                else:
                    remaining.append(it)
            except Exception:
                remaining.append(it)
        self._save_pending_adds(remaining)
        if synced:
            self.call_from_thread(
                self._set_status,
                f"[{C.green}]Synced {synced} offline playlist change(s)![/]",
            )

    @work(thread=True)
    def _open_playlist_picker(self, track: Track) -> None:
        self.call_from_thread(self._set_status, "Loading playlists…")
        playlists: list[Playlist] = []
        if not self._offline_mode:
            try:
                playlists = self.api.get_playlists()
                self._save_cached_playlists(playlists)
            except Exception:
                playlists = self._load_cached_playlists()
        else:
            playlists = self._load_cached_playlists()

        def _show() -> None:
            def _on_pick(choice: tuple[str, str] | None) -> None:
                if not choice:
                    self._set_status("Cancelled")
                    return
                pid, name = choice
                self._add_to_playlist_worker(track, pid, name)

            self.push_screen(PlaylistPickerModal(track.title, playlists), _on_pick)

        self.call_from_thread(_show)

    @work(thread=True)
    def _add_to_playlist_worker(self, track: Track, pid: str, name: str) -> None:
        if self._offline_mode:
            self._queue_offline_playlist_add(track, pid, name)
            return
        try:
            if pid == "__new__":
                created = self.api.create_playlist(name)
                if not created or not created.id:
                    self._queue_offline_playlist_add(track, pid, name)
                    return
                pid = created.id
                name = created.name
            ok, err = self.api.add_to_playlist(pid, track.trackhash, itemtype="tracks")
            if ok:
                self.call_from_thread(self._set_status, f"Added to {name}: {track.title}")
                if self.subview_stack and self.subview_stack[-1] == ("playlist", pid):
                    self.call_from_thread(self._load_current_view)
            else:
                self.call_from_thread(self._set_status, f"[{C.pink}]Failed to add to {name}: {err}[/]")
        except Exception:
            self._queue_offline_playlist_add(track, pid, name)

    def action_download_selected(self) -> None:
        t = self._target_track()
        if t is None:
            self._set_status("No track selected or playing")
            return
        self._download_track_worker(t)

    @work(thread=True)
    def _download_track_worker(self, track: Track) -> None:
        existing = resolve_local_path(track.filepath, self.cfg.local_music_dir)
        if existing is not None:
            self.call_from_thread(self._set_status, f"[{C.green}]✓[/] Already downloaded: {existing}")
            return
        self.call_from_thread(self._set_status, f"Downloading: {track.title}…")
        try:
            status, path = self.api.download_track(track, self.cfg.local_music_dir, quality=self.cfg.quality)
            if status == "exists":
                self.call_from_thread(self._set_status, f"[{C.green}]✓[/] Already downloaded: {path}")
            else:
                self.call_from_thread(self._set_status, f"[{C.green}]↓[/] Downloaded: {path}")
        except Exception as exc:
            self.call_from_thread(self._set_status, f"[{C.pink}]Download failed: {exc}[/]")

    def action_favorite_selected(self) -> None:
        table = self.query_one("#content-table", DataTable)
        row = table.cursor_row
        if 0 <= row < len(self.rows_meta):
            kind, obj = self.rows_meta[row]
            if kind == "track" and isinstance(obj, Track):
                self._toggle_fav_worker(obj, row)

    @work(thread=True)
    def _toggle_fav_worker(self, track: Track, row: int) -> None:
        if self.api.toggle_favorite(track):
            state = "Added to" if track.is_favorite else "Removed from"
            self.call_from_thread(self._set_status, f"{state} Favorites: {track.title}")
            self.call_from_thread(self._apply_favorite_ui, track, row)

    def _apply_favorite_ui(self, track: Track, row: int) -> None:
        """Update favorite badge in-place to preserve cursor row (no jump to '..')."""
        if self.current_view == "favorites" and not self.subview_stack:
            self._load_current_view()
            table = self.query_one("#content-table", DataTable)
            if table.row_count > 0:
                target = max(0, min(row, table.row_count - 1))
                self.call_after_refresh(lambda: table.move_cursor(row=target, animate=False))
            return
        table = self.query_one("#content-table", DataTable)
        if 0 <= row < table.row_count and len(table.columns) > 0:
            last_col = len(table.columns) - 1
            try:
                table.update_cell_at(Coordinate(row, last_col), self._track_badges(track))
            except Exception:
                pass
            if 0 <= row < table.row_count:
                table.move_cursor(row=row, animate=False)

    def _maybe_auto_push(self) -> None:
        """Push the queue to the Subsonic server when the active track changes."""
        if self.subsonic_client is None or self.navidrome_bridge is None:
            return
        cur = self.player.current_track
        if cur is None:
            return
        key = getattr(cur, "trackhash", None) or cur.title
        if key == self._last_pushed_trackhash:
            return
        self._last_pushed_trackhash = key
        self._push_navidrome_worker()

    def action_push_navidrome(self) -> None:
        self._push_navidrome_worker()

    @work(thread=True)
    def _push_navidrome_worker(self) -> None:
        bridge = self.navidrome_bridge
        if bridge is None or self.subsonic_client is None:
            self.call_from_thread(self._set_status, "No Subsonic/Navidrome configured (set [subsonic] or [navidrome] in the config)")
            return
        try:
            idx = self.player.index if self.player.index >= 0 else 0
            ok = bridge.push(list(self.player.queue), idx, self.player.position)
        except Exception as exc:
            self.call_from_thread(self._set_status, f"[{C.pink}]Navidrome push failed: {exc}[/]")
            return
        if ok:
            self.call_from_thread(self._set_status, f"Pushed {len(bridge.queue_ids)} track(s) to Navidrome")
        else:
            self.call_from_thread(self._set_status, "Some tracks could not be resolved to Navidrome ids")

    def _push_navidrome_sync(self) -> None:
        bridge = self.navidrome_bridge
        if bridge is None or self.subsonic_client is None:
            return
        try:
            idx = self.player.index if self.player.index >= 0 else 0
            bridge.push(list(self.player.queue), idx, self.player.position)
        except Exception:
            pass

    def action_pull_navidrome(self) -> None:
        self._pull_navidrome_worker()

    @work(thread=True)
    def _pull_navidrome_worker(self) -> None:
        bridge = self.navidrome_bridge
        if bridge is None or self.subsonic_client is None:
            self.call_from_thread(self._set_status, "No Subsonic/Navidrome configured (set [subsonic] or [navidrome] in the config)")
            return
        try:
            result = bridge.pull(known_tracks=list(self.player.queue))
        except Exception as exc:
            self.call_from_thread(self._set_status, f"[{C.pink}]Navidrome pull failed: {exc}[/]")
            return
        if result is None:
            self.call_from_thread(self._set_status, "Navidrome returned an empty queue")
            return
        tracks, index, position = result
        try:
            self.player.play_tracks(tracks, start_index=index)
            if position > 0:
                self.player.set_position(position)
        except Exception as exc:
            self.call_from_thread(self._set_status, f"[{C.pink}]Failed to load pulled queue: {exc}[/]")
            return
        self.call_from_thread(self._set_status, f"Loaded {len(tracks)} track(s) from Navidrome (position {fmt_time(position)})")

    def action_show_help(self) -> None:
        self.push_screen(HelpModal())

    def clip_song_source(self, track) -> tuple[str, str]:
        """Direct audio URL + auth headers for clip sync analysis by ffmpeg."""
        try:
            url = self.api.stream_url(track)
        except Exception:
            return "", ""
        try:
            headers = "".join(
                f"{key}: {value}\r\n" for key, value in self.api.auth_headers().items()
            )
        except Exception:
            headers = ""
        return url, headers

    def action_show_settings(self) -> None:
        self.push_screen(SettingsModal(self))

    # -- settings -------------------------------------------------------

    def setting_value(self, key: str) -> str:
        if key == "theme":
            return self.cfg.theme
        if key == "shuffle":
            return "on" if self.player.shuffle else "off"
        if key == "repeat":
            return self.player.repeat
        if key == "volume":
            return str(int(self.player.volume))
        return ""

    def apply_setting(self, key: str, value: str) -> None:
        if key == "theme":
            self.cfg.theme = set_theme(value)
            self.refresh_css(animate=False)
            self._set_status(f"Theme: [{C.accent}]{theme_label(self.cfg.theme)}[/]")
            try:
                self._load_current_view()
            except Exception:
                pass
        elif key == "shuffle":
            want = value == "on"
            if self.player.shuffle != want:
                self.player.toggle_shuffle()
            self.cfg.shuffle = want
            if self.current_view == "queue" and not self.subview_stack:
                try:
                    self._render_queue()
                except Exception:
                    pass
        elif key == "repeat":
            for _ in range(3):
                if self.player.repeat == value:
                    break
                self.player.cycle_repeat()
            self.cfg.repeat = self.player.repeat
        elif key == "volume":
            self.player.set_volume(int(value))
            self.cfg.volume = int(value)
        try:
            self.cfg.save()
        except Exception:
            pass
        self._refresh_player_bar()

    def action_toggle_clip(self) -> None:
        if self.clip_renderer.on:
            self.clip_renderer.stop()
            self._qnp_cover_key = ""  # force the cover to redraw on the next tick
            self._set_status("Clip off — album cover restored")
            return
        if not self.kitty_images:
            self._set_status("Clip view needs kitty graphics — run sw-tui inside kitty")
            return
        if not clips_available():
            self._set_status("Clip view needs yt-dlp and ffmpeg installed")
            return
        if self.player.current_track is None:
            self._set_status("Nothing playing — start a track to see its clip")
            return
        # The clip lives in the now-playing cover, which only exists in the
        # Queue view — jump there so it is immediately visible.
        if self.current_view != "queue" or self.subview_stack:
            self._select_nav("queue")
        self._push_clip_panel_state(True)
        self.clip_renderer.start()

    def action_toggle_lyrics(self) -> None:
        if isinstance(self.screen, LyricsModal):
            self.screen.dismiss(None)
            return
        track = self.player.current_track
        if track is None:
            self._set_status("Nothing playing — start a track to see its lyrics")
            return
        self.push_screen(LyricsModal(self.api, track, self.player))

    def action_quit_app(self) -> None:
        self.clip_renderer.stop()
        self._push_navidrome_sync()
        self.player.shutdown()
        self.mpris.stop()
        self.exit()


def run() -> None:
    app = SwingMusicApp()
    try:
        app.run()
    finally:
        app.clip_renderer.stop()
        app.player.shutdown()
        app.mpris.stop()


if __name__ == "__main__":
    run()
