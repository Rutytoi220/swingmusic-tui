"""Unit tests for the MPRIS2 D-Bus interface definitions."""

import unittest

from dbus_next.signature import Variant

from swingmusic_tui.api import Track
from swingmusic_tui.mpris import (
    BUS_NAME,
    NO_TRACK_PATH,
    OBJECT_PATH,
    _MediaPlayer2Interface,
    _PlayerInterface,
    track_id_for,
)


class FakeTrack:
    def __init__(self, trackhash="abc123", title="Song", artists="Artist", album="Album", duration=100.0, image=""):
        self.trackhash = trackhash
        self.title = title
        self.artists = artists
        self.album = album
        self.duration = duration
        self.image = image


class FakePlayer:
    def __init__(self, track=None, queue=None, index=-1, repeat="off", shuffle=False):
        self.current_track = track
        self.queue = queue if queue is not None else []
        self.index = index
        self.repeat = repeat
        self.shuffle = shuffle
        self.position = 12.5
        self.playback_status = "Playing"
        self.volume = 85
        self.duration = 200.0
        self.calls = []

    # -- player API used by the interface ------------------------------

    def next_track(self):
        self.calls.append("next_track")

    def prev_track(self):
        self.calls.append("prev_track")

    def pause(self):
        self.calls.append("pause")

    def toggle_pause(self):
        self.calls.append("toggle_pause")

    def stop(self):
        self.calls.append("stop")

    def play(self):
        self.calls.append("play")

    def seek(self, delta):
        self.calls.append(("seek", delta))

    def set_position(self, seconds):
        self.calls.append(("set_position", seconds))

    def toggle_shuffle(self):
        self.calls.append("toggle_shuffle")
        self.shuffle = not self.shuffle

    def set_volume(self, value):
        self.calls.append(("set_volume", value))
        self.volume = value


class TestIntrospection(unittest.TestCase):
    def setUp(self):
        self.player = FakePlayer()
        self.iface = _PlayerInterface(self.player)

    def _method_signatures(self):
        introspected = self.iface.introspect()
        out = {}
        for m in introspected.methods:
            out[m.name] = m.in_signature
        return out

    def test_method_signatures(self):
        sigs = self._method_signatures()
        self.assertEqual(sigs["Next"], "")
        self.assertEqual(sigs["Previous"], "")
        self.assertEqual(sigs["Pause"], "")
        self.assertEqual(sigs["PlayPause"], "")
        self.assertEqual(sigs["Stop"], "")
        self.assertEqual(sigs["Play"], "")
        self.assertEqual(sigs["Seek"], "x")
        self.assertEqual(sigs["SetPosition"], "ox")
        self.assertEqual(sigs["OpenUri"], "s")

    def test_property_signatures(self):
        introspected = self.iface.introspect()
        props = {p.name: p.signature for p in introspected.properties}
        expected = {
            "PlaybackStatus": "s",
            "LoopStatus": "s",
            "Rate": "d",
            "Shuffle": "b",
            "Metadata": "a{sv}",
            "Volume": "d",
            "Position": "x",
            "MinimumRate": "d",
            "MaximumRate": "d",
            "CanGoNext": "b",
            "CanGoPrevious": "b",
            "CanPlay": "b",
            "CanPause": "b",
            "CanSeek": "b",
            "CanControl": "b",
        }
        for name, sig in expected.items():
            self.assertEqual(props.get(name), sig, name)

    def test_root_interface(self):
        root = _MediaPlayer2Interface()
        introspected = root.introspect()
        names = {m.name for m in introspected.methods}
        self.assertIn("Raise", names)
        self.assertIn("Quit", names)
        props = {p.name: p.signature for p in introspected.properties}
        self.assertEqual(props["CanQuit"], "b")
        self.assertEqual(props["Fullscreen"], "b")
        self.assertEqual(props["CanSetFullscreen"], "b")
        self.assertEqual(props["CanRaise"], "b")
        self.assertEqual(props["HasTrackList"], "b")
        self.assertEqual(props["Identity"], "s")
        self.assertEqual(props["DesktopEntry"], "s")
        self.assertEqual(props["SupportedUriSchemes"], "as")
        self.assertEqual(props["SupportedMimeTypes"], "as")

    def test_constants(self):
        self.assertTrue(BUS_NAME.startswith("org.mpris.MediaPlayer2."))
        self.assertEqual(OBJECT_PATH, "/org/mpris/MediaPlayer2")


class TestTrackIdHelpers(unittest.TestCase):
    def test_track_id_for(self):
        self.assertEqual(track_id_for(None), NO_TRACK_PATH)
        self.assertEqual(track_id_for(FakeTrack(trackhash="xyz")), "/org/mpris/MediaPlayer2/Track/xyz")


