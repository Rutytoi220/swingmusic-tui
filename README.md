# swingmusic-tui

A terminal client for [Swing Music](https://github.com/swingmx/swingmusic) (`sw-tui`).

Vim-style navigation (`hjkl`), plays audio straight from your server using `mpv` / `vlc` / `ffplay`, and works with `playerctl` / MPRIS2 media keys on Linux.

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/Rutytoi220/swingmusic-tui/main/install.sh | bash
```

Or with `uv` / `pipx`:

```bash
uv tool install git+https://github.com/Rutytoi220/swingmusic-tui
```

You'll need Python 3.11+ and `mpv` (or `vlc` / `ffmpeg`) installed.

## Usage

```bash
sw-tui
```

First time you open it, just put in your Swing Music URL, username, and password. Config is saved in `~/.config/swingmusic-tui/config.json`.

### Main keys

- `j` / `k` — move down / up (`gg` / `G` for top / bottom)
- `D` / `U` (`Ctrl+d` / `Ctrl+u`) — half-page down / up (`Ctrl+f` / `Ctrl+b` full page, `Ctrl+e` / `Ctrl+y` scroll 1 line)
- `H` / `M` — jump to top / middle of visible screen
- `h` / `l` or `Enter` — go back / open or play (`Ctrl+o` / `Backspace` jump back)
- `Ctrl+h` / `Ctrl+w w` (or `Tab`) — switch between sidebar and track list
- `Ctrl+l` — toggle lyrics for the current track (synced lyrics follow playback)
- `c` (or `Ctrl+Shift+C`) — show the track's YouTube clip in place of the album cover, muted and synced
- `1`–`6` — Home, Favorites, Albums, Artists, Playlists, Queue
- `/` — search whatever tab you're in
- `s` / `S` — sort / reverse sort
- `Space` — play / pause
- `n` / `p` — next / previous track
- `[` / `]` — seek -10s / +10s
- `-` / `+` — volume
- `z` / `r` — shuffle / repeat (with shuffle on, the Queue tab shows the upcoming shuffled playback order)
- `a` / `f` — add to queue / favorite
- `A` / `R` — go to album / go to artist
- `v` — switch artist tabs (Songs / Albums / Singles)
- `P` — push the queue to the configured Navidrome (Subsonic bridge)
- `Ctrl+p` — pull the queue from Navidrome (replaces the local queue)
- `?` — help, `q` — quit

The track that is currently playing is marked with a green `▶` in every
track list (Favorites, albums, playlists, artist songs, search results).

## MPRIS2 (KDE Connect / playerctl)

The TUI exports an MPRIS2 D-Bus service on the session bus:

- Object path: `/org/mpris/MediaPlayer2`
- Root interface: `org.mpris.MediaPlayer2` (Raise / Quit + discovery properties)
- Player interface: `org.mpris.MediaPlayer2.Player`

Supported properties: `Metadata` (title, artist, album, artUrl, length, track id),
`PlaybackStatus`, `Position` (microseconds), `Volume`, `Rate`, `LoopStatus`,
`Shuffle`, `MinimumRate`, `MaximumRate`, `CanPlay`, `CanPause`, `CanSeek`,
`CanGoNext`, `CanGoPrevious`, `CanControl`.

Supported methods: `Play`, `PlayPause`, `Pause`, `Next`, `Previous`, `Stop`,
`Seek` (microsecond offset), `SetPosition` (track id + microsecond position),
`OpenUri` (accepted, not used).

Verify with `playerctl` (needs the `playerctl` package):

```bash
# read metadata, status and position
playerctl metadata
playerctl status
playerctl position

# control playback
playerctl play
playerctl pause
playerctl next
playerctl previous
playerctl position 5        # seek to the position at 5 s (use 5+ / 5- to skip)
playerctl volume 0.5        # set volume to 50%
playerctl loop Track        # set loop status
playerctl shuffle On        # enable shuffle
```

Or with `busctl`:

```bash
busctl --address=$DBUS_SESSION_BUS_ADDRESS get-property \
  org.mpris.MediaPlayer2.swingmusic-tui /org/mpris/MediaPlayer2 \
  org.mpris.MediaPlayer2.Player PlaybackStatus
busctl --address=$DBUS_SESSION_BUS_ADDRESS introspect \
  org.mpris.MediaPlayer2.swingmusic-tui /org/mpris/MediaPlayer2
```

Any MPRIS client (KDE Connect on Android, `dbus-send`, `gdbus`, …) can call
the standard interfaces at object path `/org/mpris/MediaPlayer2`:
`org.mpris.MediaPlayer2` (root) and `org.mpris.MediaPlayer2.Player`
(playback control).

The service requests a unique bus name beginning with
`org.mpris.MediaPlayer2` (by default
`org.mpris.MediaPlayer2.swingmusic-tui`), as required by the MPRIS
specification. If that name is taken, a name with the PID appended is
used.

## Navidrome / Swing Music queue bridge

The TUI can push its local queue to a Navidrome instance (which exposes the
OpenSubsonic API under `/rest`) and pull the queue from Navidrome. Tracks are
matched by normalized relative file path first (Swing Music stores
`/music/...` paths, Navidrome stores paths relative to the music folder),
with a fallback of (artist, title, duration within ±2 s).

Configuration (optional; the bridge is enabled as soon as one of the
sections has a `url`):

```json
{
  "navidrome": {
    "url": "http://100.100.33.5:4533",
    "username": "navidrome",
    "password": "your-password"
  }
}
```

`[subsonic]` is accepted as an alias for `[navidrome]`. Auth uses either
`username` + `password` (login) or `token` (+ optional `salt`).

Options:

- `url` — Subsonic/Navidrome base URL (the `/rest` suffix is added if missing)
- `username` / `password` (or `token` / `salt`)
- `auto_sync_on_pause` — push the queue to Navidrome when playback is paused
- `auto_pull_on_start` — pull the Navidrome queue when the TUI starts

Keybindings:

- `P` — push the current queue to Navidrome (`savePlayQueue.view`)
- `Ctrl+p` — pull the Navidrome queue (replaces the local queue and seeks
  to the Navidrome position)

Track ID resolution (push): for each queued Swing Music track, look up the
Navidrome track id by relative file path; if that fails, fall back to
(artist, title, duration ±2 s) via `search.view`. Pull resolves the
Navidrome ids back to Swing Music tracks (by path, then artist/title/
duration), replaces the local queue, and seeks to the pulled position.

A ready-to-copy example (with placeholder credentials) is in
[`example-config.json`](example-config.json).

## Cover art

Cover art in the Queue tab and on artist pages is drawn with the
[kitty graphics protocol](https://sw.kovidgoyal.net/kitty/graphics-protocol/)
when the TUI is running inside kitty (detected via `KITTY_WINDOW_ID` /
`TERM`). Inside kitty, images are sent once and placed with Unicode
placeholders, so they survive redraws, resizes and scrolling.

In any other terminal (or when kitty support is off) the TUI falls back to
truecolor half-block art, which works everywhere.

Override detection with an environment variable:

```bash
SWINGMUSIC_TUI_IMAGES=kitty sw-tui   # force real images
SWINGMUSIC_TUI_IMAGES=blocks sw-tui  # force half-block art
```

## Lyrics

`Ctrl+l` toggles a lyrics panel for the current track. Lyrics come from the
Swing Music server (`POST /lyrics`), so whatever the web client shows is
what the TUI shows:

- Synced lyrics highlight the current line and auto-scroll as the song plays
- Unsynced lyrics are shown as plain text
- `j` / `k`, `g` / `G`, `D` / `U` scroll; `Ctrl+l` or `Esc` closes

## Clips (YouTube sync)

Press `c` (or `Ctrl+Shift+C`, if your terminal forwards it) to replace the
now-playing album cover with the track's YouTube clip: the TUI searches YouTube
for the playing track and streams video frames into the cover panel using
kitty's graphics protocol. The clip is always silent — the Swing Music track
keeps playing its own audio. While the song is paused a single frame at the
current position stays on screen. Press `c` again to bring the cover back.

The cover panel lives in the Queue view, so toggling the clip jumps there.
While the clip is on, other views hide it (rendering idles until you return).
The video keeps its real shape (letterboxed inside the panel, never cropped).

Sync uses an offset, because music videos often have an intro:

```
video_time = song_position + offset
```

So if the song starts at 0:00 but the actual music starts at 0:10 in the video,
set the offset to `+10s`. Press `,` / `.` to nudge it by 0.1 s, `{` / `}`
by 1 s; the offset is saved per track in
`~/.config/swingmusic-tui/clips.json`. Seeks (`[` / `]`) and track skips are
followed automatically — the clip resyncs itself.

Playback is driven off the song clock rather than a wall clock: frames are
held or dropped by a few milliseconds to stay locked to the audio, ffmpeg's
stream-open latency is measured and compensated, and the playing position is
interpolated between backend samples (cvlc only reports whole seconds), which
keeps the clip within about ±0.05 s of the song.

Keys while the clip is on:

- `c` — hide the clip and restore the album cover
- `,` / `.`, `{` / `}` — adjust the offset ±0.1s / ±1s (saved automatically)
- `C` — search again and pick from the YouTube results
- `u` — paste a specific YouTube URL
- `Space`, `n` / `p`, `[` / `]` — pause, skip and seek as usual
- `i` — settings

### Settings

Press `i` for the settings screen. Every row is a switcher — `j`/`k` to move,
`h`/`l` (or `Enter`) to change the value in place:

| Setting | Values |
| --- | --- |
| Theme | Midnight, Nord, Gruvbox, Catppuccin |
| See clip intro | Off, Only when the clip is on, Always |
| Clip intro length | 5–45 s (default 10) |
| Shuffle | Off / On |
| Repeat | Off / All / One |
| Volume | 0–100% |

Changes apply immediately and are saved to `config.json` (`theme`,
`clip_intro`, `clip_intro_seconds`, `shuffle`, `repeat`, `volume`).

Themes recolour the whole interface — panels, borders, selection, accents and
the Rich markup (status line, markers, progress bar) come from a single
palette, so nothing is left in the old colours.

### Clip intro

Music videos often open with something before the music: a lead-in, a cold
open, or just the intro of the song. Press `i` and pick how it should play
when a track starts:

- **Off** — the clip jumps straight to the music.
- **Only when the clip is on** — the intro plays only while the cover clip is
  shown.
- **Always** — the intro plays even with the clip off (its audio only).

While the intro plays the song is held at 0:00 and the **clip plays from 0:00
with its own audio** (and video, when the cover clip is on). When the intro
ends the clip is muted and the downloaded song starts **from the point the
clip reached** — so nothing is heard twice and the two stay in sync.

How long is the intro? `Clip intro length` (default 10 s) sets it; if the
video genuinely starts later than the song (a real lead-in, detected
automatically from the audio), the lead-in wins so nothing of the video is
skipped. The song then resumes at `clip length − lead-in`.

The sync offset is detected automatically the first time a clip is used: the
song's audio and the clip's audio are compared (loudness envelopes) and the
shift that aligns them is stored in `clips.json`. That also means clips start
already in sync, and you can still fine-tune by ear with `,` / `.`.

The first time a track is opened the best search result is used automatically;
`clips.json` remembers your choice. Searches prefer real music videos: uploads
that only show a static album cover (official audio, lyric videos, YouTube's
auto-generated "Artist - Topic" tracks) are ranked down, and the chosen video
is verified by comparing two frames — if it never changes, the next candidate
is tried. Clips need `yt-dlp` and `ffmpeg` installed, and only work in a
terminal that supports the kitty graphics protocol.

If YouTube asks yt-dlp to sign in (bot check), export browser cookies in
Netscape format to `~/.config/swingmusic-tui/cookies.txt`; they are picked up
automatically.

## Configuration

Config lives in `~/.config/swingmusic-tui/config.json`. See
[`example-config.json`](example-config.json) for a template.

## Tests

```bash
PYTHONPATH=src python -m unittest discover -s tests
```

Requires `httpx` (and `dbus_next` for the MPRIS tests).

## License

MIT
