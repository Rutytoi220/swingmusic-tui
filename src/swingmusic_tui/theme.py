"""Colour palettes for the TUI.

Each palette maps semantic roles to hex colours. The same roles feed the
Textual stylesheet (through ``$sw-*`` CSS variables) and the Rich markup
strings in the code (through :data:`C`), so changing the theme recolours the
whole interface consistently.
"""

from __future__ import annotations

ROLES = (
    "fg",
    "fg_bright",
    "muted",
    "dim",
    "border",
    "sel",
    "accent",
    "accent_soft",
    "accent_border",
    "blue",
    "green",
    "yellow",
    "pink",
    "panel",
    "panel2",
    "text_soft",
)

PALETTES: dict[str, dict[str, str]] = {
    "midnight": {
        "fg": "#eef0f7",
        "fg_bright": "#ffffff",
        "muted": "#9aa0b8",
        "dim": "#6c7390",
        "border": "#2a2d3d",
        "sel": "#252942",
        "accent": "#8c52ff",
        "accent_soft": "#b197fc",
        "accent_border": "#3b3066",
        "blue": "#5c7cfa",
        "green": "#51cf66",
        "yellow": "#fcc419",
        "pink": "#ff6b81",
        "panel": "#161822",
        "panel2": "#12141c",
        "text_soft": "#c9cde0",
    },
    "nord": {
        "fg": "#d8dee9",
        "fg_bright": "#eceff4",
        "muted": "#a3aec2",
        "dim": "#7b8794",
        "border": "#3b4252",
        "sel": "#434c5e",
        "accent": "#88c0d0",
        "accent_soft": "#8fbcbb",
        "accent_border": "#4c566a",
        "blue": "#81a1c1",
        "green": "#a3be8c",
        "yellow": "#ebcb8b",
        "pink": "#bf616a",
        "panel": "#2e3440",
        "panel2": "#292e39",
        "text_soft": "#d8dee9",
    },
    "gruvbox": {
        "fg": "#ebdbb2",
        "fg_bright": "#fbf1c7",
        "muted": "#bdae93",
        "dim": "#928374",
        "border": "#3c3836",
        "sel": "#504945",
        "accent": "#d79921",
        "accent_soft": "#fabd2f",
        "accent_border": "#665c54",
        "blue": "#83a598",
        "green": "#b8bb26",
        "yellow": "#fabd2f",
        "pink": "#fb4934",
        "panel": "#282828",
        "panel2": "#1d2021",
        "text_soft": "#d5c4a1",
    },
    "catppuccin": {
        "fg": "#cdd6f4",
        "fg_bright": "#ffffff",
        "muted": "#a6adc8",
        "dim": "#7f849c",
        "border": "#313244",
        "sel": "#45475a",
        "accent": "#cba6f7",
        "accent_soft": "#b4befe",
        "accent_border": "#585b70",
        "blue": "#89b4fa",
        "green": "#a6e3a1",
        "yellow": "#f9e2af",
        "pink": "#f38ba8",
        "panel": "#1e1e2e",
        "panel2": "#181825",
        "text_soft": "#bac2de",
    },
}

THEME_NAMES = list(PALETTES)
DEFAULT_THEME = "midnight"

_current: dict[str, str] = dict(PALETTES[DEFAULT_THEME])


class _Colors:
    """Attribute access to the active palette (``C.accent`` → ``#8c52ff``)."""

    def __getattr__(self, name: str) -> str:
        try:
            return _current[name]
        except KeyError as exc:  # pragma: no cover - programming error
            raise AttributeError(name) from exc


C = _Colors()


def set_theme(name: str) -> str:
    """Activate a palette by name; unknown names fall back to the default."""
    global _current
    if name not in PALETTES:
        name = DEFAULT_THEME
    _current = dict(PALETTES[name])
    return name


def css_variables(name: str | None = None) -> dict[str, str]:
    """CSS variables (``$sw-accent`` …) for a palette."""
    palette = PALETTES.get(name or "", PALETTES[DEFAULT_THEME])
    return {f"sw-{role.replace('_', '-' )}": value for role, value in palette.items()}


def label(theme: str) -> str:
    return theme.replace("-", " ").title()
