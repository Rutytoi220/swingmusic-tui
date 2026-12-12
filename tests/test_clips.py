import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from swingmusic_tui import clips
from swingmusic_tui.clipview import frame_dims, intro_span, layout_grid


class ClipCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "clips.json"
        self.patch = mock.patch.object(clips, "CLIPS_FILE", self.path)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_round_trip(self) -> None:
        entry = clips.ClipEntry(
            url="https://www.youtube.com/watch?v=abc12345678",
            title="Song (Official Video)",
            offset=10.5,
            video_id="abc12345678",
        )
        clips.put("hash1", entry)
        loaded = clips.get("hash1")
        assert loaded is not None
        self.assertEqual(loaded.url, entry.url)
        self.assertEqual(loaded.title, entry.title)
        self.assertEqual(loaded.offset, 10.5)
        self.assertEqual(loaded.video_id, entry.video_id)

    def test_missing_and_invalid(self) -> None:
        self.assertIsNone(clips.get("nope"))
        self.path.write_text("{not json", encoding="utf-8")
        self.assertIsNone(clips.get("nope"))

    def test_put_keeps_other_entries(self) -> None:
        clips.put("a", clips.ClipEntry(url="https://youtu.be/aaaaaaaaaaa"))
        clips.put("b", clips.ClipEntry(url="https://youtu.be/bbbbbbbbbbb", offset=3))
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(set(raw), {"a", "b"})
        self.assertEqual(raw["b"]["offset"], 3)

    def test_entry_without_url_is_ignored(self) -> None:
        self.path.write_text(json.dumps({"a": {"title": "x"}}), encoding="utf-8")
        self.assertIsNone(clips.get("a"))

    def test_verified_flag_round_trip_and_legacy_default(self) -> None:
        clips.put("a", clips.ClipEntry(url="https://youtu.be/aaaaaaaaaaa", verified=True))
        self.assertTrue(clips.get("a").verified)
        # Legacy entries (saved before the flag existed) read as unverified.
        self.path.write_text(
            json.dumps({"b": {"url": "https://youtu.be/bbbbbbbbbbb"}}), encoding="utf-8"
        )
        self.assertFalse(clips.get("b").verified)

    def test_remove(self) -> None:
        clips.put("a", clips.ClipEntry(url="https://youtu.be/aaaaaaaaaaa"))
        clips.remove("a")
        self.assertIsNone(clips.get("a"))
        clips.remove("missing")  # no-op, must not raise


class UrlParsingTests(unittest.TestCase):
    def test_video_id_extraction(self) -> None:
        cases = {
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ": "dQw4w9WgXcQ",
            "https://youtu.be/dQw4w9WgXcQ?t=10": "dQw4w9WgXcQ",
            "https://www.youtube.com/shorts/dQw4w9WgXcQ": "dQw4w9WgXcQ",
            "https://www.youtube.com/embed/dQw4w9WgXcQ": "dQw4w9WgXcQ",
            "dQw4w9WgXcQ": "",
            "https://example.com/nope": "",
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(clips.video_id_from_url(url), expected)

    def test_format_offset(self) -> None:
        self.assertEqual(clips.format_offset(10), "+10.0s")
        self.assertEqual(clips.format_offset(-2.5), "−2.5s")


class SearchTests(unittest.TestCase):
    def _run(self, stdout: str, returncode: int = 0):
        fake = mock.Mock(returncode=returncode, stdout=stdout, stderr="")
        return mock.patch.object(clips.subprocess, "run", return_value=fake)

    def test_parses_results(self) -> None:
        out = (
            "dQw4w9WgXcQ\tSong (Official Video)\tArtistVEVO\t213\n"
            "aaaaaaaaaaa\tLive version\tSome Channel\tNA\n"
            "not-an-id\tBad row\t\t\n"
        )
        with self._run(out):
            results = clips.search("artist song")
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].video_id, "dQw4w9WgXcQ")
        self.assertEqual(results[0].title, "Song (Official Video)")
        self.assertEqual(results[0].channel, "ArtistVEVO")
        self.assertEqual(results[0].duration, 213.0)
        self.assertEqual(results[1].duration, 0.0)
        self.assertEqual(results[0].url, "https://www.youtube.com/watch?v=dQw4w9WgXcQ")

    def test_empty_query_does_not_spawn(self) -> None:
        with mock.patch.object(clips.subprocess, "run") as run:
            self.assertEqual(clips.search("   "), [])
            run.assert_not_called()

    def test_failed_process_returns_empty(self) -> None:
        with self._run("", returncode=1):
            self.assertEqual(clips.search("x"), [])


