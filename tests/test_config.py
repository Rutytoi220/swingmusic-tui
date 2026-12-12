"""Unit tests for the AppConfig [subsonic]/[navidrome] section handling."""

import json
import tempfile
import unittest
from pathlib import Path

from swingmusic_tui import config as config_mod
from swingmusic_tui.config import AppConfig, NavidromeConfig, SubsonicConfig


class TestConfigSections(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._orig_dir = config_mod.CONFIG_DIR
        self._orig_file = config_mod.CONFIG_FILE
        config_mod.CONFIG_DIR = self.tmp
        config_mod.CONFIG_FILE = self.tmp / "config.json"

    def tearDown(self):
        config_mod.CONFIG_DIR = self._orig_dir
        config_mod.CONFIG_FILE = self._orig_file

    def _write(self, payload: dict) -> None:
        self.tmp.mkdir(parents=True, exist_ok=True)
        config_mod.CONFIG_FILE.write_text(json.dumps(payload), encoding="utf-8")

    def test_load_navidrome_section(self):
        self._write(
            {
                "server_url": "http://swing:4534",
                "navidrome": {
                    "url": "http://navidrome:4533",
                    "username": "navidrome",
                    "password": "secret",
                    "auto_pull_on_start": True,
                },
            }
        )
        cfg = AppConfig.load()
        self.assertIsInstance(cfg.navidrome, NavidromeConfig)
        self.assertEqual(cfg.navidrome.url, "http://navidrome:4533")
        self.assertEqual(cfg.navidrome.username, "navidrome")
        self.assertEqual(cfg.navidrome.password, "secret")
        self.assertTrue(cfg.navidrome.auto_pull_on_start)
        self.assertFalse(cfg.navidrome.auto_sync_on_pause)

    def test_load_subsonic_section_with_unknown_keys_ignored(self):
        self._write(
            {
                "server_url": "http://swing:4534",
                "subsonic": {
                    "url": "http://navidrome:4533",
                    "username": "navidrome",
                    "password": "secret",
                    "auto_sync_on_pause": True,
                    "bogus_option": 1,
                },
            }
        )
        cfg = AppConfig.load()
        self.assertIsInstance(cfg.subsonic, SubsonicConfig)
        self.assertEqual(cfg.subsonic.url, "http://navidrome:4533")
        self.assertTrue(cfg.subsonic.auto_sync_on_pause)
        self.assertEqual(cfg.subsonic.auto_pull_on_start, False)

    def test_save_round_trip_navidrome(self):
        cfg = AppConfig(server_url="http://swing:4534")
        cfg.navidrome = NavidromeConfig(url="http://navidrome:4533", username="navidrome", password="secret")
        cfg.save()
        loaded = AppConfig.load()
        self.assertIsInstance(loaded.navidrome, NavidromeConfig)
        self.assertEqual(loaded.navidrome.url, "http://navidrome:4533")
        self.assertEqual(loaded.navidrome.username, "navidrome")
        self.assertEqual(loaded.navidrome.password, "secret")

    def test_no_section_by_default(self):
        cfg = AppConfig.load()
        self.assertIsNone(cfg.navidrome)
        self.assertIsNone(cfg.subsonic)


if __name__ == "__main__":
    unittest.main()


class ClipIntroConfigTests(unittest.TestCase):
    def test_default_off(self) -> None:
        from swingmusic_tui.config import AppConfig

        self.assertEqual(AppConfig().clip_intro, "off")

    def test_round_trips_through_save(self) -> None:
        import json
        import tempfile
        from pathlib import Path
        from unittest import mock

        from swingmusic_tui import config

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            with mock.patch.object(config, "CONFIG_FILE", path):
                cfg = config.AppConfig()
                cfg.clip_intro = "on"
                cfg.save()
                self.assertEqual(json.loads(path.read_text())["clip_intro"], "on")
                self.assertEqual(config.AppConfig.load().clip_intro, "on")


class ThemeConfigTests(unittest.TestCase):
    def test_default_theme(self) -> None:
        from swingmusic_tui.config import AppConfig

        self.assertEqual(AppConfig().theme, "midnight")
