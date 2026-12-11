import unittest

from swingmusic_tui.api import SwingMusicAPI, Track


class FakeResponse:
    def __init__(self, data, status_code=200) -> None:
        self._data = data
        self.status_code = status_code

    def json(self):
        return self._data

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeClient:
    def __init__(self, data) -> None:
        self.data = data
        self.calls: list[tuple[str, dict]] = []

    def post(self, url, json=None):
        self.calls.append((url, json or {}))
        return FakeResponse(self.data)


def make_api(data) -> SwingMusicAPI:
    api = SwingMusicAPI("http://server", "token")
    api._client = FakeClient(data)
    return api


def make_track() -> Track:
    return Track(trackhash="abc123", title="Fuel", filepath="/music/Fuel.mp3")


class GetLyricsTests(unittest.TestCase):
    def test_synced_lyrics(self) -> None:
        api = make_api(
            {
                "synced": True,
                "lyrics": [
                    {"time": 6005.0, "text": "first line", "words": [{"text": "first"}]},
                    {"time": 8070, "text": "second line"},
                ],
                "copyright": "",
            }
        )
        synced, lines = api.get_lyrics(make_track())
        self.assertTrue(synced)
        self.assertEqual(lines, [(6005, "first line"), (8070, "second line")])

    def test_unsynced_lyrics(self) -> None:
        api = make_api({"synced": False, "lyrics": ["line one", "line two"]})
        synced, lines = api.get_lyrics(make_track())
        self.assertFalse(synced)
        self.assertEqual(lines, [(0, "line one"), (0, "line two")])

    def test_plain_string_lyrics(self) -> None:
        api = make_api({"lyrics": "a\nb\n"})
        synced, lines = api.get_lyrics(make_track())
        self.assertFalse(synced)
        self.assertEqual([text for _, text in lines], ["a", "b"])

    def test_no_lyrics(self) -> None:
        api = make_api({"error": "No lyrics found"})
        self.assertEqual(api.get_lyrics(make_track()), (False, []))

    def test_request_payload(self) -> None:
        api = make_api({"lyrics": []})
        api.get_lyrics(make_track())
        url, payload = api._client.calls[0]
        self.assertTrue(url.endswith("/lyrics"))
        self.assertEqual(payload["trackhash"], "abc123")
        self.assertEqual(payload["filepath"], "/music/Fuel.mp3")


if __name__ == "__main__":
    unittest.main()