class ResolveTests(unittest.TestCase):
    def test_picks_first_http_url(self) -> None:
        fake = mock.Mock(returncode=0, stdout="https://rr1.googlevideo.com/videoplayback?x=1\n", stderr="")
        with mock.patch.object(clips.subprocess, "run", return_value=fake):
            self.assertEqual(
                clips.resolve_stream("https://youtu.be/dQw4w9WgXcQ"),
                "https://rr1.googlevideo.com/videoplayback?x=1",
            )

    def test_failure_message_is_readable(self) -> None:
        fake = mock.Mock(returncode=1, stdout="", stderr="ERROR: Video unavailable\n")
        with mock.patch.object(clips.subprocess, "run", return_value=fake):
            with self.assertRaises(RuntimeError) as ctx:
                clips.resolve_stream("https://youtu.be/dQw4w9WgXcQ")
        self.assertIn("Video unavailable", str(ctx.exception))

    def test_no_url_in_output(self) -> None:
        fake = mock.Mock(returncode=0, stdout="something else\n", stderr="")
        with mock.patch.object(clips.subprocess, "run", return_value=fake):
            with self.assertRaises(RuntimeError):
                clips.resolve_stream("https://youtu.be/dQw4w9WgXcQ")


class FrameDimsTests(unittest.TestCase):
    def test_square_box_stays_square(self) -> None:
        self.assertEqual(frame_dims(480, 480), (480, 480))

    def test_aspect_preserved_when_capped(self) -> None:
        w, h = frame_dims(2000, 500)
        self.assertEqual(max(w, h), 640)
        self.assertAlmostEqual(w / h, 4.0, delta=0.05)

    def test_never_smaller_than_minimum(self) -> None:
        w, h = frame_dims(10, 4)
        self.assertGreaterEqual(w, 64)
        self.assertGreaterEqual(h, 64)


class LayoutGridTests(unittest.TestCase):
    def test_wide_video_in_square_panel(self) -> None:
        # Panel 60x30 cells of 8x16 px is a 480x480 pixel square.
        cols, rows, fw, fh = layout_grid(60, 30, 8.0, 16.0, 16 / 9)
        self.assertLess(rows, 30)  # letterboxed, not square-cropped
        self.assertGreater(cols, rows)
        self.assertAlmostEqual(fw / fh, (cols * 8) / (rows * 16), delta=0.2)
        self.assertLessEqual(cols, 60)
        self.assertLessEqual(rows, 30)

    def test_returns_usable_grid_on_tiny_panel(self) -> None:
        cols, rows, fw, fh = layout_grid(2, 1, 8.0, 16.0, 16 / 9)
        self.assertGreaterEqual(cols, 1)
        self.assertGreaterEqual(rows, 1)
        self.assertGreaterEqual(fw, 64)
        self.assertGreaterEqual(fh, 64)

    def test_tall_video_fits_height(self) -> None:
        cols, rows, _fw, _fh = layout_grid(60, 30, 8.0, 16.0, 0.5)
        self.assertLessEqual(rows, 30)
        self.assertLess(cols, 60)


