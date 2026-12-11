import unittest

from swingmusic_tui.api import SwingMusicAPI, Track
from swingmusic_tui.player import AudioPlayer


def make_tracks(n: int) -> list[Track]:
    return [Track(trackhash=f"h{i}", title=f"Track {i}", filepath=f"/music/{i}.mp3") for i in range(n)]


class ShuffleOrderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.player = AudioPlayer(SwingMusicAPI("http://server", "token"), volume=50)
        # Keep tests off the audio backend and out of the user's session file.
        self.player._start_current = lambda: None  # type: ignore[method-assign]
        self.player._notify = lambda: None  # type: ignore[method-assign]
        self.player.persist_session = lambda: None  # type: ignore[method-assign]
        self.player.queue = make_tracks(6)
        self.player.index = 0
        self.player.current_track = self.player.queue[0]

    def tearDown(self) -> None:
        self.player._stop_monitor.set()
        self.player._proxy.stop()

    def order(self) -> list[int]:
        return [qidx for qidx, _ in self.player.queue_display()]

    def test_display_keeps_normal_order_without_shuffle(self) -> None:
        self.assertEqual(self.order(), list(range(6)))

    def test_enabling_shuffle_anchors_current_track_first(self) -> None:
        self.assertTrue(self.player.toggle_shuffle())
        order = self.order()
        self.assertEqual(order[0], 0)
        self.assertEqual(sorted(order), list(range(6)))

    def test_next_track_follows_displayed_order(self) -> None:
        self.player.toggle_shuffle()
        order = self.order()
        for expected in order[1:4]:
            self.player.next_track()
            self.assertEqual(self.player.index, expected)
            # The current track must always be the row marked with ▶.
            self.assertEqual(self.player.index, self.order()[self.player._shuffle_cursor])

    def test_prev_track_walks_the_order_backwards(self) -> None:
        self.player.toggle_shuffle()
        order = self.order()
        for expected in order[1:4]:
            self.player.next_track()
            self.assertEqual(self.player.index, expected)
        for expected in reversed(order[1:3]):
            self.player.prev_track()
            self.assertEqual(self.player.index, expected)

    def test_disabling_shuffle_restores_normal_order(self) -> None:
        self.player.toggle_shuffle()
        self.assertFalse(self.player.toggle_shuffle())
        self.assertEqual(self.order(), list(range(6)))

    def test_repeat_all_reshuffles_from_the_current_track(self) -> None:
        self.player.toggle_shuffle()
        self.player.repeat = "all"
        order = self.order()
        for _ in range(len(order) - 1):
            self.player.next_track()
        last = self.player.index
        self.assertEqual(self.player._shuffle_cursor, len(order) - 1)

        self.player.next_track()
        # New shuffle order is anchored on the track that was playing...
        self.assertEqual(self.player._shuffle_order[0], last)
        # ...and playback continues with the next track of that new order.
        self.assertEqual(self.player._shuffle_cursor, 1)
        self.assertNotEqual(self.player.index, last)

    def test_repeat_off_stops_at_end_of_shuffle(self) -> None:
        self.player.toggle_shuffle()
        order = self.order()
        for _ in range(len(order) - 1):
            self.player.next_track()
        self.player.next_track()
        self.assertFalse(self.player.is_playing)

    def test_play_tracks_anchors_shuffle_on_selected_track(self) -> None:
        self.player.shuffle = True
        self.player.play_tracks(make_tracks(5), start_index=3)
        order = self.order()
        self.assertEqual(order[0], 3)
        self.assertEqual(sorted(order), list(range(5)))

    def test_enqueue_extends_shuffle_order(self) -> None:
        self.player.toggle_shuffle()
        order = self.order()
        extra = Track(trackhash="extra", title="Extra", filepath="/music/extra.mp3")
        self.player.enqueue(extra)
        new_order = self.order()
        self.assertEqual(new_order[:-1], order)
        self.assertEqual(new_order[-1], len(self.player.queue) - 1)


if __name__ == "__main__":
    unittest.main()
