"""Unit tests for the Subsonic/Navidrome bridge (mocked HTTP)."""

import json
import unittest

import httpx

from swingmusic_tui.api import Track
from swingmusic_tui.subsonic import (
    NavidromeBridge,
    SubsonicClient,
    SubsonicError,
    TrackIdResolver,
    duration_matches,
    normalize_rel_path,
    strip_media_root,
)


def subsonic_response(payload: dict) -> dict:
    return {"subsonic-response": payload}


class MockHandler(httpx.BaseTransport):
    def __init__(self, responder) -> None:
        self.responder = responder
        self.calls: list[tuple[str, dict]] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((str(request.url), dict(request.url.params)))
        return httpx.Response(200, json=self.responder(request))


def make_client(responder) -> tuple[SubsonicClient, MockHandler]:
    handler = MockHandler(responder)
    client = SubsonicClient(
        "http://navidrome:4533",
        username="rutytoi",
        password="secret",
        client=httpx.Client(transport=handler),
    )
    return client, handler


class TestAuth(unittest.TestCase):
    def test_login(self):
        client, handler = make_client(
            lambda request: subsonic_response({"accessToken": "tok123", "user": {"id": "1"}})
        )
        ok = client.login()
        self.assertTrue(ok)
        self.assertEqual(client.token, "tok123")
        url, params = handler.calls[0]
        self.assertIn("/rest/login.view", url)
        self.assertEqual(params["u"], "rutytoi")
        self.assertEqual(params["p"], "secret")
        self.assertEqual(params["v"], "1.16.1")
        self.assertEqual(params["c"], "swingmusic-tui")

    def test_token_auth_params(self):
        client, handler = make_client(
            lambda request: subsonic_response({"playlist": [], "current": 0})
        )
        client.token = "tok"
        client.request("getPlayQueue.view")
        url, params = handler.calls[0]
        self.assertIn("/rest/getPlayQueue.view", url)
        self.assertEqual(params["t"], "tok")

    def test_error_raises(self):
        client, handler = make_client(
            lambda request: subsonic_response({"status": "failed", "error": {"code": 40, "message": "Wrong username or password"}})
        )
        with self.assertRaises(SubsonicError):
            client.request("ping.view")


class TestPaths(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize_rel_path("/music/Artist/01 - Song.mp3"), "Artist/01 - Song.mp3")
        self.assertEqual(normalize_rel_path("Artist\\01 - Song.mp3"), "Artist/01 - Song.mp3")
        self.assertEqual(strip_media_root("/music/Artist/01 - Song.mp3"), "Artist/01 - Song.mp3")
        self.assertEqual(strip_media_root("Artist/01 - Song.mp3"), "Artist/01 - Song.mp3")

    def test_duration_match(self):
        self.assertTrue(duration_matches(180, 182))
        self.assertTrue(duration_matches(180, 179))
        self.assertFalse(duration_matches(180, 185))
        self.assertFalse(duration_matches(None, 180))


class TestResolver(unittest.TestCase):
    def test_id_by_path(self):
        songs = [
            {"id": "nd-1", "title": "Song", "path": "/music/Artist/01 - Song.mp3"},
            {"id": "nd-2", "title": "Other", "path": "/music/Other.mp3"},
        ]

        def responder(request):
            return subsonic_response({"results": songs})

        client, _ = make_client(responder)
        client.token = "tok"
        resolver = TrackIdResolver(client)
        self.assertEqual(resolver.id_by_path("/music/Artist/01 - Song.mp3"), "nd-1")
        self.assertEqual(resolver.id_by_path("/music/Missing.mp3"), None)

    def test_id_for_track_fallback(self):
        songs = [
            {"id": "nd-1", "title": "Song", "artist": "Artist", "length": 200},
        ]

        def responder(request):
            return subsonic_response({"results": songs})

        client, _ = make_client(responder)
        client.token = "tok"
        resolver = TrackIdResolver(client)
        track = Track(trackhash="sm-1", title="Song", filepath="", artists="Artist", duration=200)
        self.assertEqual(resolver.id_for_track(track), "nd-1")

    def test_tracks_for_ids_matches_known(self):
        songs = [{"id": "nd-1", "title": "Song", "artist": "Artist", "length": 200, "path": "/music/Song.mp3"}]

        def responder(request):
            return subsonic_response({"results": songs} if "search" in str(request.url) else {"title": "Song", "artist": "Artist", "length": 200, "path": "/music/Song.mp3"})

        client, _ = make_client(responder)
        client.token = "tok"
        resolver = TrackIdResolver(client)
        known = [Track(trackhash="sm-1", title="Song", filepath="/music/Song.mp3", artists="Artist", duration=200)]
        out = resolver.tracks_for_ids(["nd-1"], known)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].trackhash, "sm-1")