class TestPlayerInterfaceMethods(unittest.TestCase):
    def setUp(self):
        self.player = FakePlayer()
        self.iface = _PlayerInterface(self.player)

    def test_no_arg_methods_dispatch(self):
        self.iface.Next()
        self.iface.Previous()
        self.iface.Pause()
        self.iface.PlayPause()
        self.iface.Stop()
        self.iface.Play()
        self.iface.OpenUri("http://example.com")
        self.assertEqual(self.player.calls, ["next_track", "prev_track", "pause", "toggle_pause", "stop", "play"])

    def test_seek_converts_microseconds(self):
        self.iface.Seek(1500000)
        self.assertEqual(self.player.calls, [("seek", 1.5)])

    def test_set_position_valid(self):
        track = FakeTrack(trackhash="abc123")
        player = FakePlayer(track=track)
        iface = _PlayerInterface(player)
        track_id = "/org/mpris/MediaPlayer2/Track/abc123"
        iface.SetPosition(track_id, 2500000)
        self.assertEqual(player.calls, [("set_position", 2.5)])

    def test_set_position_wrong_track_ignored(self):
        track = FakeTrack(trackhash="abc123")
        player = FakePlayer(track=track)
        iface = _PlayerInterface(player)
        iface.SetPosition("/org/mpris/MediaPlayer2/Track/other", 1000000)
        self.assertEqual(player.calls, [])

    def test_set_position_out_of_range_ignored(self):
        track = FakeTrack(trackhash="abc123", duration=10.0)
        player = FakePlayer(track=track)
        player.duration = 10.0
        iface = _PlayerInterface(player)
        iface.SetPosition("/org/mpris/MediaPlayer2/Track/abc123", 50000000)
        self.assertEqual(player.calls, [])


class TestPlayerInterfaceProperties(unittest.TestCase):
    def test_status_position_metadata_no_track(self):
        iface = _PlayerInterface(FakePlayer(track=None))
        self.assertEqual(iface.PlaybackStatus, "Playing")
        self.assertEqual(iface.Position, 12500000)
        meta = iface.Metadata
        self.assertEqual(list(meta.keys()), ["mpris:trackid"])
        self.assertEqual(meta["mpris:trackid"].value, NO_TRACK_PATH)

    def test_metadata_with_track(self):
        track = FakeTrack(trackhash="abc123", title="Song", artists="A, B", album="Al", duration=100.0, image="http://x/img.jpg")
        iface = _PlayerInterface(FakePlayer(track=track))
        meta = iface.Metadata
        self.assertEqual(meta["mpris:trackid"].value, "/org/mpris/MediaPlayer2/Track/abc123")
        self.assertEqual(meta["xesam:title"].value, "Song")
        self.assertEqual(meta["xesam:artist"].value, ["A", "B"])
        self.assertEqual(meta["xesam:album"].value, "Al")
        self.assertEqual(meta["xesam:length"].value, 100000000)
        self.assertEqual(meta["mpris:artUrl"].value, "http://x/img.jpg")

    def test_loop_status_and_setters(self):
        player = FakePlayer(track=FakeTrack(), repeat="one")
        iface = _PlayerInterface(player)
        self.assertEqual(iface.LoopStatus, "Track")
        iface.LoopStatus = "None"
        self.assertEqual(player.repeat, "off")
        self.assertEqual(iface.LoopStatus, "None")

    def test_volume_setter(self):
        player = FakePlayer()
        iface = _PlayerInterface(player)
        iface.Volume = 0.5
        self.assertEqual(player.calls, [("set_volume", 50)])
        self.assertEqual(iface.Volume, 0.5)

    def test_rate_zero_calls_pause(self):
        player = FakePlayer()
        iface = _PlayerInterface(player)
        iface.Rate = 0.0
        self.assertIn("pause", player.calls)

    def test_shuffle_setter_toggles(self):
        player = FakePlayer()
        iface = _PlayerInterface(player)
        iface.Shuffle = True
        self.assertTrue(player.shuffle)
        iface.Shuffle = True
        self.assertEqual(player.calls.count("toggle_shuffle"), 1)

    def test_can_properties(self):
        player = FakePlayer(track=FakeTrack(), queue=[FakeTrack(), FakeTrack()], index=0)
        iface = _PlayerInterface(player)
        self.assertTrue(iface.CanPlay)
        self.assertTrue(iface.CanPause)
        self.assertTrue(iface.CanSeek)
        self.assertTrue(iface.CanGoNext)
        self.assertFalse(iface.CanGoPrevious)
        player.index = 1
        self.assertTrue(iface.CanGoPrevious)
        player.queue = []
        player.current_track = None
        self.assertFalse(iface.CanGoNext)
        self.assertFalse(iface.CanPlay)
        self.assertFalse(iface.CanPause)
        self.assertFalse(iface.CanSeek)


if __name__ == "__main__":
    unittest.main()
