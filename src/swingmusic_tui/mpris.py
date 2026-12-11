"""Native D-Bus MPRIS2 service (org.mpris.MediaPlayer2).

Implements the MPRIS 2.2 specification so external clients
(KDE Connect on Android, ``playerctl``, ``dbus-send``) can discover
and control the TUI's playback.

Object path: /org/mpris/MediaPlayer2
Interfaces:
  * org.mpris.MediaPlayer2       (root: Raise/Quit + discovery properties)
  * org.mpris.MediaPlayer2.Player (playback control + properties)
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from typing import TYPE_CHECKING, Any

from dbus_next import Variant
from dbus_next.aio import MessageBus
from dbus_next.service import PropertyAccess, ServiceInterface, dbus_property, method

if TYPE_CHECKING:
    from .player import AudioPlayer

BUS_BASE = "org.mpris.MediaPlayer2"
BUS_NAME = f"{BUS_BASE}.swingmusic-tui"
OBJECT_PATH = "/org/mpris/MediaPlayer2"
NO_TRACK_PATH = "/org/mpris/MediaPlayer2/TrackList/NoTrack"


def track_id_for(track: Any) -> str:
    """Return the MPRIS track id for a track (or the NoTrack path)."""
    if track is None:
        return NO_TRACK_PATH
    return f"/org/mpris/MediaPlayer2/Track/{getattr(track, 'trackhash', '') or '0'}"


def loop_status_for(repeat: str) -> str:
    """Map the player's repeat mode to the MPRIS LoopStatus enum."""
    return {"off": "None", "one": "Track", "all": "Playlist"}.get(str(repeat or "off"), "None")


def repeat_for(loop_status: str) -> str:
    """Map the MPRIS LoopStatus enum back to a repeat mode."""
    return {"None": "off", "Track": "one", "Playlist": "all"}.get(str(loop_status or "None"), "off")


class _MediaPlayer2Interface(ServiceInterface):
    """Root interface (org.mpris.MediaPlayer2)."""

    def __init__(self) -> None:
        super().__init__("org.mpris.MediaPlayer2")

    @method()
    def Raise(self):
        return

    @method()
    def Quit(self):
        return

    @dbus_property(access=PropertyAccess.READ)
    def CanQuit(self) -> "b":
        return False

    @dbus_property(access=PropertyAccess.READWRITE)
    def Fullscreen(self) -> "b":
        return False

    @Fullscreen.setter
    def Fullscreen(self, value: "b") -> None:
        # No fullscreen support.
        return

    @dbus_property(access=PropertyAccess.READ)
    def CanSetFullscreen(self) -> "b":
        return False

    @dbus_property(access=PropertyAccess.READ)
    def CanRaise(self) -> "b":
        return False

    @dbus_property(access=PropertyAccess.READ)
    def HasTrackList(self) -> "b":
        return False

    @dbus_property(access=PropertyAccess.READ)
    def Identity(self) -> "s":
        return "Swing Music"

    @dbus_property(access=PropertyAccess.READ)
    def DesktopEntry(self) -> "s":
        return "swingmusic-tui"

    @dbus_property(access=PropertyAccess.READ)
    def SupportedUriSchemes(self) -> "as":
        return ["http", "https"]

    @dbus_property(access=PropertyAccess.READ)
    def SupportedMimeTypes(self) -> "as":
        return ["audio/mpeg", "audio/flac", "audio/ogg", "audio/mp4"]