class TestBridge(unittest.TestCase):
    def test_push(self):
        class FakeResolver:
            def __init__(self):
                self.calls = []

            def id_for_track(self, track):
                return f"nd-{track.trackhash}"

        tracks = [
            Track(trackhash="a", title="A", filepath=""),
            Track(trackhash="b", title="B", filepath=""),
        ]

        class FakeClient:
            def __init__(self):
                self.saved = None

            def save_play_queue(self, playlist, current):
                self.saved = (playlist, current)
                return {}

        fake_client = FakeClient()
        bridge = NavidromeBridge(fake_client, resolver=FakeResolver())
        self.assertTrue(bridge.push(tracks, 1, 12.5))
        self.assertEqual(bridge.queue_ids, ["nd-a", "nd-b"])
        self.assertEqual(bridge.current, 1)
        self.assertEqual(bridge.position_ms, 12500)
        self.assertEqual(fake_client.saved, (["nd-a", "nd-b"], 1))

    def test_push_unresolvable(self):
        class FakeResolver:
            def id_for_track(self, track):
                return None

        bridge = NavidromeBridge(None, resolver=FakeResolver())
        tracks = [Track(trackhash="a", title="A", filepath="")]
        self.assertFalse(bridge.push(tracks, 0, 0.0))


class TestPlayQueueHTTP(unittest.TestCase):
    def test_get_play_queue_and_pull(self):
        def responder(request):
            url = str(request.url)
            if "getPlayQueue.view" in url:
                return subsonic_response({"playlist": [{"id": "nd-1", "position": 5000}], "current": 0})
            if "getSongInfo" in url:
                return subsonic_response({"id": "nd-1", "title": "Song", "artist": "Artist", "length": 200, "path": "/music/Song.mp3"})
            raise AssertionError(url)

        handler = MockHandler(responder)
        client = SubsonicClient("http://navidrome:4533", token="tok", client=httpx.Client(transport=handler))
        payload = client.get_play_queue()
        self.assertEqual(payload["current"], 0)
        bridge = NavidromeBridge(client)
        result = bridge.pull()
        self.assertIsNotNone(result)
        tracks, index, position = result
        self.assertEqual(len(tracks), 1)
        self.assertEqual(index, 0)
        self.assertEqual(position, 5.0)

    def test_save_play_queue_http(self):
        def responder(request):
            url = str(request.url)
            if "savePlayQueue.view" in url:
                return subsonic_response({"status": "ok", "playlist": [{"id": "nd-1"}], "current": 0})
            raise AssertionError(url)

        handler = MockHandler(responder)
        client = SubsonicClient("http://navidrome:4533", token="tok", client=httpx.Client(transport=handler))

        class FakeResolver:
            def id_for_track(self, track):
                return "nd-" + track.trackhash

        bridge = NavidromeBridge(client, resolver=FakeResolver())
        tracks = [Track(trackhash="a", title="A", filepath="")]
        self.assertTrue(bridge.push(tracks, 0, 1.0))
        url, params = handler.calls[0]
        self.assertIn("savePlayQueue.view", url)
        self.assertIn("playlist=nd-a", url)
        self.assertEqual(int(params["current"]), 0)


class TestSaltFlow(unittest.TestCase):
    def test_fetch_salt_navidrome_flow(self):
        import base64
        import hashlib

        def responder(request):
            if "salt.view" in str(request.url):
                return subsonic_response({"salt": "thesalt"})
            raise AssertionError(str(request.url))

        handler = MockHandler(responder)
        client = SubsonicClient(
            "http://navidrome:4533",
            username="u",
            password="p",
            client=httpx.Client(transport=handler),
        )
        self.assertTrue(client.fetch_salt())
        self.assertEqual(client.salt, "thesalt")
        expected = base64.b64encode(hashlib.sha1(("p" + "thesalt").encode()).digest()).decode()
        self.assertEqual(client.token, expected)

        def queue_responder(request):
            if "getPlayQueue.view" in str(request.url):
                return subsonic_response({"playlist": [], "current": 0})
            raise AssertionError(str(request.url))

        handler2 = MockHandler(queue_responder)
        client._client = httpx.Client(transport=handler2)
        client.request("getPlayQueue.view")
        url, params = handler2.calls[0]
        self.assertEqual(params["u"], "u")
        self.assertEqual(params["s"], "thesalt")
        self.assertEqual(params["t"], expected)


if __name__ == "__main__":
    unittest.main()