class RankingTests(unittest.TestCase):
    def _r(self, vid, title, channel="", duration=252.0):
        return clips.ClipResult(video_id=vid, title=title, channel=channel, duration=duration)

    def test_music_video_beats_official_audio(self) -> None:
        results = [
            self._r("aaaaaaaaaaa", "Business", "EminemMusic"),
            self._r("bbbbbbbbbbb", "Eminem - Business [Music Video]", "UrbanicProductions", 258),
            self._r("ccccccccccc", "Eminem - Business (HQ AUDIO)", "Cybacorstore", 256),
        ]
        ranked = clips.rank(results, "Business", "Eminem", 252.0)
        self.assertEqual(ranked[0].video_id, "bbbbbbbbbbb")
        self.assertEqual(ranked[-1].video_id, "ccccccccccc")

    def test_topic_channels_and_lyrics_are_demoted(self) -> None:
        results = [
            self._r("aaaaaaaaaaa", "Song (Lyrics)", "LyricsZone"),
            self._r("bbbbbbbbbbb", "Song", "Artist - Topic"),
            self._r("ccccccccccc", "Song", "Artist"),
        ]
        ranked = clips.rank(results, "Song", "Artist", 200.0)
        self.assertEqual(ranked[0].video_id, "ccccccccccc")

    def test_duration_mismatch_is_penalised(self) -> None:
        results = [
            self._r("aaaaaaaaaaa", "Song", "Chan", 900.0),
            self._r("bbbbbbbbbbb", "Song", "Chan", 201.0),
        ]
        ranked = clips.rank(results, "Song", "Artist", 200.0)
        self.assertEqual(ranked[0].video_id, "bbbbbbbbbbb")

    def test_clean_title_strips_noise(self) -> None:
        self.assertEqual(clips.clean_title("Business (Album Version)"), "Business")
        self.assertEqual(clips.clean_title("Song [Explicit]"), "Song")
        self.assertEqual(clips.clean_title("Song (feat. Someone)"), "Song (feat. Someone)")


class StaticDetectionTests(unittest.TestCase):
    def test_identical_frames_are_static(self) -> None:
        frame = bytes(64 * 64)
        with mock.patch.object(clips, "_frame", side_effect=[frame, frame]):
            self.assertTrue(clips.looks_static("url", 200.0))

    def test_changing_frames_are_not_static(self) -> None:
        a = bytes(64 * 64)
        b = bytes([200]) * (64 * 64)
        with mock.patch.object(clips, "_frame", side_effect=[a, b]):
            self.assertFalse(clips.looks_static("url", 200.0))

    def test_unknown_when_frames_unavailable(self) -> None:
        with mock.patch.object(clips, "_frame", return_value=None):
            self.assertIsNone(clips.looks_static("url", 200.0))


class IntroSpanTests(unittest.TestCase):
    def test_clip_without_lead_in_uses_configured_length(self) -> None:
        # Music starts at 0.2s: play 10s of the clip, resume the song at ~9.8s.
        length, handover = intro_span(0.2, 10.0)
        self.assertEqual(length, 10.0)
        self.assertAlmostEqual(handover, 9.8)

    def test_real_lead_in_wins(self) -> None:
        # A 25s lead-in must be played in full; the song then starts at 0.
        length, handover = intro_span(25.0, 10.0)
        self.assertEqual(length, 25.0)
        self.assertEqual(handover, 0.0)

    def test_short_lead_in_is_ignored(self) -> None:
        length, handover = intro_span(1.5, 5.0)
        self.assertEqual(length, 5.0)
        self.assertAlmostEqual(handover, 3.5)

    def test_zero_length(self) -> None:
        self.assertEqual(intro_span(0.0, 0.0), (0.0, 0.0))


class IntroServiceTests(unittest.TestCase):
    def _service(self, mode: str, clip_on: bool = False):
        from swingmusic_tui.clipview import ClipIntroService

        class App:
            class clip_renderer:
                on = clip_on

        svc = ClipIntroService.__new__(ClipIntroService)
        svc.app = App()
        svc.mode = mode
        svc.active = False
        svc.started_at = 0.0
        return svc

    def test_mode_allows(self) -> None:
        self.assertFalse(self._service("off")._mode_allows())
        self.assertFalse(self._service("off", clip_on=True)._mode_allows())
        self.assertFalse(self._service("clip", clip_on=False)._mode_allows())
        self.assertTrue(self._service("clip", clip_on=True)._mode_allows())
        self.assertTrue(self._service("on", clip_on=False)._mode_allows())

    def test_elapsed_only_while_active(self) -> None:
        svc = self._service("on")
        self.assertIsNone(svc.elapsed())
        svc.active = True
        svc.started_at = time.monotonic() - 2.0
        self.assertGreaterEqual(svc.elapsed() or 0.0, 1.9)


