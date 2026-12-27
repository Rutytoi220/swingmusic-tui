use ratatui::style::Color;

#[derive(Clone, Copy)]
pub struct Theme {
    pub name: &'static str,
    pub fg: Color,
    pub fg_bright: Color,
    pub muted: Color,
    pub dim: Color,
    pub border: Color,
    pub sel: Color,
    pub subtle_sel: Color,
    pub accent: Color,
    pub accent_border: Color,
    pub green: Color,
    pub yellow: Color,
    pub pink: Color,
}

pub const THEME_NAMES: [&str; 4] = ["midnight", "nord", "gruvbox", "catppuccin"];

pub fn get_theme(name: &str) -> Theme {
    match name {
        "nord" => Theme {
            name: "nord",
            fg: Color::Rgb(0xd8, 0xde, 0xe9),
            fg_bright: Color::Rgb(0xec, 0xef, 0xf4),
            muted: Color::Rgb(0xa3, 0xae, 0xc2),
            dim: Color::Rgb(0x7b, 0x87, 0x94),
            border: Color::Rgb(0x3b, 0x42, 0x52),
            sel: Color::Rgb(0x5e, 0x81, 0xac),
            subtle_sel: Color::Rgb(0x43, 0x4c, 0x5e),
            accent: Color::Rgb(0x88, 0xc0, 0xd0),
            accent_border: Color::Rgb(0x4c, 0x56, 0x6a),
            green: Color::Rgb(0xa3, 0xbe, 0x8c),
            yellow: Color::Rgb(0xeb, 0xcb, 0x8b),
            pink: Color::Rgb(0xbf, 0x61, 0x6a),
        },
        "gruvbox" => Theme {
            name: "gruvbox",
            fg: Color::Rgb(0xeb, 0xdb, 0xb2),
            fg_bright: Color::Rgb(0xfb, 0xf1, 0xc7),
            muted: Color::Rgb(0xbd, 0xae, 0x93),
            dim: Color::Rgb(0x92, 0x83, 0x74),
            border: Color::Rgb(0x3c, 0x38, 0x36),
            sel: Color::Rgb(0x98, 0x97, 0x1a),
            subtle_sel: Color::Rgb(0x50, 0x49, 0x45),
            accent: Color::Rgb(0xfa, 0xbd, 0x2f),
            accent_border: Color::Rgb(0x66, 0x5c, 0x54),
            green: Color::Rgb(0xb8, 0xbb, 0x26),
            yellow: Color::Rgb(0xfa, 0xbd, 0x2f),
            pink: Color::Rgb(0xfb, 0x49, 0x34),
        },
        "catppuccin" => Theme {
            name: "catppuccin",
            fg: Color::Rgb(0xcd, 0xd6, 0xf4),
            fg_bright: Color::Rgb(0xff, 0xff, 0xff),
            muted: Color::Rgb(0xa6, 0xad, 0xc8),
            dim: Color::Rgb(0x7f, 0x84, 0x9c),
            border: Color::Rgb(0x31, 0x32, 0x44),
            sel: Color::Rgb(0x58, 0x5b, 0x70),
            subtle_sel: Color::Rgb(0x45, 0x47, 0x5a),
            accent: Color::Rgb(0xcb, 0xa6, 0xf7),
            accent_border: Color::Rgb(0x58, 0x5b, 0x70),
            green: Color::Rgb(0xa6, 0xe3, 0xa1),
            yellow: Color::Rgb(0xf9, 0xe2, 0xaf),
            pink: Color::Rgb(0xf3, 0x8b, 0xa8),
        },
        _ => Theme {
            name: "midnight",
            fg: Color::Rgb(226, 224, 242),
            fg_bright: Color::Rgb(255, 255, 255),
            muted: Color::Rgb(148, 142, 184),
            dim: Color::Rgb(108, 102, 142),
            border: Color::Rgb(54, 48, 84),
            sel: Color::Rgb(86, 110, 240),
            subtle_sel: Color::Rgb(36, 32, 58),
            accent: Color::Rgb(168, 128, 255),
            accent_border: Color::Rgb(110, 86, 180),
            green: Color::Rgb(80, 250, 123),
            yellow: Color::Rgb(241, 250, 140),
            pink: Color::Rgb(255, 121, 198),
        },
    }
}

pub fn next_theme(current: &str) -> &'static str {
    let idx = THEME_NAMES
        .iter()
        .position(|&n| n == current)
        .unwrap_or(0);
    THEME_NAMES[(idx + 1) % THEME_NAMES.len()]
}