class _PlayerInterface(ServiceInterface):
    """Player interface (org.mpris.MediaPlayer2.Player)."""

    def __init__(self, player: "AudioPlayer") -> None:
        super().__init__("org.mpris.MediaPlayer2.Player")
        self._player = player
        self._rate = 1.0

    # -- methods ---------------------------------------------------------

    @method()
    def Next(self):
        self._player.next_track()

    @method()
    def Previous(self):
        self._player.prev_track()

    @method()
    def Pause(self):
        self._player.pause()

    @method()
    def PlayPause(self):
        self._player.toggle_pause()

    @method()
    def Stop(self):
        self._player.stop()

    @method()
    def Play(self):
        self._player.play()

    @method()
    def Seek(self, offset: "x"):
        # The offset is in microseconds; the player works in seconds.
        self._player.seek(offset / 1_000_000.0)

    @method()
    def SetPosition(self, track_id: "o", position: "x"):
        t = self._player.current_track
        current_id = track_id_for(t)
        if track_id != current_id:
            # Stale track id: ignore the call.
            return
        try:
            pos = float(position) / 1_000_000.0
        except (TypeError, ValueError):
            return
        duration = float(getattr(self._player, "duration", 0.0) or 0.0)
        if duration <= 0 and t is not None:
            duration = float(getattr(t, "duration", 0.0) or 0.0)
        if pos < 0 or pos > max(0.0, duration):
            return
        self._player.set_position(pos)

    @method()
    def OpenUri(self, uri: "s"):
        # Not supported: playback uses proxied stream URLs.
        return

    # -- capability helpers ----------------------------------------------

    def _can_go_next(self) -> bool:
        queue = getattr(self._player, "queue", None) or []
        index = getattr(self._player, "index", -1)
        if not queue:
            return False
        if index + 1 < len(queue):
            return True
        return getattr(self._player, "repeat", "off") in ("all",)

    def _can_go_previous(self) -> bool:
        queue = getattr(self._player, "queue", None) or []
        index = getattr(self._player, "index", -1)
        if not queue:
            return False
        if index > 0:
            return True
        return getattr(self._player, "repeat", "off") in ("all",)

    def _can_play(self) -> bool:
        queue = getattr(self._player, "queue", None) or []
        return self._player.current_track is not None or bool(queue)

    def _can_pause(self) -> bool:
        return self._player.current_track is not None

    def _can_seek(self) -> bool:
        return self._player.current_track is not None

    # -- properties ------------------------------------------------------

    @dbus_property(access=PropertyAccess.READ)
    def PlaybackStatus(self) -> "s":
        return self._player.playback_status

    @dbus_property(access=PropertyAccess.READWRITE)
    def LoopStatus(self) -> "s":
        return loop_status_for(getattr(self._player, "repeat", "off"))

    @LoopStatus.setter
    def LoopStatus(self, value: "s") -> None:
        self._player.repeat = repeat_for(value)

    @dbus_property(access=PropertyAccess.READWRITE)
    def Rate(self) -> "d":
        return self._rate

    @Rate.setter
    def Rate(self, value: "d") -> None:
        try:
            v = float(value)
        except (TypeError, ValueError):
            return
        if v <= 0:
            # Per spec: a rate <= 0 acts as Pause.
            self._player.pause()
        else:
            self._rate = v

    @dbus_property(access=PropertyAccess.READWRITE)
    def Shuffle(self) -> "b":
        return bool(getattr(self._player, "shuffle", False))

    @Shuffle.setter
    def Shuffle(self, value: "b") -> None:
        current = bool(getattr(self._player, "shuffle", False))
        if bool(value) != current:
            self._player.toggle_shuffle()

    @dbus_property(access=PropertyAccess.READ)
    def Metadata(self) -> "a{sv}":
        t = self._player.current_track
        if t is None:
            return {"mpris:trackid": Variant("o", NO_TRACK_PATH)}
        track_id = track_id_for(t)
        artists = [a.strip() for a in str(t.artists or "").split(",") if a.strip()] or ["Unknown Artist"]
        meta: dict[str, Variant] = {
            "mpris:trackid": Variant("o", track_id),
            "xesam:title": Variant("s", str(t.title or "")),
            "xesam:artist": Variant("as", artists),
            "xesam:album": Variant("s", str(t.album or "")),
        }
        if getattr(t, "image", ""):
            meta["mpris:artUrl"] = Variant("s", str(t.image))
        if t.duration and t.duration > 0:
            meta["xesam:length"] = Variant("x", int(t.duration * 1_000_000))
        return meta

    @dbus_property(access=PropertyAccess.READWRITE)
    def Volume(self) -> "d":
        return self._player.volume / 100.0

    @Volume.setter
    def Volume(self, value: "d") -> None:
        try:
            v = float(value)
        except (TypeError, ValueError):
            return
        v = max(0.0, min(1.0, v))
        self._player.set_volume(int(round(v * 100)))

    @dbus_property(access=PropertyAccess.READ)
    def Position(self) -> "x":
        return int(self._player.position * 1_000_000)

    @dbus_property(access=PropertyAccess.READ)
    def MinimumRate(self) -> "d":
        return 1.0

    @dbus_property(access=PropertyAccess.READ)
    def MaximumRate(self) -> "d":
        return 1.0

    @dbus_property(access=PropertyAccess.READ)
    def CanGoNext(self) -> "b":
        return self._can_go_next()

    @dbus_property(access=PropertyAccess.READ)
    def CanGoPrevious(self) -> "b":
        return self._can_go_previous()

    @dbus_property(access=PropertyAccess.READ)
    def CanPlay(self) -> "b":
        return self._can_play()

    @dbus_property(access=PropertyAccess.READ)
    def CanPause(self) -> "b":
        return self._can_pause()

    @dbus_property(access=PropertyAccess.READ)
    def CanSeek(self) -> "b":
        return self._can_seek()

    @dbus_property(access=PropertyAccess.READ)
    def CanControl(self) -> "b":
        return True


class MPRISService:
    """Runs the MPRIS2 D-Bus server in a background asyncio thread."""

    def __init__(self, player: "AudioPlayer") -> None:
        self._player = player
        self._loop: asyncio.AbstractEventLoop | None = None
        self._iface: _PlayerInterface | None = None
        self._thread = threading.Thread(target=self._run_thread, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _run_thread(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._serve())
        except Exception:
            logging.getLogger(__name__).debug("MPRIS service stopped", exc_info=True)

    async def _serve(self) -> None:
        logging.getLogger().setLevel(logging.CRITICAL)
        bus = await MessageBus().connect()
        root_iface = _MediaPlayer2Interface()
        self._iface = _PlayerInterface(self._player)
        bus.export(OBJECT_PATH, root_iface)
        bus.export(OBJECT_PATH, self._iface)
        try:
            await bus.request_name(BUS_NAME)
        except Exception:
            # The preferred unique name is taken; add the PID like the spec
            # suggests for additional instances.
            await bus.request_name(f"{BUS_BASE}.swingmusic-tui.{os.getpid()}")
        await bus.wait_for_disconnect()

    def emit_update(self) -> None:
        if self._loop is None or self._iface is None:
            return
        try:
            self._loop.call_soon_threadsafe(self._emit_now)
        except Exception:
            pass

    def _emit_now(self) -> None:
        if self._iface is None:
            return
        try:
            changed = {
                "PlaybackStatus": self._iface.PlaybackStatus,
                "LoopStatus": self._iface.LoopStatus,
                "Rate": self._iface.Rate,
                "Shuffle": self._iface.Shuffle,
                "Metadata": self._iface.Metadata,
                "Volume": self._iface.Volume,
            }
            self._iface.emit_properties_changed(changed)
        except Exception:
            pass

    def stop(self) -> None:
        if self._loop is not None:
            try:
                self._loop.call_soon_threadsafe(self._loop.stop)
            except Exception:
                pass
