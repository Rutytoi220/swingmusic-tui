"""Terminal graphics helpers: kitty image protocol payloads and placeholders."""

from __future__ import annotations

import base64
import io
import os

from rich.text import Text

# Placeholder character used by the kitty graphics protocol (Unicode placeholders).
KITTY_PLACEHOLDER_CELL = "\U0010EEEE"

# Combining diacritics that encode row/column numbers, from kitty's
# rowcolumn-diacritics.txt (first 32 entries; covers every grid we draw).
_KITTY_ROWCOL_DIACRITICS = (
    0x0305, 0x030D, 0x030E, 0x0310, 0x0312, 0x033D, 0x033E, 0x033F,
    0x0346, 0x034A, 0x034B, 0x034C, 0x0350, 0x0351, 0x0352, 0x0357,
    0x035B, 0x0363, 0x0364, 0x0365, 0x0366, 0x0367, 0x0368, 0x0369,
    0x036A, 0x036B, 0x036C, 0x036D, 0x036E, 0x036F, 0x0483, 0x0484,
)


def kitty_graphics_enabled() -> bool:
    """Whether cover art should use kitty's image protocol instead of half-blocks.

    Set SWINGMUSIC_TUI_IMAGES=kitty (or =blocks) to force either renderer.
    """
    pref = os.environ.get("SWINGMUSIC_TUI_IMAGES", "").strip().lower()
    if pref in {"kitty", "graphics", "on", "1", "true"}:
        return True
    if pref in {"blocks", "block", "halfblock", "halfblocks", "off", "0", "false", "none"}:
        return False
    if os.environ.get("KITTY_WINDOW_ID"):
        return True
    return "kitty" in os.environ.get("TERM", "").lower() or os.environ.get("TERM_PROGRAM", "").lower() == "kitty"


def _kitty_png(img_bytes: bytes, size: int = 512) -> bytes:
    """Center-crop to a square and re-encode as PNG for the graphics protocol."""
    from PIL import Image

    im = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    w, h = im.size
    side = min(w, h)
    left = (w - side) // 2
    top = (h - side) // 2
    im = im.crop((left, top, left + side, top + side))
    im = im.resize((size, size), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _chunked_apc(keys: str, data: str) -> str:
    chunks = [data[i : i + 4096] for i in range(0, len(data), 4096)] or [""]
    out: list[str] = []
    for idx, chunk in enumerate(chunks):
        more = ",m=1" if idx < len(chunks) - 1 else ""
        head = keys if idx == 0 else ""
        out.append(f"\x1b_G{head}{more};{chunk}\x1b\\")
    return "".join(out)


def kitty_image_payload(img_bytes: bytes, image_id: int, cols: int, rows: int) -> str:
    """Escape sequence that uploads a cover and creates a virtual placement for it."""
    if not img_bytes or not (0 < image_id <= 0xFFFFFF) or cols <= 0 or rows <= 0:
        return ""
    try:
        data = base64.standard_b64encode(_kitty_png(img_bytes)).decode("ascii")
    except Exception:
        return ""
    keys = f"a=T,f=100,q=2,U=1,i={image_id},c={cols},r={rows}"
    return _chunked_apc(keys, data)


def kitty_png_payload(png: bytes, image_id: int, cols: int, rows: int) -> str:
    """Upload already-encoded PNG data (used for video frames)."""
    if not png or not (0 < image_id <= 0xFFFFFF) or cols <= 0 or rows <= 0:
        return ""
    data = base64.standard_b64encode(png).decode("ascii")
    keys = f"a=T,f=100,q=2,U=1,i={image_id},c={cols},r={rows}"
    return _chunked_apc(keys, data)


def kitty_delete_payload(image_id: int) -> str:
    """Escape sequence that frees an uploaded image from the terminal's memory."""
    return f"\x1b_Ga=d,d=i,i={image_id},q=2\x1b\\"


def kitty_placeholder(image_id: int, cols: int, rows: int) -> Text:
    """A grid of Unicode placeholder cells that kitty replaces with the image."""
    style = f"#{image_id:06x}"
    text = Text()
    for row in range(rows):
        text.append(
            "".join(
                KITTY_PLACEHOLDER_CELL
                + chr(_KITTY_ROWCOL_DIACRITICS[row % len(_KITTY_ROWCOL_DIACRITICS)])
                + chr(_KITTY_ROWCOL_DIACRITICS[col % len(_KITTY_ROWCOL_DIACRITICS)])
                + chr(_KITTY_ROWCOL_DIACRITICS[0])
                for col in range(cols)
            ),
            style=style,
        )
        if row < rows - 1:
            text.append("\n")
    return text
