import io
import os
import unittest
from unittest import mock

from PIL import Image

from swingmusic_tui.app import (
    KITTY_PLACEHOLDER_CELL,
    kitty_delete_payload,
    kitty_graphics_enabled,
    kitty_image_payload,
    kitty_placeholder,
    render_cover_art,
)
from swingmusic_tui.graphics import kitty_png_payload


def make_png(size=(64, 64), color=(200, 40, 40)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


class KittyPlaceholderTests(unittest.TestCase):
    def test_placeholder_grid(self) -> None:
        text = kitty_placeholder(0x123456, cols=4, rows=3)
        lines = text.plain.split("\n")
        self.assertEqual(len(lines), 3)
        for line in lines:
            # Each cell is the placeholder marker plus three combining diacritics.
            self.assertEqual(len(line), 4 * 4)
            self.assertTrue(line.startswith(KITTY_PLACEHOLDER_CELL))

    def test_placeholder_uses_image_id_as_foreground(self) -> None:
        text = kitty_placeholder(0x123456, cols=2, rows=2)
        styles = {str(span.style) for span in text.spans}
        self.assertTrue(any("#123456" in s for s in styles))


class KittyPayloadTests(unittest.TestCase):
    def test_payload_uploads_then_places(self) -> None:
        payload = kitty_image_payload(make_png(), image_id=42, cols=8, rows=4)
        self.assertTrue(payload.startswith("\x1b_G"))
        self.assertTrue(payload.endswith("\x1b\\"))
        commands = payload.split("\x1b_G")[1:]
        head = commands[0].split(";", 1)[0]
        for key in ("i=42", "m=0", "f=100", "q=2"):
            self.assertIn(key, head)
        placement = commands[-1].split(";", 1)[0]
        for key in ("a=p", "i=42", "c=8", "r=4", "U=1"):
            self.assertIn(key, placement)

    def test_payload_is_chunked(self) -> None:
        # Random noise compresses poorly, forcing multiple 4096-byte chunks.
        noise = Image.effect_noise((256, 256), 100).convert("RGB")
        buf = io.BytesIO()
        noise.save(buf, format="PNG")
        payload = kitty_image_payload(buf.getvalue(), image_id=7, cols=8, rows=4)
        self.assertGreater(payload.count("\x1b_G"), 1)
        self.assertIn("m=1", payload)

    def test_invalid_inputs_return_empty(self) -> None:
        self.assertEqual(kitty_image_payload(b"", image_id=1, cols=4, rows=2), "")
        self.assertEqual(kitty_image_payload(make_png(), image_id=0, cols=4, rows=2), "")
        self.assertEqual(kitty_image_payload(b"not an image", image_id=1, cols=4, rows=2), "")

    def test_delete_payload(self) -> None:
        self.assertEqual(kitty_delete_payload(42), "\x1b_Ga=d,d=i,i=42,q=2\x1b\\")

    def test_png_payload_for_video_frames(self) -> None:
        payload = kitty_png_payload(make_png(), image_id=0xE0FF01, cols=64, rows=18)
        commands = payload.split("\x1b_G")[1:]
        head = commands[0].split(";", 1)[0]
        for key in (f"i={0xE0FF01}", "f=100", "q=2"):
            self.assertIn(key, head)
        placement = commands[-1].split(";", 1)[0]
        for key in ("a=p", f"i={0xE0FF01}", "c=64", "r=18", "U=1"):
            self.assertIn(key, placement)
        self.assertEqual(kitty_png_payload(b"", 1, 4, 2), "")
        self.assertEqual(kitty_png_payload(make_png(), 0xFFFFFF + 1, 4, 2), "")


class DetectionTests(unittest.TestCase):
    def test_forces_and_detects(self) -> None:
        cases = [
            ({"SWINGMUSIC_TUI_IMAGES": "kitty"}, True),
            ({"SWINGMUSIC_TUI_IMAGES": "blocks"}, False),
            ({"KITTY_WINDOW_ID": "3"}, True),
            ({"TERM": "xterm-kitty"}, True),
            ({"TERM_PROGRAM": "kitty"}, True),
            ({"TERM": "xterm-256color", "TERM_PROGRAM": "iTerm.app"}, False),
        ]
        for env, expected in cases:
            with self.subTest(env=env):
                with mock.patch.dict(os.environ, env, clear=True):
                    self.assertEqual(kitty_graphics_enabled(), expected)


class FallbackRenderTests(unittest.TestCase):
    def test_half_block_render(self) -> None:
        art = render_cover_art(make_png(), cols=4, rows=2)
        lines = art.plain.split("\n")
        self.assertEqual(len(lines), 2)
        self.assertEqual(len(lines[0]), 4)


if __name__ == "__main__":
    unittest.main()