class OffsetEstimateTests(unittest.TestCase):
    def test_estimate_aligns_shifted_envelopes(self) -> None:
        video = [0.0] * 30 + [1.0, 2.0, 3.0, 1.0, 2.0, 4.0, 1.0, 0.5] * 40
        song = [1.0, 2.0, 3.0, 1.0, 2.0, 4.0, 1.0, 0.5] * 20
        with mock.patch.object(clips, "resolve_audio", return_value="v"), \
             mock.patch.object(clips, "_envelope", side_effect=[song, video]):
            offset = clips.estimate_offset("url", "song")
        self.assertIsNotNone(offset)
        self.assertAlmostEqual(offset, 3.0, delta=0.5)

    def test_unconvincing_match_returns_none(self) -> None:
        song = [float(i % 7) for i in range(300)]
        video = [float((i * 13) % 11) for i in range(1200)]
        with mock.patch.object(clips, "resolve_audio", return_value="v"), \
             mock.patch.object(clips, "_envelope", side_effect=[song, video]):
            self.assertIsNone(clips.estimate_offset("url", "song"))

    def test_resolve_failure_returns_none(self) -> None:
        with mock.patch.object(clips, "resolve_audio", side_effect=RuntimeError("x")):
            self.assertIsNone(clips.estimate_offset("url", "song"))


class PrepareEntryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "clips.json"
        patch = mock.patch.object(clips, "CLIPS_FILE", self.path)
        patch.start()
        self.addCleanup(patch.stop)

    class T:
        trackhash = "h1"
        title = "Song"
        artists = "Artist"
        duration = 200

    def test_prepare_sets_verified_and_synced(self) -> None:
        result = clips.ClipResult(video_id="dQw4w9WgXcQ", title="Song (Official Video)",
                                  channel="ArtistVEVO", duration=200)
        with mock.patch.object(clips, "search", return_value=[result]), \
             mock.patch.object(clips, "resolve_stream", return_value="stream"), \
             mock.patch.object(clips, "looks_static", return_value=False), \
             mock.patch.object(clips, "estimate_offset", return_value=7.6):
            entry = clips.prepare_entry(self.T(), "song-url")
        self.assertIsNotNone(entry)
        self.assertTrue(entry.verified)
        self.assertTrue(entry.synced)
        self.assertEqual(entry.offset, 7.6)
        cached = clips.get("h1")
        self.assertEqual(cached.offset, 7.6)
        self.assertTrue(cached.synced)

    def test_prepare_skips_static_uploads(self) -> None:
        static = clips.ClipResult(video_id="aaaaaaaaaaa", title="Song", channel="Artist - Topic", duration=200)
        good = clips.ClipResult(video_id="bbbbbbbbbbb", title="Song [Music Video]", channel="Chan", duration=200)
        ranked = clips.rank([static, good], "Song", "Artist", 200.0)
        self.assertEqual(ranked[0].video_id, "bbbbbbbbbbb")
        # The best-ranked upload turns out to be a static image: fall through.
        with mock.patch.object(clips, "search", return_value=[static, good]), \
             mock.patch.object(clips, "resolve_stream", return_value="stream"), \
             mock.patch.object(clips, "looks_static", side_effect=[True, False]), \
             mock.patch.object(clips, "estimate_offset", return_value=None):
            entry = clips.prepare_entry(self.T(), "song-url")
        self.assertEqual(entry.video_id, ranked[1].video_id)

    def test_manual_offset_is_kept(self) -> None:
        clips.put("h1", clips.ClipEntry(url="https://youtu.be/aaaaaaaaaaa", offset=4.0,
                                        verified=True, synced=True))
        with mock.patch.object(clips, "estimate_offset") as estimate:
            entry = clips.prepare_entry(self.T(), "song-url")
        estimate.assert_not_called()
        self.assertEqual(entry.offset, 4.0)


if __name__ == "__main__":
    unittest.main()
