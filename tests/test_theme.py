import unittest

from swingmusic_tui import theme


class PaletteTests(unittest.TestCase):
    def test_every_palette_defines_every_role(self) -> None:
        for name, palette in theme.PALETTES.items():
            with self.subTest(name=name):
                self.assertEqual(set(palette), set(theme.ROLES))

    def test_css_variables_cover_roles(self) -> None:
        variables = theme.css_variables("nord")
        self.assertEqual(len(variables), len(theme.ROLES))
        self.assertTrue(all(key.startswith("sw-") for key in variables))
        self.assertEqual(variables["sw-accent"], theme.PALETTES["nord"]["accent"])
        # Underscores become hyphens so both sides agree on the name.
        self.assertEqual(variables["sw-fg_bright".replace("_", "-")], "#eceff4")

    def test_unknown_theme_falls_back(self) -> None:
        self.assertEqual(theme.set_theme("does-not-exist"), theme.DEFAULT_THEME)
        self.assertEqual(theme.C.accent, theme.PALETTES[theme.DEFAULT_THEME]["accent"])

    def test_set_theme_updates_colors(self) -> None:
        theme.set_theme("gruvbox")
        try:
            self.assertEqual(theme.C.accent, theme.PALETTES["gruvbox"]["accent"])
            self.assertEqual(theme.C.pink, theme.PALETTES["gruvbox"]["pink"])
        finally:
            theme.set_theme(theme.DEFAULT_THEME)

    def test_label(self) -> None:
        self.assertEqual(theme.label("catppuccin"), "Catppuccin")
