mod api;
mod clips;
mod config;
mod discord_rpc;
mod mpris;
mod offline_pl;
mod player;
mod popularity;
mod scrobble;
mod subsonic;
mod sync;
mod theme;

use api::{ApiClient, ArtistPage, TopSearchResult};
use config::{
    load_library_cache, load_session, resolve_local_path, save_library_cache, scan_local_tracks,
    Album, AppConfig, Artist, LibraryCache, Playlist, Track,
};
use theme::{get_theme, next_theme, Theme};
use crossterm::event::{self, Event, KeyCode, KeyEventKind, KeyModifiers};
use crossterm::execute;
use crossterm::terminal::{
    disable_raw_mode, enable_raw_mode, EnterAlternateScreen, LeaveAlternateScreen,
};
use player::MpvPlayer;
use ratatui::backend::CrosstermBackend;
use ratatui::layout::{Alignment, Constraint, Direction, Layout, Rect};
use ratatui::style::{Modifier, Style};
use ratatui::text::{Line, Span};
use ratatui::widgets::{
    Block, Borders, BorderType, Cell, Clear, List, ListItem, ListState, Paragraph, Row, Table,
    TableState, Wrap,
};
use ratatui::{Frame, Terminal};
use ratatui_image::picker::Picker;
use ratatui_image::protocol::StatefulProtocol;
use ratatui_image::StatefulImage;
use std::collections::HashMap;
use std::io;
use std::sync::mpsc::{self, Receiver, Sender};
use std::time::{Duration, Instant};

const NAV_ITEMS: [(&str, &str); 7] = [
    ("home", "󰋜 Home"),
    ("popular", "󰈸 Top Popular"),
    ("favorites", "󰋑 Favorites"),
    ("albums", "󰀥 Albums"),
    ("artists", "󰠃 Artists"),
    ("playlists", "󰲸 Playlists"),
    ("queue", "󰎈 Queue"),
];

const SORT_MODES: [&str; 20] = [
    "relevance",
    "popularity",
    "popularity_asc",
    "newest",
    "oldest",
    "release_desc",
    "release_asc",
    "title_asc",
    "title_desc",
    "artist_asc",
    "artist_desc",
    "artist_count_desc",
    "artist_count_asc",
    "album_asc",
    "album_desc",
    "duration_asc",
    "duration_desc",
    "track_num",
    "random",
    "default",
];

fn sort_label(mode: &str) -> &'static str {
    match mode {
        "relevance" => "Relevance",
        "popularity" => "Popularity ↓ (Most)",
        "popularity_asc" => "Popularity ↑ (Least)",
        "newest" => "Newest → Oldest",
        "oldest" => "Oldest → Newest",
        "release_desc" => "Release Date ↓",
        "release_asc" => "Release Date ↑",
        "title_asc" => "Title A → Z",
        "title_desc" => "Title Z → A",
        "artist_asc" => "Artist A → Z",
        "artist_desc" => "Artist Z → A",
        "artist_count_desc" => "Artist Most Tracks",
        "artist_count_asc" => "Artist Fewest Tracks",
        "album_asc" => "Album A → Z",
        "album_desc" => "Album Z → A",
        "duration_asc" => "Duration ↑",
        "duration_desc" => "Duration ↓",
        "track_num" => "Track # ↑",
        "random" => "Random / Shuffle",
        "default" => "Default / Track #",
        _ => "Newest → Oldest",
    }
}

enum BgMsg {
    Auth { ok: bool, url: String, user: String },
    Favorites(Vec<Track>),
    Home(Vec<Track>),
    Albums(Vec<Album>),
    AlbumTracks { album: Album, tracks: Vec<Track> },
    Artists(Vec<Artist>),
    ArtistPage(ArtistPage),
    Playlists(Vec<Playlist>),
    PlaylistTracks { id: String, name: String, tracks: Vec<Track> },
    Search { query: String, tracks: Vec<Track> },
    SearchTop { query: String, res: TopSearchResult },
    YtPopularity { query: String, entries: Vec<(String, u64)> },
    MultiPopularity { query: String, entries: Vec<(String, popularity::CachedPopularityEntry)> },
    LyricsSearchDone { query: String, tracks: Vec<Track>, cache_updates: Vec<(String, String)> },
    FavToggled { trackhash: String, is_fav: bool },
    Cover { key: String, bytes: Vec<u8> },
    Lyrics { trackhash: String, title: String, synced: bool, lines: Vec<(u64, String)> },
    ClipReady { trackhash: String, entry: clips::ClipEntry, stream_url: String },
    ClipResults { trackhash: String, query: String, results: Vec<clips::ClipResult> },
    ClipFrame { trackhash: String, bytes: Vec<u8> },
    LoginOk { server_url: String, username: String, token: String },
    PulledQueue { tracks: Vec<Track>, index: usize, pos: f64 },
    Status(String),
}

#[derive(Clone)]
enum RowItem {
    Back,
    Track(Track),
    Album(Album),
    Artist(Artist),
    Playlist(Playlist),
}

#[derive(Clone)]
struct SavedSearch {
    view: String,
    title: String,
    rows: Vec<RowItem>,
    cursor: Option<usize>,
    source_tracks: Option<Vec<Track>>,
    source_view: String,
    source_title: String,
}

struct App {
    cfg: AppConfig,
    theme: Theme,
    api: ApiClient,
    cache: LibraryCache,
    player: MpvPlayer,
    tx: Sender<BgMsg>,
    rx: Receiver<BgMsg>,
    picker: Picker,
    cover_cache: HashMap<String, StatefulProtocol>,
    cover_requested: Vec<String>,
    view: String,
    title: String,
    rows: Vec<RowItem>,
    albums_grid_mode: bool,
    album_grid_idx: usize,
    album_grid_scroll: usize,
    album_grid_cols: usize,
    saved_cursors: HashMap<String, usize>,
    sort_modes: HashMap<String, String>,
    cached_albums: Vec<Album>,
    album_dates: HashMap<String, i64>,
    table_state: TableState,
    nav_state: ListState,
    focus_sidebar: bool,
    online: bool,
    status_user: String,
    status_msg: String,
    search_active: bool,
    search_input: String,
    search_scope_local: bool,
    search_lyrics: bool,
    search_source_tracks: Option<Vec<Track>>,
    search_source_view: String,
    search_source_title: String,
    saved_searches: HashMap<String, SavedSearch>,
    last_nav_section: String,
    nav_history: Vec<String>,
    lyrics_cache: HashMap<String, String>,
    yt_popularity: HashMap<String, u64>,
    pop_cache: HashMap<String, popularity::CachedPopularityEntry>,
    pop_basis: String,
    pop_modal: Option<(String, String, Option<popularity::CachedPopularityEntry>)>,
    sort_modal: Option<usize>,
    playlist_modal: Option<(Track, usize, bool, String)>, // (track, selected_idx, creating_new, new_name)
    help_modal: bool,
    help_scroll: u16,
    lyrics_modal: Option<(String, bool, Vec<(u64, String)>, u16)>, // (title, synced, lines, scroll)
    lyrics_trackhash: String,
    clip_picker_modal: Option<(String, String, Vec<clips::ClipResult>, usize)>, // (trackhash, query, results, sel)
    clip_url_modal: Option<(String, String)>, // (trackhash, url_input)
    login_modal: Option<(String, String, String, usize)>, // (server_url, user, pass, field_idx)
    settings_modal: Option<(usize, bool, String)>, // (row_idx, editing, edit_buf)
    current_album_meta: Option<Album>,
    artist_page: Option<ArtistPage>,
    artist_tab: usize, // 0=Songs, 1=Albums, 2=Singles & EPs
    clip_on: bool,
    clip_fullscreen: bool,
    clip_entry: Option<clips::ClipEntry>,
    clip_stream_url: String,
    clip_trackhash: String,
    clip_streamer: Option<clips::InlineClip>,
    clip_frame: Option<StatefulProtocol>,
    clip_dims: (u32, u32),
    clip_last_frame: Instant,
    clip_retries: u8,
    sync_role: Option<sync::SyncRole>,
    sync_last_broadcast: Instant,
    sync_last_followers: usize,
    sync_last_queue_sig: (usize, String, String),
    synced_track: Option<Track>,
    vim_cmd: Option<String>,
    pending_g: Option<Instant>,
    scrobbled_key: String,
    last_sync: Instant,
    mpris: Option<mpris::MprisHandle>,
    discord_rpc: discord_rpc::DiscordRpc,
    should_quit: bool,
}

impl App {
    fn new(picker: Picker) -> Self {
        let cfg = AppConfig::load();
        let api = ApiClient::new(cfg.server_url.clone(), cfg.access_token.clone());
        let cache = load_library_cache();
        let mut player = MpvPlayer::new(
            cfg.volume,
            cfg.shuffle,
            cfg.repeat.clone(),
            cfg.local_music_dir.clone(),
        );
        if let Some(sess) = load_session() {
            player.queue = sess.queue;
            if !player.queue.is_empty() {
                player.index = (sess.index.max(0) as usize).min(player.queue.len() - 1);
                player.duration = player.queue[player.index].duration;
            }
            player.position = sess.position;
        }
        let (tx, rx) = mpsc::channel();

        let mut nav_state = ListState::default();
        nav_state.select(Some(1)); // Favorites

        let mut favs = cache.favorites.clone();
        if favs.is_empty() {
            favs = scan_local_tracks(&cfg.local_music_dir);
        }
        sort_tracks(&mut favs, &cfg.sort_mode);
        let rows: Vec<RowItem> = favs.into_iter().map(RowItem::Track).collect();
        let mut table_state = TableState::default();
        if !rows.is_empty() {
            table_state.select(Some(0));
        }
        let title = format!("󰋑 Favorites ({})", rows.len());
        let status_user = if cfg.username.is_empty() {
            "Connecting…".to_string()
        } else {
            cfg.username.clone()
        };

        let theme = get_theme(&cfg.theme);
        let discord_client_id = cfg.discord_client_id.clone();
        let init_pop_cfg = cfg.popularity.clone();
        let init_sort_modes = cfg.sort_modes.clone();
        let app = Self {
            cfg,
            theme,
            api,
            cache,
            player,
            tx,
            rx,
            picker,
            cover_cache: HashMap::new(),
            cover_requested: Vec::new(),
            view: "favorites".to_string(),
            title,
            rows,
            albums_grid_mode: true,
            album_grid_idx: 0,
            album_grid_scroll: 0,
            album_grid_cols: 3,
            saved_cursors: HashMap::new(),
            sort_modes: init_sort_modes,
            cached_albums: Vec::new(),
            album_dates: HashMap::new(),
            table_state,
            nav_state,
            focus_sidebar: false,
            online: false,
            status_user,
            status_msg: "j/k: Move  Enter/l: Play  Space: Pause  s: Sort  f: Fav  ^l: Lyrics  ?: Help".to_string(),
            search_active: false,
            search_input: String::new(),
            search_scope_local: true,
            search_lyrics: false,
            search_source_tracks: None,
            search_source_view: String::new(),
            search_source_title: String::new(),
            saved_searches: HashMap::new(),
            last_nav_section: "favorites".to_string(),
            nav_history: Vec::new(),
            lyrics_cache: HashMap::new(),
            yt_popularity: load_yt_popularity(),
            pop_cache: popularity::load_cache(&init_pop_cfg),
            pop_basis: "youtube".to_string(),
            pop_modal: None,
            sort_modal: None,
            playlist_modal: None,
            help_modal: false,
            help_scroll: 0,
            lyrics_modal: None,
            lyrics_trackhash: String::new(),
            clip_picker_modal: None,
            clip_url_modal: None,
            login_modal: None,
            settings_modal: None,
            current_album_meta: None,
            artist_page: None,
            artist_tab: 0,
            clip_on: false,
            clip_fullscreen: false,
            clip_entry: None,
            clip_stream_url: String::new(),
            clip_trackhash: String::new(),
            clip_streamer: None,
            clip_frame: None,
            clip_dims: (16, 9),
            clip_last_frame: Instant::now(),
            clip_retries: 0,
            sync_role: sync::connect_or_host(),
            sync_last_broadcast: Instant::now(),
            sync_last_followers: 0,
            sync_last_queue_sig: (0, String::new(), String::new()),
            synced_track: None,
            vim_cmd: None,
            pending_g: None,
            scrobbled_key: String::new(),
            last_sync: Instant::now(),
            mpris: mpris::MprisHandle::start(),
            discord_rpc: discord_rpc::DiscordRpc::new(discord_client_id),
            should_quit: false,
        };
        app.spawn_auth_check();
        app
    }

    fn poll_mpris(&mut self) {
        let cmds: Vec<mpris::MprisCmd> = match self.mpris.as_ref() {
            Some(h) => {
                let mut v = Vec::new();
                while let Ok(c) = h.rx.try_recv() {
                    v.push(c);
                }
                v
            }
            None => return,
        };
        for cmd in cmds {
            match cmd {
                mpris::MprisCmd::Play => {
                    if !self.player.playing || self.player.paused {
                        self.player.toggle_pause(&self.api);
                        if self.clip_on && !self.player.paused {
                            self.restart_clip_stream();
                        }
                    }
                }
                mpris::MprisCmd::Pause => {
                    if self.player.playing && !self.player.paused {
                        self.player.toggle_pause(&self.api);
                        if self.clip_on {
                            self.stop_clip_stream();
                        }
                    }
                }
                mpris::MprisCmd::PlayPause => {
                    self.player.toggle_pause(&self.api);
                    if self.clip_on {
                        if self.player.paused {
                            self.stop_clip_stream();
                        } else {
                            self.restart_clip_stream();
                        }
                    }
                }
                mpris::MprisCmd::Stop => {
                    if self.player.playing && !self.player.paused {
                        self.player.toggle_pause(&self.api);
                    }
                    if self.clip_on {
                        self.stop_clip_stream();
                    }
                }
                mpris::MprisCmd::Next => {
                    self.player.next_track(&self.api);
                    if self.clip_on {
                        self.start_clip_for_current();
                    }
                }
                mpris::MprisCmd::Previous => {
                    self.player.prev_track(&self.api);
                    if self.clip_on {
                        self.start_clip_for_current();
                    }
                }
                mpris::MprisCmd::Seek(delta) => {
                    self.player.seek(delta);
                    if self.clip_on && !self.player.paused {
                        self.restart_clip_stream();
                    }
                }
                mpris::MprisCmd::SetPosition(pos) => {
                    let delta = pos - self.player.position;
                    self.player.seek(delta);
                    if self.clip_on && !self.player.paused {
                        self.restart_clip_stream();
                    }
                }
                mpris::MprisCmd::SetVolume(vol) => {
                    let pct = (vol * 100.0).round() as i64;
                    self.player.set_volume(pct);
                    self.cfg.volume = self.player.volume;
                    self.cfg.save();
                }
                mpris::MprisCmd::SetShuffle(want) => {
                    if self.player.shuffle != want {
                        let s = self.player.toggle_shuffle();
                        self.cfg.shuffle = s;
                        self.cfg.save();
                    }
                }
                mpris::MprisCmd::SetLoopStatus(status) => {
                    let rep = match status.as_str() {
                        "Playlist" => "all",
                        "Track" => "one",
                        _ => "off",
                    };
                    self.player.repeat = rep.to_string();
                    self.cfg.repeat = self.player.repeat.clone();
                    self.cfg.save();
                }
                mpris::MprisCmd::Quit => {
                    self.should_quit = true;
                }
            }
        }
    }

    fn sync_mpris(&mut self) {
        if self.mpris.is_none() {
            return;
        }
        let track = self.player.current_track();
        let art_url = track
            .filter(|t| !t.image.is_empty() && !self.api.base_url.is_empty())
            .map(|t| {
                format!(
                    "{}/img/thumbnail/medium/{}",
                    self.api.base_url.trim_end_matches('/'),
                    t.image
                )
            })
            .unwrap_or_default();
        let st = mpris::MprisState::from_player(
            track,
            art_url,
            self.player.playing,
            self.player.paused,
            self.player.position,
            self.player.duration,
            self.player.volume,
            self.player.shuffle,
            &self.player.repeat,
            self.player.queue.len(),
            self.player.index,
        );
        if let Some(h) = self.mpris.as_mut() {
            h.update(st);
        }
        self.discord_rpc.update(
            track,
            self.player.playing,
            self.player.paused,
            self.player.position,
            self.player.duration,
        );
    }

    fn ensure_album_cover(&mut self, album: &Album) {
        if album.image.is_empty() {
            return;
        }
        let key = album.albumhash.clone();
        if key.is_empty() || self.cover_cache.contains_key(&key) || self.cover_requested.contains(&key) {
            return;
        }
        self.cover_requested.push(key.clone());
        let api = self.api.clone();
        let img_name = album.image.clone();
        let tx = self.tx.clone();
        std::thread::spawn(move || {
            if let Some(bytes) = api.fetch_cover(&img_name) {
                let _ = tx.send(BgMsg::Cover { key, bytes });
            }
        });
    }

    fn ensure_artist_cover(&mut self, artisthash: &str) {
        if artisthash.is_empty() {
            return;
        }
        let key = format!("artist:{artisthash}");
        if self.cover_cache.contains_key(&key) || self.cover_requested.contains(&key) {
            return;
        }
        self.cover_requested.push(key.clone());
        let api = self.api.clone();
        let ah = artisthash.to_string();
        let tx = self.tx.clone();
        std::thread::spawn(move || {
            if let Some(bytes) = api.fetch_artist_image(&ah) {
                let _ = tx.send(BgMsg::Cover { key, bytes });
            }
        });
    }

    fn in_album_grid(&self) -> bool {
        self.view == "albums" && self.albums_grid_mode && !self.rows.is_empty()
    }

    fn ensure_cover(&mut self, track: &Track) {
        if track.image.is_empty() {
            return;
        }
        let key = track.albumhash.clone();
        if key.is_empty() || self.cover_cache.contains_key(&key) || self.cover_requested.contains(&key) {
            return;
        }
        self.cover_requested.push(key.clone());
        let api = self.api.clone();
        let img_name = track.image.clone();
        let tx = self.tx.clone();
        std::thread::spawn(move || {
            if let Some(bytes) = api.fetch_cover(&img_name) {
                let _ = tx.send(BgMsg::Cover { key, bytes });
            }
        });
    }

    fn spawn_auth_check(&self) {
        let tx = self.tx.clone();
        let api = self.api.clone();
        let urls = self.cfg.effective_server_urls();
        let scrobblers = self.cfg.scrobblers.clone();
        std::thread::spawn(move || {
            let (ok, url, user) = api.check_auth_multi(&urls);
            let _ = tx.send(BgMsg::Auth { ok, url: url.clone(), user });
            if ok {
                let live_api = ApiClient::new(url, api.token);
                if !scrobblers.is_empty() {
                    let tx_s = tx.clone();
                    std::thread::spawn(move || {
                        let sent = scrobble::flush_pending(&scrobblers);
                        if sent > 0 {
                            let _ = tx_s.send(BgMsg::Status(format!("Scrobbled {sent} track(s)")));
                        }
                    });
                }
                {
                    let a = live_api.clone();
                    let tx_p = tx.clone();
                    std::thread::spawn(move || {
                        let pl_synced = offline_pl::flush(&a);
                        if pl_synced > 0 {
                            let _ = tx_p.send(BgMsg::Status(format!("Synced {pl_synced} offline playlist add(s)")));
                        }
                    });
                }
                {
                    let a = live_api.clone();
                    let tx_f = tx.clone();
                    std::thread::spawn(move || {
                        if let Ok(favs) = a.get_favorites() {
                            let _ = tx_f.send(BgMsg::Favorites(favs));
                        }
                    });
                }
                {
                    let a = live_api.clone();
                    let tx_a = tx.clone();
                    std::thread::spawn(move || {
                        if let Ok(albs) = a.get_albums() {
                            let _ = tx_a.send(BgMsg::Albums(albs));
                        }
                    });
                }
                {
                    let a = live_api;
                    let tx_pl = tx;
                    std::thread::spawn(move || {
                        if let Ok(pls) = a.get_playlists() {
                            let _ = tx_pl.send(BgMsg::Playlists(pls));
                        }
                    });
                }
            }
        });
    }

    fn spawn_load_view(&mut self, view: &str) {
        self.spawn_load_view_inner(view, true);
    }

    fn spawn_load_view_inner(&mut self, view: &str, record_history: bool) {
        if record_history && !self.last_nav_section.is_empty() && self.last_nav_section != view {
            if self.nav_history.last().map(|s| s.as_str()) != Some(self.last_nav_section.as_str()) {
                self.nav_history.push(self.last_nav_section.clone());
                if self.nav_history.len() > 32 {
                    self.nav_history.remove(0);
                }
            }
        }
        // Save active search results under the section they belong to
        if matches!(self.view.as_str(), "search" | "search_local") && view != self.last_nav_section {
            self.saved_searches.insert(
                self.last_nav_section.clone(),
                SavedSearch {
                    view: self.view.clone(),
                    title: self.title.clone(),
                    rows: self.rows.clone(),
                    cursor: self.table_state.selected(),
                    source_tracks: self.search_source_tracks.clone(),
                    source_view: self.search_source_view.clone(),
                    source_title: self.search_source_title.clone(),
                },
            );
        }
        // Restore saved search when returning to a section that has one
        if let Some(saved) = self.saved_searches.get(view).cloned() {
            self.last_nav_section = view.to_string();
            self.view = saved.view;
            self.title = saved.title;
            self.rows = saved.rows;
            self.table_state.select(saved.cursor);
            self.search_source_tracks = saved.source_tracks;
            self.search_source_view = saved.source_view;
            self.search_source_title = saved.source_title;
            return;
        }
        self.last_nav_section = view.to_string();
        self.view = view.to_string();
        if view == "queue" {
            self.render_queue();
            return;
        }
        if view == "popular" {
            let mut all_tracks: Vec<Track> = Vec::new();
            all_tracks.extend(self.cache.favorites.iter().cloned());
            for pls in self.cache.playlist_tracks.values() {
                all_tracks.extend(pls.iter().cloned());
            }
            let tracks = dedupe_tracks(all_tracks);
            let mode = self.sort_mode_for("popular").to_string();
            let asc = mode == "popularity_asc";
            let scores: Vec<Option<f64>> = tracks
                .iter()
                .map(|t| self.pop_score_for(&t.artists, &t.title))
                .collect();
            let mut idxs: Vec<usize> = (0..tracks.len()).collect();
            idxs.sort_by(|&i, &j| {
                let cmp = match (scores[i], scores[j]) {
                    (Some(x), Some(y)) => if asc { x.total_cmp(&y) } else { y.total_cmp(&x) },
                    (Some(_), None) => std::cmp::Ordering::Less,
                    (None, Some(_)) => std::cmp::Ordering::Greater,
                    (None, None) => std::cmp::Ordering::Equal,
                };
                cmp.then_with(|| tracks[i].title.to_lowercase().cmp(&tracks[j].title.to_lowercase()))
            });
            let tracks: Vec<Track> = idxs.into_iter().map(|i| tracks[i].clone()).collect();
            self.set_tracks_rows(&format!("󰈸 Top Popular ({})", tracks.len()), tracks, false);
            self.spawn_yt_popularity_sync();
            return;
        }
        if view == "favorites" {
            let mut favs = self.cache.favorites.clone();
            self.enrich_track_dates(&mut favs);
            let mode = self.sort_mode_for("favorites").to_string();
            sort_tracks(&mut favs, &mode);
            self.set_tracks_rows(&format!("󰋑 Favorites ({})", favs.len()), favs, false);
            if matches!(mode.as_str(), "popularity" | "popularity_asc") {
                self.sort_current_by_yt_popularity();
                self.spawn_yt_popularity_sync();
            }
            if !self.online {
                return;
            }
        }
        if view == "albums" && !self.cached_albums.is_empty() {
            let albs = self.cached_albums.clone();
            self.title = format!("󰀥 Albums ({})", albs.len());
            self.rows = albs.into_iter().map(RowItem::Album).collect();
            let saved = self.saved_cursors.get("albums").copied().unwrap_or(0);
            if !self.rows.is_empty() {
                let target = saved.min(self.rows.len() - 1);
                self.table_state.select(Some(target));
                self.album_grid_idx = target;
            }
            return;
        }
        if view == "playlists" && !self.cache.playlists.is_empty() {
            let pls = self.cache.playlists.clone();
            self.title = format!("󰲸 Playlists ({})", pls.len());
            self.rows = pls.into_iter().map(RowItem::Playlist).collect();
            let saved = self.saved_cursors.get("playlists").copied().unwrap_or(0);
            self.table_state.select(if self.rows.is_empty() {
                None
            } else {
                Some(saved.min(self.rows.len() - 1))
            });
            if !self.online {
                return;
            }
        }
        let tx = self.tx.clone();
        let api = self.api.clone();
        let view_s = view.to_string();
        std::thread::spawn(move || match view_s.as_str() {
            "favorites" => {
                if let Ok(t) = api.get_favorites() {
                    let _ = tx.send(BgMsg::Favorites(t));
                }
            }
            "home" => {
                if let Ok(t) = api.get_recently_added() {
                    let _ = tx.send(BgMsg::Home(t));
                }
            }
            "albums" => {
                if let Ok(a) = api.get_albums() {
                    let _ = tx.send(BgMsg::Albums(a));
                }
            }
            "artists" => {
                if let Ok(a) = api.get_artists() {
                    let _ = tx.send(BgMsg::Artists(a));
                }
            }
            "playlists" => {
                if let Ok(p) = api.get_playlists() {
                    let _ = tx.send(BgMsg::Playlists(p));
                }
            }
            _ => {}
        });
    }

    fn render_queue(&mut self) {
        self.title = format!("󰎈 Now Playing & Queue ({} tracks)", self.player.queue.len());
        self.rows = self.player.queue.iter().cloned().map(RowItem::Track).collect();
        if !self.rows.is_empty() {
            self.table_state.select(Some(self.player.index.min(self.rows.len() - 1)));
        } else {
            self.table_state.select(None);
        }
        if let Some(cur) = self.player.current_track().cloned() {
            self.ensure_cover(&cur);
        }
    }

    fn set_tracks_rows(&mut self, title: &str, tracks: Vec<Track>, with_back: bool) {
        self.title = title.to_string();
        let mut items = Vec::with_capacity(tracks.len() + if with_back { 1 } else { 0 });
        if with_back {
            items.push(RowItem::Back);
        }
        items.extend(tracks.into_iter().map(RowItem::Track));
        self.rows = items;
        self.reset_cursor();
    }

    fn reset_cursor(&mut self) {
        self.table_state.select(if self.rows.is_empty() { None } else { Some(0) });
    }

    fn handle_bg(&mut self) {
        let mut latest_clip_frame: Option<Vec<u8>> = None;
        while let Ok(msg) = self.rx.try_recv() {
            match msg {
                BgMsg::Auth { ok, url, user } => {
                    self.online = ok;
                    if ok {
                        self.status_user = user;
                        if url != self.cfg.server_url {
                            self.cfg.server_url = url.clone();
                            self.cfg.save();
                        }
                        self.api.base_url = url;
                        if let Some(cur) = self.player.current_track().cloned() {
                            self.ensure_cover(&cur);
                        }
                    } else {
                        self.status_user = "Offline".to_string();
                    }
                }
                BgMsg::Favorites(favs) => {
                    let same = self.cache.favorites.len() == favs.len()
                        && self
                            .cache
                            .favorites
                            .iter()
                            .zip(favs.iter())
                            .all(|(a, b)| {
                                a.trackhash == b.trackhash
                                    && a.is_favorite == b.is_favorite
                                    && a.filepath == b.filepath
                                    && a.albumhash == b.albumhash
                                    && a.image == b.image
                                    && a.title == b.title
                                    && a.artists == b.artists
                                    && a.album == b.album
                                    && a.date == b.date
                                    && (a.duration - b.duration).abs() < 0.01
                            });
                    if !same {
                        // Also refresh any matching tracks already sitting in the saved queue/session
                        let by_hash: HashMap<&str, &Track> =
                            favs.iter().map(|t| (t.trackhash.as_str(), t)).collect();
                        let mut queue_changed = false;
                        for qt in self.player.queue.iter_mut() {
                            if let Some(fresh) = by_hash.get(qt.trackhash.as_str()) {
                                if qt.filepath != fresh.filepath
                                    || qt.albumhash != fresh.albumhash
                                    || qt.image != fresh.image
                                    || qt.title != fresh.title
                                    || qt.artists != fresh.artists
                                    || qt.album != fresh.album
                                {
                                    self.cover_cache.remove(&qt.trackhash);
                                    self.cover_requested.retain(|h| h != &qt.trackhash);
                                    qt.filepath = fresh.filepath.clone();
                                    qt.albumhash = fresh.albumhash.clone();
                                    qt.image = fresh.image.clone();
                                    qt.title = fresh.title.clone();
                                    qt.artists = fresh.artists.clone();
                                    qt.album = fresh.album.clone();
                                    qt.duration = fresh.duration;
                                    qt.date = fresh.date;
                                    queue_changed = true;
                                }
                            }
                        }
                        if queue_changed {
                            self.player.persist();
                        }
                        // Store RAW server order (Newest -> Oldest) so sorting never corrupts the cache!
                        self.cache.favorites = favs.clone();
                        save_library_cache(&self.cache);
                        if self.view == "favorites" {
                            let cur = self.table_state.selected().unwrap_or(0);
                            let mut disp = favs;
                            self.enrich_track_dates(&mut disp);
                            sort_tracks(&mut disp, &self.cfg.sort_mode);
                            self.set_tracks_rows(&format!("󰋑 Favorites ({})", disp.len()), disp, false);
                            if !self.rows.is_empty() {
                                self.table_state.select(Some(cur.min(self.rows.len() - 1)));
                            }
                        }
                    }
                }
                BgMsg::Home(mut tracks) => {
                    self.enrich_track_dates(&mut tracks);
                    sort_tracks(&mut tracks, &self.cfg.sort_mode);
                    if self.view == "home" {
                        let mode = self.sort_mode_for("home").to_string();
                        self.set_tracks_rows(&format!("󰋜 Recently Added ({})", tracks.len()), tracks, false);
                        if matches!(mode.as_str(), "popularity" | "popularity_asc") {
                            self.sort_current_by_yt_popularity();
                        }
                    }
                }
                BgMsg::Albums(albums) => {
                    for a in &albums {
                        if !a.albumhash.is_empty() && a.date != 0 {
                            self.album_dates.insert(a.albumhash.clone(), a.date);
                        }
                    }
                    self.cached_albums = albums.clone();
                    if self.view == "favorites" && matches!(self.cfg.sort_mode.as_str(), "release_desc" | "release_asc") {
                        let mut favs = self.cache.favorites.clone();
                        self.enrich_track_dates(&mut favs);
                        sort_tracks(&mut favs, &self.cfg.sort_mode);
                        self.set_tracks_rows(&format!("󰋑 Favorites ({})", favs.len()), favs, false);
                    }
                    if self.view == "albums" {
                        let saved = self.saved_cursors.get("albums").copied().unwrap_or(0);
                        self.title = format!("󰀥 Albums ({})", albums.len());
                        self.rows = albums.into_iter().map(RowItem::Album).collect();
                        if !self.rows.is_empty() {
                            let target = saved.min(self.rows.len() - 1);
                            self.album_grid_idx = target;
                            self.table_state.select(Some(target));
                        } else {
                            self.album_grid_idx = 0;
                            self.table_state.select(None);
                        }
                    }
                }
                BgMsg::AlbumTracks { album, tracks } => {
                    self.view = "album_detail".to_string();
                    self.ensure_album_cover(&album);
                    let title = album.title.clone();
                    self.current_album_meta = Some(album);
                    self.set_tracks_rows(&format!("󰀥 {title} ({} tracks)", tracks.len()), tracks, true);
                }
                BgMsg::Artists(artists) => {
                    if self.view == "artists" {
                        let saved = self.saved_cursors.get("artists").copied().unwrap_or(0);
                        self.title = format!("󰠃 Artists ({})", artists.len());
                        self.rows = artists.into_iter().map(RowItem::Artist).collect();
                        self.table_state.select(if self.rows.is_empty() {
                            None
                        } else {
                            Some(saved.min(self.rows.len() - 1))
                        });
                    }
                }
                BgMsg::ArtistPage(page) => {
                    self.ensure_artist_cover(&page.artist.artisthash);
                    if let Some(first_alb) = page.albums.first() {
                        self.ensure_album_cover(first_alb);
                    }
                    self.view = "artist_detail".to_string();
                    self.artist_tab = 0;
                    self.artist_page = Some(page);
                    self.render_artist_tab();
                }
                BgMsg::Playlists(pls) => {
                    self.cache.playlists = pls.clone();
                    save_library_cache(&self.cache);
                    if self.view == "playlists" {
                        self.title = format!("󰲸 Playlists ({})", pls.len());
                        self.rows = pls.into_iter().map(RowItem::Playlist).collect();
                        self.reset_cursor();
                    }
                }
                BgMsg::PlaylistTracks { id, name, tracks } => {
                    self.cache.playlist_tracks.insert(id, tracks.clone());
                    save_library_cache(&self.cache);
                    self.view = "playlist_detail".to_string();
                    self.set_tracks_rows(&format!("󰲸 {name} ({} tracks)", tracks.len()), tracks, true);
                }
                BgMsg::Search { query, tracks } => {
                    self.view = "search".to_string();
                    self.set_tracks_rows(&format!("Search \"{query}\" ({})", tracks.len()), tracks, true);
                }
                BgMsg::LyricsSearchDone { query, tracks, cache_updates } => {
                    for (k, v) in cache_updates {
                        self.lyrics_cache.insert(k, v);
                    }
                    let count = tracks.len();
                    let label = if self.search_scope_local {
                        "󰎈 Lyrics (this list)"
                    } else {
                        "󰎈 Lyrics (library)"
                    };
                    self.view = if self.search_scope_local {
                        "search_local".to_string()
                    } else {
                        "search".to_string()
                    };
                    self.set_tracks_rows(&format!("{label} · \"{query}\" ({count})"), tracks, true);
                    self.status_msg = format!("Found {count} track(s) matching lyrics \"{query}\"");
                }
                BgMsg::SearchTop { query, res } => {
                    self.view = "search".to_string();
                    let mut items = Vec::new();
                    items.extend(res.artists.into_iter().map(RowItem::Artist));
                    items.extend(res.albums.into_iter().map(RowItem::Album));
                    items.extend(res.tracks.into_iter().map(RowItem::Track));

                    // Queue background YouTube view-count lookups for uncached top candidates
                    let mut to_fetch: Vec<(String, String, String)> = Vec::new();
                    for item in items.iter().take(12) {
                        if to_fetch.len() >= 5 {
                            break;
                        }
                        match item {
                            RowItem::Track(t) => {
                                let k = yt_cache_key(&t.artists, &t.title);
                                if !self.yt_popularity.contains_key(&k) {
                                    to_fetch.push((k, t.artists.clone(), t.title.clone()));
                                }
                            }
                            RowItem::Album(a) => {
                                let k = yt_cache_key(&a.artists, &a.title);
                                if !self.yt_popularity.contains_key(&k) {
                                    to_fetch.push((k, a.artists.clone(), a.title.clone()));
                                }
                            }
                            _ => {}
                        }
                    }

                    let mut rows = vec![RowItem::Back];
                    rows.extend(items);
                    let count = rows.len().saturating_sub(1);
                    self.title = format!("Search \"{query}\" ({count})");
                    self.rows = rows;
                    self.rerank_search_rows(&query);

                    if !to_fetch.is_empty() {
                        let tx = self.tx.clone();
                        let q_bg = query.clone();
                        std::thread::spawn(move || {
                            let mut fetched = Vec::new();
                            for (key, artist, title) in to_fetch {
                                if let Some(views) = fetch_yt_views(&artist, &title) {
                                    fetched.push((key, views));
                                }
                            }
                            if !fetched.is_empty() {
                                let _ = tx.send(BgMsg::YtPopularity {
                                    query: q_bg,
                                    entries: fetched,
                                });
                            }
                        });
                    }
                }
                BgMsg::MultiPopularity { query, entries } => {
                    let count = entries.len();
                    for (k, entry) in entries {
                        if let Some(yt_v) = entry.youtube_views() {
                            self.yt_popularity.insert(k.clone(), yt_v);
                        }
                        self.pop_cache.insert(k, entry);
                    }
                    popularity::save_cache(&self.pop_cache);
                    if self.view == "search" && self.title.contains(&query) {
                        self.rerank_search_rows(&query);
                    } else if matches!(self.current_sort_mode(), "popularity" | "popularity_asc") {
                        self.sort_current_by_yt_popularity();
                        self.status_msg = format!("Synced multi-source popularity ({count} updated)");
                    }
                }
                BgMsg::YtPopularity { query, entries } => {
                    let count = entries.len();
                    for (k, v) in entries {
                        self.yt_popularity.insert(k, v);
                    }
                    save_yt_popularity(&self.yt_popularity);
                    if self.view == "search" && self.title.contains(&query) {
                        self.rerank_search_rows(&query);
                    } else if matches!(self.current_sort_mode(), "popularity" | "popularity_asc") {
                        self.sort_current_by_yt_popularity();
                        self.status_msg = format!("Synced YouTube popularity ({count} updated)");
                    }
                }
                BgMsg::FavToggled { trackhash, is_fav } => {
                    for row in &mut self.rows {
                        if let RowItem::Track(ref mut t) = row {
                            if t.trackhash == trackhash {
                                t.is_favorite = is_fav;
                            }
                        }
                    }
                    self.status_msg = if is_fav {
                        "Added to Favorites".to_string()
                    } else {
                        "Removed from Favorites".to_string()
                    };
                }
                BgMsg::Cover { key, bytes } => {
                    if let Ok(dyn_img) = image::load_from_memory(&bytes) {
                        let proto = self.picker.new_resize_protocol(dyn_img);
                        self.cover_cache.insert(key, proto);
                    }
                }
                BgMsg::Lyrics { trackhash, title, synced, lines } => {
                    if trackhash != self.lyrics_trackhash {
                        continue;
                    }
                    self.status_msg = if synced {
                        format!("Synced lyrics: {title}")
                    } else {
                        format!("Lyrics: {title}")
                    };
                    self.lyrics_modal = Some((title, synced, lines, 0));
                }
                BgMsg::ClipResults { trackhash, query, results } => {
                    if results.is_empty() {
                        self.status_msg = "No YouTube clip results found".to_string();
                    } else {
                        self.clip_picker_modal = Some((trackhash, query, results, 0));
                    }
                }
                BgMsg::LoginOk { server_url, username, token } => {
                    self.cfg.server_url = server_url.clone();
                    self.cfg.username = username.clone();
                    self.cfg.access_token = token.clone();
                    self.cfg.save();
                    self.api = ApiClient::new(server_url, token);
                    self.online = true;
                    self.status_user = username;
                    self.login_modal = None;
                    self.status_msg = "Logged in — syncing library…".to_string();
                    self.spawn_auth_check();
                }
                BgMsg::PulledQueue { tracks, index, pos } => {
                    self.player.queue = tracks;
                    self.player.index = index;
                    self.player.position = pos;
                    self.player.persist();
                    if self.view == "queue" {
                        self.render_queue();
                    }
                    self.status_msg = format!("Pulled {} track(s) from Navidrome", self.player.queue.len());
                }
                BgMsg::ClipReady { trackhash, entry, stream_url } => {
                    if !self.clip_on {
                        continue;
                    }
                    let cur_hash = self.player.current_track().map(|t| t.trackhash.as_str()).unwrap_or("");
                    if cur_hash != trackhash {
                        continue;
                    }
                    let off_s = clips::format_offset(entry.offset);
                    self.status_msg = format!("Clip: {} ({off_s})", trunc_str(&entry.title, 30));
                    self.clip_trackhash = trackhash;
                    self.clip_stream_url = stream_url;
                    self.clip_entry = Some(entry);
                    self.restart_clip_stream();
                }
                BgMsg::ClipFrame { trackhash, bytes } => {
                    if self.clip_on
                        && trackhash == self.clip_trackhash
                        && !self.clip_stream_url.is_empty()
                    {
                        latest_clip_frame = Some(bytes);
                    }
                }
                BgMsg::Status(s) => self.status_msg = s,
            }
        }
        if let Some(bytes) = latest_clip_frame {
            self.clip_last_frame = Instant::now();
            self.clip_retries = 0;
            if let Ok(dyn_img) = image::load_from_memory(&bytes) {
                self.clip_dims = (dyn_img.width().max(1), dyn_img.height().max(1));
                self.clip_frame = Some(self.picker.new_resize_protocol(dyn_img));
            }
        }
    }

    fn spawn_lyrics_fetch(&mut self) {
        let Some(track) = self.player.current_track().cloned() else {
            return;
        };
        self.lyrics_trackhash = track.trackhash.clone();
        let title = format!("{} — {}", track.title, track.artists);
        self.lyrics_modal = Some((
            title.clone(),
            false,
            vec![(0, "Loading lyrics…".to_string())],
            0,
        ));
        let api = self.api.clone();
        let tx = self.tx.clone();
        self.status_msg = "Loading lyrics…".to_string();
        std::thread::spawn(move || match api.fetch_lyrics_synced(&track) {
            Ok((synced, lines)) => {
                let _ = tx.send(BgMsg::Lyrics {
                    trackhash: track.trackhash,
                    title,
                    synced,
                    lines,
                });
            }
            Err(e) => {
                let _ = tx.send(BgMsg::Lyrics {
                    trackhash: track.trackhash,
                    title,
                    synced: false,
                    lines: vec![(0, format!("No lyrics found ({e})"))],
                });
                let _ = tx.send(BgMsg::Status(format!("Lyrics: {e}")));
            }
        });
    }

    fn stop_clip_stream(&mut self) {
        if let Some(s) = self.clip_streamer.take() {
            s.kill();
        }
    }

    fn restart_clip_stream(&mut self) {
        self.stop_clip_stream();
        if !self.clip_on || self.clip_stream_url.is_empty() || self.player.paused {
            return;
        }
        let offset = self.clip_entry.as_ref().map(|e| e.offset).unwrap_or(0.0);
        let start_sec = (self.player.position + offset).max(0.0);
        let url = self.clip_stream_url.clone();
        let tx = self.tx.clone();
        let th = self.clip_trackhash.clone();
        self.clip_last_frame = Instant::now();
        let (cw, ch) = if self.clip_fullscreen { (1280, 720) } else { (420, 260) };
        self.clip_streamer = Some(clips::InlineClip::spawn(url, start_sec, cw, ch, move |bytes| {
            let _ = tx.send(BgMsg::ClipFrame { trackhash: th.clone(), bytes });
        }));
    }

    fn start_clip_for_current(&mut self) {
        self.stop_clip_stream();
        self.clip_frame = None;
        self.clip_stream_url.clear();
        self.clip_entry = None;
        self.clip_retries = 0;
        let Some(track) = self.player.current_track().cloned() else {
            self.status_msg = "Nothing playing — play a track first".to_string();
            return;
        };
        let song_source = resolve_local_path(&track.filepath, &self.cfg.local_music_dir)
            .map(|p| p.to_string_lossy().to_string())
            .unwrap_or_else(|| self.api.stream_url(&track));
        let song_headers = if song_source.starts_with("http") && !self.api.token.is_empty() {
            format!("Authorization: Bearer {}\r\n", self.api.token)
        } else {
            String::new()
        };
        let tx = self.tx.clone();
        self.clip_trackhash = track.trackhash.clone();
        self.status_msg = "Finding clip…".to_string();
        std::thread::spawn(move || match clips::prepare_and_resolve(&track, &song_source, &song_headers) {
            Ok((entry, stream_url)) => {
                let _ = tx.send(BgMsg::ClipReady {
                    trackhash: track.trackhash,
                    entry,
                    stream_url,
                });
            }
            Err(e) => {
                let _ = tx.send(BgMsg::Status(format!("Clip: {e}")));
            }
        });
    }

    fn adjust_clip_offset(&mut self, delta: f64) {
        if !self.clip_on {
            return;
        }
        let Some(mut entry) = self.clip_entry.clone() else {
            return;
        };
        entry.offset = ((entry.offset + delta) * 10.0).round() / 10.0;
        entry.synced = true;
        clips::put_cached(&self.clip_trackhash, entry.clone());
        let off_s = clips::format_offset(entry.offset);
        self.status_msg = format!("Clip sync offset: {off_s} (saved)");
        self.clip_entry = Some(entry);
        self.restart_clip_stream();
    }

    fn check_scrobble(&mut self) {
        if self.cfg.scrobblers.is_empty() || !self.player.playing || self.player.paused {
            return;
        }
        let Some(track) = self.player.current_track().cloned() else {
            return;
        };
        let dur = self.player.duration.max(track.duration);
        let key = format!("{}:{}", track.trackhash, self.player.index);
        if dur >= 30.0 && key != self.scrobbled_key && self.player.position >= (dur * 0.5).min(240.0) {
            self.scrobbled_key = key;
            scrobble::queue_scrobble(&track.title, &track.artists, &track.album, dur);
            if self.online {
                let scrobblers = self.cfg.scrobblers.clone();
                let tx = self.tx.clone();
                std::thread::spawn(move || {
                    let sent = scrobble::flush_pending(&scrobblers);
                    if sent > 0 {
                        let _ = tx.send(BgMsg::Status(format!("Scrobbled {sent} track(s)")));
                    }
                });
            }
        }
    }

    fn enrich_track_dates(&self, tracks: &mut [Track]) {
        if self.album_dates.is_empty() {
            return;
        }
        for t in tracks {
            if t.date == 0 && !t.albumhash.is_empty() {
                if let Some(&d) = self.album_dates.get(&t.albumhash) {
                    t.date = d;
                }
            }
        }
    }

    fn sort_mode_for(&self, view: &str) -> &str {
        self.sort_modes
            .get(view)
            .map(|s| s.as_str())
            .unwrap_or(match view {
                "favorites" => self.cfg.sort_mode.as_str(),
                "popular" => "popularity",
                "albums" => "newest",
                "search" => "relevance",
                _ => "default",
            })
    }

    fn current_sort_mode(&self) -> &str {
        self.sort_mode_for(&self.view)
    }

    fn apply_sort_mode(&mut self, mode: &str) {
        let view = self.view.clone();
        self.sort_modes.insert(view.clone(), mode.to_string());
        self.cfg.sort_modes.insert(view.clone(), mode.to_string());
        if view == "popular" {
            let mut all_tracks: Vec<Track> = Vec::new();
            all_tracks.extend(self.cache.favorites.iter().cloned());
            for pls in self.cache.playlist_tracks.values() {
                all_tracks.extend(pls.iter().cloned());
            }
            let tracks = dedupe_tracks(all_tracks);
            let mode = self.sort_mode_for("popular").to_string();
            let asc = mode == "popularity_asc";
            let scores: Vec<Option<f64>> = tracks
                .iter()
                .map(|t| self.pop_score_for(&t.artists, &t.title))
                .collect();
            let mut idxs: Vec<usize> = (0..tracks.len()).collect();
            idxs.sort_by(|&i, &j| {
                let cmp = match (scores[i], scores[j]) {
                    (Some(x), Some(y)) => if asc { x.total_cmp(&y) } else { y.total_cmp(&x) },
                    (Some(_), None) => std::cmp::Ordering::Less,
                    (None, Some(_)) => std::cmp::Ordering::Greater,
                    (None, None) => std::cmp::Ordering::Equal,
                };
                cmp.then_with(|| tracks[i].title.to_lowercase().cmp(&tracks[j].title.to_lowercase()))
            });
            let tracks: Vec<Track> = idxs.into_iter().map(|i| tracks[i].clone()).collect();
            self.set_tracks_rows(&format!("󰈸 Top Popular ({})", tracks.len()), tracks, false);
            self.spawn_yt_popularity_sync();
            return;
        }
        if view == "favorites" {
            self.cfg.sort_mode = mode.to_string();
        }
        self.cfg.save();
        if view == "popular" {
            let mut all_tracks: Vec<Track> = Vec::new();
            all_tracks.extend(self.cache.favorites.iter().cloned());
            for pls in self.cache.playlist_tracks.values() {
                all_tracks.extend(pls.iter().cloned());
            }
            let tracks = dedupe_tracks(all_tracks);
            let mode = self.sort_mode_for("popular").to_string();
            let asc = mode == "popularity_asc";
            let scores: Vec<Option<f64>> = tracks
                .iter()
                .map(|t| self.pop_score_for(&t.artists, &t.title))
                .collect();
            let mut idxs: Vec<usize> = (0..tracks.len()).collect();
            idxs.sort_by(|&i, &j| {
                let cmp = match (scores[i], scores[j]) {
                    (Some(x), Some(y)) => if asc { x.total_cmp(&y) } else { y.total_cmp(&x) },
                    (Some(_), None) => std::cmp::Ordering::Less,
                    (None, Some(_)) => std::cmp::Ordering::Greater,
                    (None, None) => std::cmp::Ordering::Equal,
                };
                cmp.then_with(|| tracks[i].title.to_lowercase().cmp(&tracks[j].title.to_lowercase()))
            });
            let tracks: Vec<Track> = idxs.into_iter().map(|i| tracks[i].clone()).collect();
            self.set_tracks_rows(&format!("󰈸 Top Popular ({})", tracks.len()), tracks, false);
            self.spawn_yt_popularity_sync();
            return;
        }
        if view == "favorites" {
            let mut favs = self.cache.favorites.clone();
            self.enrich_track_dates(&mut favs);
            sort_tracks(&mut favs, mode);
            self.set_tracks_rows(&format!("󰋑 Favorites ({})", favs.len()), favs, false);
        } else if view == "albums" && !self.cached_albums.is_empty() {
            let mut albs = self.cached_albums.clone();
            match mode {
                "title_asc" | "album_asc" => albs.sort_by(|a, b| a.title.to_lowercase().cmp(&b.title.to_lowercase())),
                "title_desc" => albs.sort_by(|a, b| b.title.to_lowercase().cmp(&a.title.to_lowercase())),
                "artist_asc" => albs.sort_by(|a, b| {
                    a.artists
                        .to_lowercase()
                        .cmp(&b.artists.to_lowercase())
                        .then_with(|| a.title.to_lowercase().cmp(&b.title.to_lowercase()))
                }),
                "oldest" => albs.reverse(),
                "release_desc" => albs.sort_by(|a, b| {
                    let ha = a.date != 0;
                    let hb = b.date != 0;
                    hb.cmp(&ha)
                        .then_with(|| b.date.cmp(&a.date))
                        .then_with(|| a.title.to_lowercase().cmp(&b.title.to_lowercase()))
                }),
                "release_asc" => albs.sort_by(|a, b| {
                    let ha = a.date != 0;
                    let hb = b.date != 0;
                    hb.cmp(&ha)
                        .then_with(|| a.date.cmp(&b.date))
                        .then_with(|| a.title.to_lowercase().cmp(&b.title.to_lowercase()))
                }),
                "duration_asc" => albs.sort_by(|a, b| a.duration.total_cmp(&b.duration)),
                "duration_desc" => albs.sort_by(|a, b| b.duration.total_cmp(&a.duration)),
                "popularity" | "popularity_asc" => {
                    let asc = mode == "popularity_asc";
                    let scores: Vec<Option<f64>> = albs
                        .iter()
                        .map(|a| self.pop_score_for(&a.artists, &a.title))
                        .collect();
                    let mut idxs: Vec<usize> = (0..albs.len()).collect();
                    idxs.sort_by(|&i, &j| {
                        let cmp = match (scores[i], scores[j]) {
                            (Some(x), Some(y)) => if asc { x.total_cmp(&y) } else { y.total_cmp(&x) },
                            (Some(_), None) => std::cmp::Ordering::Less,
                            (None, Some(_)) => std::cmp::Ordering::Greater,
                            (None, None) => std::cmp::Ordering::Equal,
                        };
                        cmp.then_with(|| albs[i].title.to_lowercase().cmp(&albs[j].title.to_lowercase()))
                    });
                    albs = idxs.into_iter().map(|i| albs[i].clone()).collect();
                }
                _ => {} // newest / default = server order (created_date desc)
            }
            self.rows = albs.into_iter().map(RowItem::Album).collect();
            self.album_grid_idx = 0;
            self.reset_cursor();
            if matches!(mode, "popularity" | "popularity_asc") {
                self.spawn_yt_popularity_sync();
            }
        } else {
            let mut tracks: Vec<Track> = self
                .rows
                .iter()
                .filter_map(|r| if let RowItem::Track(t) = r { Some(t.clone()) } else { None })
                .collect();
            if !tracks.is_empty() {
                let has_back = matches!(self.rows.first(), Some(RowItem::Back));
                self.enrich_track_dates(&mut tracks);
                if view == "search" && mode == "relevance" {
                    let q = self.title.split('"').nth(1).unwrap_or("").to_string();
                    self.rerank_search_rows(&q);
                } else if matches!(mode, "popularity" | "popularity_asc") {
                    let asc = mode == "popularity_asc";
                    let scores: Vec<Option<f64>> = tracks
                        .iter()
                        .map(|t| self.pop_score_for(&t.artists, &t.title))
                        .collect();
                    let mut idxs: Vec<usize> = (0..tracks.len()).collect();
                    idxs.sort_by(|&i, &j| {
                        let cmp = match (scores[i], scores[j]) {
                            (Some(x), Some(y)) => if asc { x.total_cmp(&y) } else { y.total_cmp(&x) },
                            (Some(_), None) => std::cmp::Ordering::Less,
                            (None, Some(_)) => std::cmp::Ordering::Greater,
                            (None, None) => std::cmp::Ordering::Equal,
                        };
                        cmp.then_with(|| tracks[i].title.to_lowercase().cmp(&tracks[j].title.to_lowercase()))
                    });
                    tracks = idxs.into_iter().map(|i| tracks[i].clone()).collect();
                } else {
                    sort_tracks(&mut tracks, mode);
                }
                let title = self.title.clone();
                self.set_tracks_rows(&title, tracks, has_back);
                if view == "search" && mode == "relevance" {
                    let q = self.title.split('"').nth(1).unwrap_or("").to_string();
                    self.rerank_search_rows(&q);
                } else if matches!(mode, "popularity" | "popularity_asc") {
                    self.spawn_yt_popularity_sync();
                }
            }
        }
        self.status_msg = format!("Sort: {}", sort_label(mode));
    }

    fn add_track_to_playlist(&mut self, pid: String, name: String, track: Track) {
        if !self.online {
            offline_pl::enqueue(&pid, &name, &track.trackhash, &track.title);
            self.status_msg = format!("Queued offline for {name}: {} (syncs when online)", track.title);
            return;
        }
        let api = self.api.clone();
        let tx = self.tx.clone();
        let hash = track.trackhash.clone();
        let title = track.title.clone();
        std::thread::spawn(move || {
            let target_pid = if pid == "__new__" {
                match api.create_playlist(&name) {
                    Ok(pl) => pl.id,
                    Err(_) => {
                        offline_pl::enqueue("__new__", &name, &hash, &title);
                        let _ = tx.send(BgMsg::Status(format!("Offline — queued for new playlist {name}")));
                        return;
                    }
                }
            } else {
                pid.clone()
            };
            match api.add_to_playlist(&target_pid, &hash) {
                Ok(()) => {
                    let _ = tx.send(BgMsg::Status(format!("Added to {name}: {title}")));
                    if let Ok(pls) = api.get_playlists() {
                        let _ = tx.send(BgMsg::Playlists(pls));
                    }
                }
                Err(_) => {
                    offline_pl::enqueue(&pid, &name, &hash, &title);
                    let _ = tx.send(BgMsg::Status(format!("Saved offline for {name}: {title}")));
                }
            }
        });
    }

    fn draw_sort_modal(&self, frame: &mut Frame, area: Rect, sel: usize) {
        let w = 34u16.min(area.width.saturating_sub(2));
        let h = (SORT_MODES.len() as u16 + 2).min(area.height.saturating_sub(2));
        let popup = Rect::new(
            area.x + (area.width.saturating_sub(w)) / 2,
            area.y + (area.height.saturating_sub(h)) / 2,
            w,
            h,
        );
        frame.render_widget(Clear, popup);
        let items: Vec<ListItem> = SORT_MODES
            .iter()
            .map(|&m| {
                let mark = if m == self.current_sort_mode() { "● " } else { "  " };
                ListItem::new(format!("{mark}{}", sort_label(m))).style(Style::default().fg(self.theme.fg))
            })
            .collect();
        let mut st = ListState::default();
        st.select(Some(sel));
        let list = List::new(items)
            .highlight_style(Style::default().bg(self.theme.sel).fg(self.theme.fg_bright).add_modifier(Modifier::BOLD))
            .block(
                Block::default()
                    .title(" ⇅ Sort (j/k, Enter, Esc) ")
                    .borders(Borders::ALL)
                    .border_type(BorderType::Rounded)
                    .border_style(Style::default().fg(self.theme.accent)),
            );
        frame.render_stateful_widget(list, popup, &mut st);
    }

    fn draw_playlist_modal(
        &self,
        frame: &mut Frame,
        area: Rect,
        track: &Track,
        sel: usize,
        creating: bool,
        new_name: &str,
    ) {
        let w = 44u16.min(area.width.saturating_sub(2));
        let h = (self.cache.playlists.len() as u16 + 5).clamp(8, area.height.saturating_sub(2));
        let popup = Rect::new(
            area.x + (area.width.saturating_sub(w)) / 2,
            area.y + (area.height.saturating_sub(h)) / 2,
            w,
            h,
        );
        frame.render_widget(Clear, popup);
        let title = format!(" Add \"{}\" to Playlist ", trunc_str(&track.title, 20));
        if creating {
            let p = Paragraph::new(format!("\n New playlist name:\n > {new_name}▌\n\n Enter: Create & Add   Esc: Back"))
                .style(Style::default().fg(self.theme.fg))
                .block(
                    Block::default()
                        .title(title)
                        .borders(Borders::ALL)
                        .border_type(BorderType::Rounded)
                        .border_style(Style::default().fg(self.theme.accent)),
                );
            frame.render_widget(p, popup);
            return;
        }
        let mut items = vec![ListItem::new(" + New Playlist (n)").style(Style::default().fg(self.theme.green))];
        for pl in &self.cache.playlists {
            items.push(
                ListItem::new(format!(" 󰲸 {} ({})", pl.name, pl.count)).style(Style::default().fg(self.theme.fg)),
            );
        }
        let mut st = ListState::default();
        st.select(Some(sel));
        let list = List::new(items)
            .highlight_style(Style::default().bg(self.theme.sel).fg(self.theme.fg_bright).add_modifier(Modifier::BOLD))
            .block(
                Block::default()
                    .title(title)
                    .borders(Borders::ALL)
                    .border_type(BorderType::Rounded)
                    .border_style(Style::default().fg(self.theme.accent)),
            );
        frame.render_stateful_widget(list, popup, &mut st);
    }

    fn draw_help_modal(&self, frame: &mut Frame, area: Rect) {
        let text = "\
Navigation
  j/k, gg/G, ^d/^u   Move cursor / jump
  h/l, Tab           Sidebar ↔ list
  Enter / l          Play track / open album / artist / playlist
  Backspace / ^o     Go back (restores cursor)
  1–6 / Alt+j,k      Home / Fav / Albums / Artists / Playlists / Queue
  v / V              Toggle Album Grid ↔ List / Artist tabs

Playback & Library
  Space              Play / Pause (synced with mpv)
  n / p              Next / Previous track
  [ / ]              Seek -10s / +10s
  - / +              Volume down / up
  z / r              Shuffle / Repeat
  f                  Toggle Favorite (keeps cursor)
  a / A              Enqueue / Add to Playlist (offline-safe)
  J / K (in Queue)   Move track down / up in Queue
  d                  Download track (or remove in Queue)
  c / C / U          Toggle inline clip / Pick clip / Paste URL
  ,/.  {/}           Clip sync offset ±1s / ±10s (saved)
  b / R              Go to Album / Go to Artist
  s / S              Sort picker modal / Flip sort
  P / ^p             Push / Pull queue with Navidrome
  L / O              Login / Settings modal
  T                  Cycle theme (midnight/nord/gruvbox/catppuccin)
  /                  Search
  ^l                 Lyrics modal
  q / :q / :wq       Quit";
        let w = 68u16.min(area.width.saturating_sub(2));
        let h = 30u16.min(area.height.saturating_sub(2));
        let popup = Rect::new(
            area.x + (area.width.saturating_sub(w)) / 2,
            area.y + (area.height.saturating_sub(h)) / 2,
            w,
            h,
        );
        let total_lines = text.lines().count() as u16;
        let inner_h = h.saturating_sub(2);
        let max_scroll = total_lines.saturating_sub(inner_h);
        let scroll = self.help_scroll.min(max_scroll);
        frame.render_widget(Clear, popup);
        let p = Paragraph::new(text)
            .scroll((scroll, 0))
            .style(Style::default().fg(self.theme.fg))
            .block(
                Block::default()
                    .title(" Keybinds (j/k scroll · Esc/q/? close) ")
                    .borders(Borders::ALL)
                    .border_type(BorderType::Rounded)
                    .border_style(Style::default().fg(self.theme.accent)),
            );
        frame.render_widget(p, popup);
    }

    fn render_artist_tab(&mut self) {
        let Some(page) = self.artist_page.clone() else {
            return;
        };
        let tabs = ["Songs", "Albums", "Singles & EPs"];
        let active = tabs[self.artist_tab % tabs.len()];
        let mut items = vec![RowItem::Back];
        match self.artist_tab % 3 {
            0 => {
                let mut tracks = dedupe_tracks(page.tracks.clone());
                let mode = self.sort_mode_for("artist_detail").to_string();
                if matches!(mode.as_str(), "popularity" | "popularity_asc") {
                    let asc = mode == "popularity_asc";
                    let scores: Vec<Option<f64>> = tracks
                        .iter()
                        .map(|t| self.pop_score_for(&t.artists, &t.title))
                        .collect();
                    let mut idxs: Vec<usize> = (0..tracks.len()).collect();
                    idxs.sort_by(|&i, &j| {
                        let cmp = match (scores[i], scores[j]) {
                            (Some(x), Some(y)) => if asc { x.total_cmp(&y) } else { y.total_cmp(&x) },
                            (Some(_), None) => std::cmp::Ordering::Less,
                            (None, Some(_)) => std::cmp::Ordering::Greater,
                            (None, None) => std::cmp::Ordering::Equal,
                        };
                        cmp.then_with(|| tracks[i].title.to_lowercase().cmp(&tracks[j].title.to_lowercase()))
                    });
                    tracks = idxs.into_iter().map(|i| tracks[i].clone()).collect();
                } else {
                    sort_tracks(&mut tracks, &mode);
                }
                self.title = format!("󰠃 {} · [{active}] ({} songs, v: tab)", page.artist.name, tracks.len());
                items.extend(tracks.into_iter().map(RowItem::Track));
            }
            1 => {
                self.title = format!("󰠃 {} · [{active}] ({} albums, v: tab)", page.artist.name, page.albums.len());
                items.extend(page.albums.into_iter().map(RowItem::Album));
            }
            _ => {
                self.title = format!("󰠃 {} · [{active}] ({} releases, v: tab)", page.artist.name, page.singles.len());
                items.extend(page.singles.into_iter().map(RowItem::Album));
            }
        }
        self.rows = items;
        self.reset_cursor();
    }

    fn go_back(&mut self) {
        match self.view.as_str() {
            "album_detail" => {
                self.current_album_meta = None;
                self.spawn_load_view("albums");
            }
            "artist_detail" => {
                self.artist_page = None;
                self.spawn_load_view("artists");
            }
            "playlist_detail" => self.spawn_load_view("playlists"),
            "search" => {
                self.saved_searches.remove(&self.last_nav_section);
                let target = if self.last_nav_section.is_empty() {
                    "favorites".to_string()
                } else {
                    self.last_nav_section.clone()
                };
                self.spawn_load_view(&target);
            }
            "search_local" => {
                self.saved_searches.remove(&self.last_nav_section);
                if let Some(full) = self.search_source_tracks.take() {
                    let prev_view = std::mem::take(&mut self.search_source_view);
                    let prev_title = std::mem::take(&mut self.search_source_title);
                    let has_back = matches!(
                        prev_view.as_str(),
                        "playlist_detail" | "album_detail" | "artist_detail"
                    );
                    self.view = prev_view;
                    self.set_tracks_rows(&prev_title, full, has_back);
                } else {
                    self.spawn_load_view_inner("favorites", false);
                }
            }
            _ => {
                if let Some(prev) = self.nav_history.pop() {
                    if let Some(nav_i) = NAV_ITEMS.iter().position(|(id, _)| *id == prev.as_str()) {
                        self.nav_state.select(Some(nav_i));
                    }
                    self.spawn_load_view_inner(&prev, false);
                }
            }
        }
    }

    fn activate_selected(&mut self) {
        if self.focus_sidebar {
            if let Some(i) = self.nav_state.selected() {
                let id = NAV_ITEMS[i].0;
                self.focus_sidebar = false;
                self.spawn_load_view(id);
            }
            return;
        }
        if self.in_album_grid() {
            if let Some(RowItem::Album(alb)) = self.rows.get(self.album_grid_idx).cloned() {
                self.saved_cursors.insert("albums".to_string(), self.album_grid_idx);
                let tx = self.tx.clone();
                let api = self.api.clone();
                let hash = alb.albumhash.clone();
                let title = alb.title.clone();
                self.status_msg = format!("Loading {title}…");
                std::thread::spawn(move || {
                    if let Ok(tracks) = api.get_album_tracks(&hash) {
                        let _ = tx.send(BgMsg::AlbumTracks { album: alb, tracks });
                    }
                });
            }
            return;
        }
        let Some(idx) = self.table_state.selected() else {
            return;
        };
        if idx >= self.rows.len() {
            return;
        }
        match &self.rows[idx] {
            RowItem::Back => {
                self.go_back();
            }
            RowItem::Track(t) => {
                let t_clone = t.clone();
                if self.view == "queue" {
                    // Clicking inside Queue jumps to that track WITHOUT reshuffling!
                    self.player.jump_to(idx, &self.api);
                    self.ensure_cover(&t_clone);
                    self.status_msg = format!("Playing: {} — {}", t_clone.title, t_clone.artists);
                } else if self.view == "search_local" {
                    if let Some(full) = self.search_source_tracks.clone() {
                        let start = full
                            .iter()
                            .position(|x| x.trackhash == t.trackhash)
                            .unwrap_or(0);
                        self.player.play_queue(full, start, &self.api);
                        self.ensure_cover(&t_clone);
                        self.status_msg = format!("Playing: {} — {}", t_clone.title, t_clone.artists);
                    }
                } else {
                    let tracks: Vec<Track> = self
                        .rows
                        .iter()
                        .filter_map(|r| if let RowItem::Track(tr) = r { Some(tr.clone()) } else { None })
                        .collect();
                    let start = tracks
                        .iter()
                        .position(|x| x.trackhash == t.trackhash)
                        .unwrap_or(0);
                    if self.is_follower() {
                        self.sync_send(sync::SyncCmd::PlayQueue { tracks, start_idx: start });
                    } else {
                        self.player.play_queue(tracks, start, &self.api);
                    }
                    self.ensure_cover(&t_clone);
                    self.status_msg = format!("Playing: {} — {}", t_clone.title, t_clone.artists);
                }
            }
            RowItem::Album(alb) => {
                self.saved_cursors.insert("albums".to_string(), idx);
                self.album_grid_idx = idx;
                let tx = self.tx.clone();
                let api = self.api.clone();
                let alb_c = alb.clone();
                let hash = alb.albumhash.clone();
                let title = alb.title.clone();
                self.status_msg = format!("Loading {title}…");
                std::thread::spawn(move || {
                    if let Ok(tracks) = api.get_album_tracks(&hash) {
                        let _ = tx.send(BgMsg::AlbumTracks { album: alb_c, tracks });
                    }
                });
            }
            RowItem::Artist(art) => {
                self.saved_cursors.insert("artists".to_string(), idx);
                let ah = art.artisthash.clone();
                let name = art.name.clone();
                if self.online && !ah.is_empty() {
                    let tx = self.tx.clone();
                    let api = self.api.clone();
                    self.status_msg = format!("Loading {name}…");
                    std::thread::spawn(move || {
                        if let Ok(page) = api.get_artist_page(&ah) {
                            let _ = tx.send(BgMsg::ArtistPage(page));
                        }
                    });
                } else {
                    self.run_search(&name);
                }
            }
            RowItem::Playlist(pl) => {
                self.saved_cursors.insert("playlists".to_string(), idx);
                let id = pl.id.clone();
                let name = pl.name.clone();
                if let Some(cached) = self.cache.playlist_tracks.get(&id).cloned() {
                    self.view = "playlist_detail".to_string();
                    self.set_tracks_rows(&format!("󰲸 {name} ({} tracks)", cached.len()), cached, true);
                }
                if self.online {
                    let tx = self.tx.clone();
                    let api = self.api.clone();
                    std::thread::spawn(move || {
                        if let Ok(tracks) = api.get_playlist_tracks(&id) {
                            let _ = tx.send(BgMsg::PlaylistTracks { id, name, tracks });
                        }
                    });
                }
            }
        }
    }

    fn run_search(&mut self, query: &str) {
        let q = query.trim().to_string();
        if q.is_empty() {
            return;
        }
        let ql = q.to_lowercase();

        // Snapshot current track list when searching in "This list" scope
        let pool: Vec<Track> = if self.search_scope_local {
            let full = if self.view == "search_local" {
                self.search_source_tracks.clone().unwrap_or_default()
            } else {
                let tracks: Vec<Track> = self
                    .rows
                    .iter()
                    .filter_map(|r| {
                        if let RowItem::Track(tr) = r {
                            Some(tr.clone())
                        } else {
                            None
                        }
                    })
                    .collect();
                self.search_source_view = self.view.clone();
                self.search_source_title = self.title.clone();
                self.search_source_tracks = Some(tracks.clone());
                tracks
            };
            full
        } else {
            self.search_source_tracks = None;
            self.search_source_view.clear();
            self.search_source_title.clear();
            self.cache.favorites.clone()
        };

        // Lyrics search mode (works in both "This list" and "Everywhere")
        if self.search_lyrics {
            let api = self.api.clone();
            let tx = self.tx.clone();
            let cached = self.lyrics_cache.clone();
            let q_clone = q.clone();
            let ql_clone = ql.clone();
            let scope_label = if self.search_scope_local { "this list" } else { "favorites" };
            self.status_msg = format!("Searching lyrics in {scope_label} ({} tracks)…", pool.len());
            std::thread::spawn(move || {
                let mut hits: Vec<Track> = Vec::new();
                let mut updates: Vec<(String, String)> = Vec::new();
                let mut missing: Vec<Track> = Vec::new();
                for t in pool {
                    if let Some(txt) = cached.get(&t.trackhash) {
                        if txt.contains(&ql_clone) {
                            hits.push(t);
                        }
                    } else {
                        missing.push(t);
                    }
                }
                if !missing.is_empty() {
                    let chunk_size = (missing.len() + 5) / 6;
                    let mut handles = Vec::new();
                    for chunk in missing.chunks(chunk_size.max(1)) {
                        let c = chunk.to_vec();
                        let a = api.clone();
                        let ql_t = ql_clone.clone();
                        handles.push(std::thread::spawn(move || {
                            let mut h = Vec::new();
                            let mut u = Vec::new();
                            for t in c {
                                if let Ok((_synced, lines)) = a.fetch_lyrics_synced(&t) {
                                    let joined = lines
                                        .into_iter()
                                        .map(|(_, s)| s)
                                        .collect::<Vec<_>>()
                                        .join("\n")
                                        .to_lowercase();
                                    if joined.contains(&ql_t) {
                                        h.push(t.clone());
                                    }
                                    u.push((t.trackhash, joined));
                                } else {
                                    u.push((t.trackhash, String::new()));
                                }
                            }
                            (h, u)
                        }));
                    }
                    for h in handles {
                        if let Ok((mut ch, mut cu)) = h.join() {
                            hits.append(&mut ch);
                            updates.append(&mut cu);
                        }
                    }
                }
                let _ = tx.send(BgMsg::LyricsSearchDone {
                    query: q_clone,
                    tracks: hits,
                    cache_updates: updates,
                });
            });
            return;
        }

        if self.search_scope_local {
            let hits: Vec<Track> = pool
                .into_iter()
                .filter(|t| {
                    t.title.to_lowercase().contains(&ql)
                        || t.artists.to_lowercase().contains(&ql)
                        || t.album.to_lowercase().contains(&ql)
                })
                .collect();
            self.view = "search_local".to_string();
            let prefix = if self.search_source_view == "favorites" {
                "󰋑 Favorites"
            } else if self.search_source_view == "home" {
                "󰋜 Home"
            } else {
                "Filter"
            };
            self.set_tracks_rows(&format!("{prefix} · \"{q}\" ({})", hits.len()), hits, true);
            self.status_msg = "Enter: Play in full queue  ·  Backspace: Back to list".to_string();
            return;
        }
        let local_hits: Vec<Track> = self
            .cache
            .favorites
            .iter()
            .filter(|t| {
                t.title.to_lowercase().contains(&ql)
                    || t.artists.to_lowercase().contains(&ql)
                    || t.album.to_lowercase().contains(&ql)
            })
            .cloned()
            .collect();
        self.view = "search".to_string();
        self.set_tracks_rows(&format!("Search \"{q}\" ({})", local_hits.len()), local_hits, true);
        if self.online {
            let tx = self.tx.clone();
            let api = self.api.clone();
            std::thread::spawn(move || {
                if let Ok(res) = api.search_top(&q) {
                    if !res.artists.is_empty() || !res.albums.is_empty() || !res.tracks.is_empty() {
                        let _ = tx.send(BgMsg::SearchTop { query: q, res });
                        return;
                    }
                }
                if let Ok(tracks) = api.search_tracks(&q) {
                    let _ = tx.send(BgMsg::Search { query: q, tracks });
                }
            });
        }
    }

    fn move_cursor(&mut self, delta: isize) {
        if self.focus_sidebar {
            let cur = self.nav_state.selected().unwrap_or(0) as isize;
            let next = (cur + delta).clamp(0, NAV_ITEMS.len() as isize - 1) as usize;
            self.nav_state.select(Some(next));
            return;
        }
        if self.in_album_grid() {
            let cur = self.album_grid_idx as isize;
            let next = (cur + delta).clamp(0, self.rows.len() as isize - 1) as usize;
            self.album_grid_idx = next;
            return;
        }
        if self.rows.is_empty() {
            return;
        }
        let cur = self.table_state.selected().unwrap_or(0) as isize;
        let next = (cur + delta).clamp(0, self.rows.len() as isize - 1) as usize;
        self.table_state.select(Some(next));
    }

    fn handle_key(&mut self, code: KeyCode, mods: KeyModifiers) {
        if mods.contains(KeyModifiers::CONTROL) && code == KeyCode::Char('c') {
            self.should_quit = true;
            return;
        }
        if self.sort_modal.is_some() {
            let cur = self.sort_modal.unwrap_or(0);
            match code {
                KeyCode::Esc | KeyCode::Char('q') => self.sort_modal = None,
                KeyCode::Char('j') | KeyCode::Down => {
                    self.sort_modal = Some((cur + 1).min(SORT_MODES.len() - 1));
                }
                KeyCode::Char('k') | KeyCode::Up => {
                    self.sort_modal = Some(cur.saturating_sub(1));
                }
                KeyCode::Enter | KeyCode::Char('l') => {
                    let mode = SORT_MODES[cur];
                    self.sort_modal = None;
                    self.apply_sort_mode(mode);
                }
                _ => {}
            }
            return;
        }
        if self.pop_modal.is_some() {
            match code {
                KeyCode::Esc | KeyCode::Char('q') | KeyCode::Char('i') | KeyCode::Enter => {
                    self.pop_modal = None;
                }
                _ => {}
            }
            return;
        }
        if self.help_modal {
            match code {
                KeyCode::Esc | KeyCode::Char('q') | KeyCode::Char('?') => self.help_modal = false,
                KeyCode::Char('j') | KeyCode::Down => {
                    self.help_scroll = self.help_scroll.saturating_add(1);
                }
                KeyCode::Char('k') | KeyCode::Up => {
                    self.help_scroll = self.help_scroll.saturating_sub(1);
                }
                KeyCode::Char('d') if mods.contains(KeyModifiers::CONTROL) => {
                    self.help_scroll = self.help_scroll.saturating_add(8);
                }
                KeyCode::Char('u') if mods.contains(KeyModifiers::CONTROL) => {
                    self.help_scroll = self.help_scroll.saturating_sub(8);
                }
                KeyCode::Char('g') | KeyCode::Home => self.help_scroll = 0,
                KeyCode::Char('G') | KeyCode::End => self.help_scroll = 100,
                _ => {}
            }
            return;
        }
        if let Some((track, mut idx, mut creating, mut new_name)) = self.playlist_modal.take() {
            if creating {
                match code {
                    KeyCode::Esc => {
                        creating = false;
                        new_name.clear();
                        self.playlist_modal = Some((track, idx, creating, new_name));
                    }
                    KeyCode::Enter => {
                        let name = new_name.trim().to_string();
                        if !name.is_empty() {
                            self.add_track_to_playlist("__new__".to_string(), name, track);
                        }
                    }
                    KeyCode::Backspace => {
                        new_name.pop();
                        self.playlist_modal = Some((track, idx, creating, new_name));
                    }
                    KeyCode::Char(c) => {
                        new_name.push(c);
                        self.playlist_modal = Some((track, idx, creating, new_name));
                    }
                    _ => self.playlist_modal = Some((track, idx, creating, new_name)),
                }
                return;
            }
            let total = self.cache.playlists.len() + 1; // +1 for "+ New Playlist"
            match code {
                KeyCode::Esc | KeyCode::Char('q') => {}
                KeyCode::Char('j') | KeyCode::Down => {
                    idx = (idx + 1).min(total.saturating_sub(1));
                    self.playlist_modal = Some((track, idx, false, new_name));
                }
                KeyCode::Char('k') | KeyCode::Up => {
                    idx = idx.saturating_sub(1);
                    self.playlist_modal = Some((track, idx, false, new_name));
                }
                KeyCode::Char('n') => {
                    self.playlist_modal = Some((track, idx, true, String::new()));
                }
                KeyCode::Enter | KeyCode::Char('l') => {
                    if idx == 0 {
                        self.playlist_modal = Some((track, idx, true, String::new()));
                    } else if let Some(pl) = self.cache.playlists.get(idx - 1).cloned() {
                        self.add_track_to_playlist(pl.id, pl.name, track);
                    }
                }
                _ => self.playlist_modal = Some((track, idx, false, new_name)),
            }
            return;
        }
        if let Some((th, query, results, mut sel)) = self.clip_picker_modal.take() {
            match code {
                KeyCode::Esc | KeyCode::Char('q') => {}
                KeyCode::Char('j') | KeyCode::Down => {
                    sel = (sel + 1).min(results.len().saturating_sub(1));
                    self.clip_picker_modal = Some((th, query, results, sel));
                }
                KeyCode::Char('k') | KeyCode::Up => {
                    sel = sel.saturating_sub(1);
                    self.clip_picker_modal = Some((th, query, results, sel));
                }
                KeyCode::Enter | KeyCode::Char('l') => {
                    if let Some(chosen) = results.get(sel).cloned() {
                        let entry = clips::ClipEntry {
                            url: chosen.url(),
                            title: chosen.title,
                            offset: 0.0,
                            video_id: chosen.video_id,
                            verified: true,
                            synced: false,
                        };
                        clips::put_cached(&th, entry);
                        self.clip_on = true;
                        self.nav_state.select(Some(5));
                        self.view = "queue".to_string();
                        self.render_queue();
                        self.start_clip_for_current();
                    }
                }
                _ => self.clip_picker_modal = Some((th, query, results, sel)),
            }
            return;
        }
        if let Some((th, mut url_buf)) = self.clip_url_modal.take() {
            match code {
                KeyCode::Esc => {}
                KeyCode::Enter => {
                    let url = url_buf.trim().to_string();
                    if !url.is_empty() {
                        let vid = url
                            .split("v=")
                            .nth(1)
                            .and_then(|s| s.split('&').next())
                            .or_else(|| url.split("youtu.be/").nth(1).and_then(|s| s.split('?').next()))
                            .unwrap_or("")
                            .to_string();
                        let entry = clips::ClipEntry {
                            url,
                            title: "Custom clip".to_string(),
                            offset: 0.0,
                            video_id: vid,
                            verified: true,
                            synced: false,
                        };
                        clips::put_cached(&th, entry);
                        self.clip_on = true;
                        self.nav_state.select(Some(5));
                        self.view = "queue".to_string();
                        self.render_queue();
                        self.start_clip_for_current();
                    }
                }
                KeyCode::Backspace => {
                    url_buf.pop();
                    self.clip_url_modal = Some((th, url_buf));
                }
                KeyCode::Char(c) => {
                    url_buf.push(c);
                    self.clip_url_modal = Some((th, url_buf));
                }
                _ => self.clip_url_modal = Some((th, url_buf)),
            }
            return;
        }
        if let Some((mut srv, mut user, mut pass, mut field)) = self.login_modal.take() {
            match code {
                KeyCode::Esc => {}
                KeyCode::Tab | KeyCode::Down => {
                    field = (field + 1) % 3;
                    self.login_modal = Some((srv, user, pass, field));
                }
                KeyCode::Up | KeyCode::BackTab => {
                    field = (field + 2) % 3;
                    self.login_modal = Some((srv, user, pass, field));
                }
                KeyCode::Backspace => {
                    match field {
                        0 => { srv.pop(); }
                        1 => { user.pop(); }
                        _ => { pass.pop(); }
                    }
                    self.login_modal = Some((srv, user, pass, field));
                }
                KeyCode::Enter => {
                    if field < 2 {
                        field += 1;
                        self.login_modal = Some((srv, user, pass, field));
                    } else {
                        let api = self.api.clone();
                        let tx = self.tx.clone();
                        let srv_c = srv.trim().trim_end_matches('/').to_string();
                        let user_c = user.trim().to_string();
                        let pass_c = pass.clone();
                        self.status_msg = "Logging in…".to_string();
                        self.login_modal = Some((srv, user, pass, field));
                        std::thread::spawn(move || match api.login(&srv_c, &user_c, &pass_c) {
                            Ok(token) => {
                                let _ = tx.send(BgMsg::LoginOk { server_url: srv_c, username: user_c, token });
                            }
                            Err(e) => {
                                let _ = tx.send(BgMsg::Status(format!("Login failed: {e}")));
                            }
                        });
                    }
                }
                KeyCode::Char(c) if !mods.contains(KeyModifiers::CONTROL) => {
                    match field {
                        0 => srv.push(c),
                        1 => user.push(c),
                        _ => pass.push(c),
                    }
                    self.login_modal = Some((srv, user, pass, field));
                }
                _ => self.login_modal = Some((srv, user, pass, field)),
            }
            return;
        }
        if let Some((mut row, editing, mut buf)) = self.settings_modal.take() {
            if editing {
                match code {
                    KeyCode::Esc => self.settings_modal = Some((row, false, String::new())),
                    KeyCode::Enter => {
                        match row {
                            0 => self.cfg.server_url = buf.trim().to_string(),
                            1 => self.cfg.local_music_dir = buf.trim().to_string(),
                            _ => {}
                        }
                        self.cfg.save();
                        self.api.base_url = self.cfg.server_url.clone();
                        self.status_msg = "Settings saved".to_string();
                        self.settings_modal = Some((row, false, String::new()));
                    }
                    KeyCode::Backspace => {
                        buf.pop();
                        self.settings_modal = Some((row, true, buf));
                    }
                    KeyCode::Char(c) => {
                        buf.push(c);
                        self.settings_modal = Some((row, true, buf));
                    }
                    _ => self.settings_modal = Some((row, true, buf)),
                }
                return;
            }
            match code {
                KeyCode::Esc | KeyCode::Char('q') | KeyCode::Char('O') => {}
                KeyCode::Char('j') | KeyCode::Down => {
                    row = (row + 1) % 5;
                    self.settings_modal = Some((row, false, String::new()));
                }
                KeyCode::Char('k') | KeyCode::Up => {
                    row = (row + 4) % 5;
                    self.settings_modal = Some((row, false, String::new()));
                }
                KeyCode::Enter | KeyCode::Char('l') => {
                    match row {
                        0 => self.settings_modal = Some((0, true, self.cfg.server_url.clone())),
                        1 => self.settings_modal = Some((1, true, self.cfg.local_music_dir.clone())),
                        2 => {
                            let next = match self.cfg.quality.as_str() {
                                "original" => "320",
                                "320" => "192",
                                "192" => "128",
                                _ => "original",
                            };
                            self.cfg.quality = next.to_string();
                            self.cfg.save();
                            self.settings_modal = Some((2, false, String::new()));
                        }
                        3 => {
                            let next = next_theme(self.theme.name);
                            self.theme = get_theme(next);
                            self.cfg.theme = next.to_string();
                            self.cfg.save();
                            self.settings_modal = Some((3, false, String::new()));
                        }
                        _ => {
                            let next = match self.cfg.views_column.as_str() {
                                "auto" => "always",
                                "always" => "off",
                                _ => "auto",
                            };
                            self.cfg.views_column = next.to_string();
                            self.cfg.save();
                            self.settings_modal = Some((4, false, String::new()));
                        }
                    }
                }
                _ => self.settings_modal = Some((row, false, String::new())),
            }
            return;
        }
        if let Some((_, _, _, ref mut scroll)) = self.lyrics_modal {
            match code {
                KeyCode::Esc | KeyCode::Char('q') => self.lyrics_modal = None,
                KeyCode::Char('l') if mods.contains(KeyModifiers::CONTROL) => self.lyrics_modal = None,
                KeyCode::Char('j') | KeyCode::Down => *scroll = scroll.saturating_add(1),
                KeyCode::Char('k') | KeyCode::Up => *scroll = scroll.saturating_sub(1),
                KeyCode::Char(' ') => {
                    self.player.toggle_pause(&self.api);
                    if self.clip_on {
                        if self.player.paused {
                            self.stop_clip_stream();
                        } else {
                            self.restart_clip_stream();
                        }
                    }
                }
                KeyCode::Char('[') => self.player.seek(-10.0),
                KeyCode::Char(']') => self.player.seek(10.0),
                KeyCode::Char('-') => {
                    self.player.set_volume(self.player.volume - 5);
                    self.cfg.volume = self.player.volume;
                    self.cfg.save();
                }
                KeyCode::Char('+') | KeyCode::Char('=') => {
                    self.player.set_volume(self.player.volume + 5);
                    self.cfg.volume = self.player.volume;
                    self.cfg.save();
                }
                KeyCode::Char('z') => {
                    let s = self.player.toggle_shuffle();
                    self.cfg.shuffle = s;
                    self.cfg.save();
                }
                KeyCode::Char('r') => {
                    let r = self.player.cycle_repeat();
                    self.cfg.repeat = r;
                    self.cfg.save();
                }
                KeyCode::Char('n') => {
                    self.player.next_track(&self.api);
                    if self.clip_on {
                        self.start_clip_for_current();
                    }
                    self.spawn_lyrics_fetch();
                }
                KeyCode::Char('p') => {
                    self.player.prev_track(&self.api);
                    if self.clip_on {
                        self.start_clip_for_current();
                    }
                    self.spawn_lyrics_fetch();
                }
                _ => {}
            }
            return;
        }
        if self.search_active {
            match code {
                KeyCode::Esc => {
                    self.search_active = false;
                    self.search_input.clear();
                }
                KeyCode::Tab => {
                    self.search_scope_local = !self.search_scope_local;
                }
                KeyCode::Char('l') if mods.contains(KeyModifiers::CONTROL) => {
                    self.search_lyrics = !self.search_lyrics;
                }
                KeyCode::Enter => {
                    let q = self.search_input.clone();
                    self.search_active = false;
                    self.search_input.clear();
                    self.run_search(&q);
                }
                KeyCode::Backspace => {
                    self.search_input.pop();
                }
                KeyCode::Char(c) if !mods.contains(KeyModifiers::CONTROL) => {
                    self.search_input.push(c);
                }
                _ => {}
            }
            return;
        }
        if mods.contains(KeyModifiers::CONTROL) && code == KeyCode::Char('l') {
            self.spawn_lyrics_fetch();
            return;
        }
        if let Some(mut cmd) = self.vim_cmd.take() {
            match code {
                KeyCode::Enter => {
                    self.status_msg.clear();
                    self.exec_vim_cmd(&cmd);
                }
                KeyCode::Esc => self.status_msg.clear(),
                KeyCode::Backspace => {
                    if cmd.pop().is_some() {
                        self.status_msg = format!(":{cmd}");
                        self.vim_cmd = Some(cmd);
                    } else {
                        self.status_msg.clear();
                    }
                }
                KeyCode::Char(c) if !mods.contains(KeyModifiers::CONTROL) => {
                    cmd.push(c);
                    self.status_msg = format!(":{cmd}");
                    self.vim_cmd = Some(cmd);
                }
                _ => self.status_msg.clear(),
            }
            return;
        }
        match code {
            KeyCode::Char(':') => {
                self.vim_cmd = Some(String::new());
                self.status_msg = ":".to_string();
            }
            KeyCode::Char('q') => self.should_quit = true,
            KeyCode::Char('j') if mods.contains(KeyModifiers::ALT) => {
                let cur = self.nav_state.selected().unwrap_or(0);
                let next = (cur + 1) % NAV_ITEMS.len();
                self.nav_state.select(Some(next));
                self.focus_sidebar = false;
                self.current_album_meta = None;
                self.artist_page = None;
                self.spawn_load_view(NAV_ITEMS[next].0);
            }
            KeyCode::Char('k') if mods.contains(KeyModifiers::ALT) => {
                let cur = self.nav_state.selected().unwrap_or(0);
                let next = (cur + NAV_ITEMS.len() - 1) % NAV_ITEMS.len();
                self.nav_state.select(Some(next));
                self.focus_sidebar = false;
                self.current_album_meta = None;
                self.artist_page = None;
                self.spawn_load_view(NAV_ITEMS[next].0);
            }
            KeyCode::Char('j') | KeyCode::Down => {
                let step = if self.in_album_grid() && !self.focus_sidebar {
                    self.album_grid_cols.max(1) as isize
                } else {
                    1
                };
                self.move_cursor(step);
            }
            KeyCode::Char('k') | KeyCode::Up => {
                let step = if self.in_album_grid() && !self.focus_sidebar {
                    -(self.album_grid_cols.max(1) as isize)
                } else {
                    -1
                };
                self.move_cursor(step);
            }
            KeyCode::Char('g') => {
                if self.pending_g.map(|t| t.elapsed() < Duration::from_millis(600)).unwrap_or(false) {
                    self.pending_g = None;
                    if self.focus_sidebar {
                        self.nav_state.select(Some(0));
                    } else if self.in_album_grid() {
                        self.album_grid_idx = 0;
                    } else if !self.rows.is_empty() {
                        self.table_state.select(Some(0));
                    }
                } else {
                    self.pending_g = Some(Instant::now());
                }
            }
            KeyCode::Char('G') => {
                if self.focus_sidebar {
                    self.nav_state.select(Some(NAV_ITEMS.len() - 1));
                } else if self.in_album_grid() {
                    self.album_grid_idx = self.rows.len().saturating_sub(1);
                } else if !self.rows.is_empty() {
                    self.table_state.select(Some(self.rows.len() - 1));
                }
            }
            KeyCode::Char('d') if mods.contains(KeyModifiers::CONTROL) => self.move_cursor(12),
            KeyCode::Char('u') if mods.contains(KeyModifiers::CONTROL) => self.move_cursor(-12),
            KeyCode::Tab => self.focus_sidebar = !self.focus_sidebar,
            KeyCode::Char('h') | KeyCode::Left => {
                if self.in_album_grid() && !self.focus_sidebar {
                    let cols = self.album_grid_cols.max(1);
                    if self.album_grid_idx % cols == 0 {
                        self.focus_sidebar = true;
                    } else {
                        self.album_grid_idx = self.album_grid_idx.saturating_sub(1);
                    }
                } else {
                    self.focus_sidebar = true;
                }
            }
            KeyCode::Char('l') | KeyCode::Right => {
                if self.in_album_grid() && !self.focus_sidebar {
                    let cols = self.album_grid_cols.max(1);
                    if self.album_grid_idx + 1 < self.rows.len() && (self.album_grid_idx + 1) % cols != 0 {
                        self.album_grid_idx += 1;
                    } else if self.album_grid_idx + 1 < self.rows.len() {
                        self.album_grid_idx += 1;
                    }
                } else {
                    self.activate_selected();
                }
            }
            KeyCode::Enter => self.activate_selected(),
            KeyCode::Char('v') => {
                if self.view == "albums" {
                    self.albums_grid_mode = !self.albums_grid_mode;
                } else if self.view == "artist_detail" {
                    self.artist_tab = (self.artist_tab + 1) % 3;
                    self.render_artist_tab();
                }
            }
            KeyCode::Char('V') => {
                if self.view == "artist_detail" {
                    self.artist_tab = (self.artist_tab + 2) % 3;
                    self.render_artist_tab();
                }
            }
            KeyCode::Char('T') => {
                let next = next_theme(self.theme.name);
                self.theme = get_theme(next);
                self.cfg.theme = next.to_string();
                self.cfg.save();
                self.status_msg = format!("Theme: {next}");
            }
            KeyCode::Char(' ') => {
                if self.is_follower() {
                    self.sync_send(sync::SyncCmd::TogglePause);
                    return;
                }
                self.player.toggle_pause(&self.api);
                if self.clip_on {
                    if self.player.paused {
                        self.stop_clip_stream();
                    } else {
                        self.restart_clip_stream();
                    }
                }
            }
            KeyCode::Char('n') => {
                if self.is_follower() {
                    self.sync_send(sync::SyncCmd::Next);
                    return;
                }
                self.player.next_track(&self.api);
                if let Some(cur) = self.player.current_track().cloned() {
                    self.ensure_cover(&cur);
                }
                if self.clip_on {
                    self.start_clip_for_current();
                }
            }
            KeyCode::Char('p') if !mods.contains(KeyModifiers::CONTROL) => {
                if self.is_follower() {
                    self.sync_send(sync::SyncCmd::Prev);
                    return;
                }
                self.player.prev_track(&self.api);
                if let Some(cur) = self.player.current_track().cloned() {
                    self.ensure_cover(&cur);
                }
                if self.clip_on {
                    self.start_clip_for_current();
                }
            }
            KeyCode::Char('[') => {
                if self.is_follower() {
                    self.sync_send(sync::SyncCmd::Seek(-10.0));
                    return;
                }
                self.player.seek(-10.0);
                if self.clip_on {
                    self.restart_clip_stream();
                }
            }
            KeyCode::Char(']') => {
                if self.is_follower() {
                    self.sync_send(sync::SyncCmd::Seek(10.0));
                    return;
                }
                self.player.seek(10.0);
                if self.clip_on {
                    self.restart_clip_stream();
                }
            }
            KeyCode::Char(',') => self.adjust_clip_offset(-1.0),
            KeyCode::Char('.') => self.adjust_clip_offset(1.0),
            KeyCode::Char('{') => self.adjust_clip_offset(-10.0),
            KeyCode::Char('}') => self.adjust_clip_offset(10.0),
            KeyCode::Char('-') => {
                if self.is_follower() {
                    self.sync_send(sync::SyncCmd::VolumeDelta(-5));
                    return;
                }
                self.player.set_volume(self.player.volume - 5);
                self.cfg.volume = self.player.volume;
                self.cfg.save();
            }
            KeyCode::Char('+') | KeyCode::Char('=') => {
                if self.is_follower() {
                    self.sync_send(sync::SyncCmd::VolumeDelta(5));
                    return;
                }
                self.player.set_volume(self.player.volume + 5);
                self.cfg.volume = self.player.volume;
                self.cfg.save();
            }
            KeyCode::Char('z') => {
                if self.is_follower() {
                    self.sync_send(sync::SyncCmd::ToggleShuffle);
                    return;
                }
                let on = self.player.toggle_shuffle();
                self.cfg.shuffle = on;
                self.cfg.save();
                if self.view == "queue" {
                    self.render_queue();
                }
                self.status_msg = if on {
                    "Shuffle: ON".to_string()
                } else {
                    "Shuffle: OFF".to_string()
                };
            }
            KeyCode::Char('r') => {
                if self.is_follower() {
                    self.sync_send(sync::SyncCmd::CycleRepeat);
                    return;
                }
                let mode = self.player.cycle_repeat();
                self.cfg.repeat = mode.clone();
                self.cfg.save();
                self.status_msg = format!("Repeat: {}", mode.to_uppercase());
            }
            KeyCode::Char('F') => {
                self.clip_fullscreen = !self.clip_fullscreen;
                if self.clip_fullscreen {
                    if !self.clip_on {
                        self.clip_on = true;
                        self.start_clip_for_current();
                    } else {
                        self.restart_clip_stream();
                    }
                    self.status_msg = "Fullscreen clip ON (F/Esc to exit)".to_string();
                } else {
                    if self.clip_on {
                        self.restart_clip_stream();
                    }
                    self.status_msg = "Fullscreen clip OFF".to_string();
                }
            }
            KeyCode::Char('s') => {
                let cur_mode = self.current_sort_mode();
                let cur = SORT_MODES
                    .iter()
                    .position(|&m| m == cur_mode)
                    .unwrap_or(0);
                self.sort_modal = Some(cur);
            }
            KeyCode::Char('S') => {
                let flipped = match self.current_sort_mode() {
                    "newest" => "oldest",
                    "oldest" => "newest",
                    "release_desc" => "release_asc",
                    "release_asc" => "release_desc",
                    "title_asc" => "title_desc",
                    "title_desc" => "title_asc",
                    "duration_asc" => "duration_desc",
                    "duration_desc" => "duration_asc",
                    _ => "newest",
                };
                self.apply_sort_mode(flipped);
            }
            KeyCode::Char('?') => {
                self.help_modal = true;
                self.help_scroll = 0;
            }
            KeyCode::Char('i') => {
                if let Some(idx) = self.table_state.selected() {
                    match self.rows.get(idx) {
                        Some(RowItem::Track(t)) => {
                            let k = popularity::cache_key(&t.artists, &t.title);
                            let entry = self.pop_cache.get(&k).cloned();
                            self.pop_modal = Some((t.artists.clone(), t.title.clone(), entry));
                        }
                        Some(RowItem::Album(a)) => {
                            let k = popularity::cache_key(&a.artists, &a.title);
                            let entry = self.pop_cache.get(&k).cloned();
                            self.pop_modal = Some((a.artists.clone(), a.title.clone(), entry));
                        }
                        _ => {}
                    }
                }
            }
            KeyCode::Char('B') => {
                self.pop_basis = match self.pop_basis.as_str() {
                    "composite" => "youtube".to_string(),
                    "youtube" => "deezer".to_string(),
                    _ => "composite".to_string(),
                };
                let label = match self.pop_basis.as_str() {
                    "youtube" => "YT Views",
                    "deezer" => "Deezer Rank",
                    _ => "Composite Score",
                };
                self.status_msg = format!("Popularity basis: {label}");
                if matches!(self.current_sort_mode(), "popularity" | "popularity_asc") {
                    self.sort_current_by_yt_popularity();
                }
            }
            KeyCode::Char('A') => {
                if let Some(idx) = self.table_state.selected() {
                    if let Some(RowItem::Track(t)) = self.rows.get(idx).cloned() {
                        self.playlist_modal = Some((t, 0, false, String::new()));
                    }
                }
            }
            KeyCode::Backspace | KeyCode::Char('H') => self.go_back(),
            KeyCode::Char('o') if mods.contains(KeyModifiers::CONTROL) => self.go_back(),
            KeyCode::Char('J') if self.view == "queue" && !self.focus_sidebar => {
                if let Some(idx) = self.table_state.selected() {
                    if idx + 1 < self.player.queue.len() {
                        self.player.queue.swap(idx, idx + 1);
                        if self.player.index == idx {
                            self.player.index = idx + 1;
                        } else if self.player.index == idx + 1 {
                            self.player.index = idx;
                        }
                        self.player.persist();
                        self.rows = self.player.queue.iter().cloned().map(RowItem::Track).collect();
                        self.table_state.select(Some(idx + 1));
                    }
                }
            }
            KeyCode::Char('K') if self.view == "queue" && !self.focus_sidebar => {
                if let Some(idx) = self.table_state.selected() {
                    if idx > 0 && idx < self.player.queue.len() {
                        self.player.queue.swap(idx, idx - 1);
                        if self.player.index == idx {
                            self.player.index = idx - 1;
                        } else if self.player.index == idx - 1 {
                            self.player.index = idx;
                        }
                        self.player.persist();
                        self.rows = self.player.queue.iter().cloned().map(RowItem::Track).collect();
                        self.table_state.select(Some(idx - 1));
                    }
                }
            }
            KeyCode::Char('d') if !mods.contains(KeyModifiers::CONTROL) => {
                if self.view == "queue" {
                    if let Some(idx) = self.table_state.selected() {
                        if idx < self.player.queue.len() {
                            let removed = self.player.queue.remove(idx);
                            if idx < self.player.index {
                                self.player.index = self.player.index.saturating_sub(1);
                            } else if self.player.index >= self.player.queue.len() && !self.player.queue.is_empty() {
                                self.player.index = self.player.queue.len() - 1;
                            }
                            self.player.persist();
                            self.rows = self.player.queue.iter().cloned().map(RowItem::Track).collect();
                            let next_sel = idx.min(self.rows.len().saturating_sub(1));
                            self.table_state.select(if self.rows.is_empty() { None } else { Some(next_sel) });
                            self.status_msg = format!("Removed from queue: {}", removed.title);
                        }
                    }
                } else if let Some(idx) = self.table_state.selected() {
                    if let Some(RowItem::Track(t)) = self.rows.get(idx).cloned() {
                        let api = self.api.clone();
                        let dir = self.cfg.local_music_dir.clone();
                        let tx = self.tx.clone();
                        self.status_msg = format!("Downloading: {}…", t.title);
                        std::thread::spawn(move || match api.download_track(&t, &dir) {
                            Ok(msg) => {
                                let _ = tx.send(BgMsg::Status(msg));
                            }
                            Err(e) => {
                                let _ = tx.send(BgMsg::Status(format!("Download failed: {e}")));
                            }
                        });
                    }
                }
            }
            KeyCode::Char('c') if !mods.contains(KeyModifiers::CONTROL) => {
                if self.clip_on {
                    self.clip_on = false;
                    self.stop_clip_stream();
                    self.clip_frame = None;
                    self.clip_stream_url.clear();
                    self.status_msg = "Clip off".to_string();
                } else {
                    self.clip_on = true;
                    self.nav_state.select(Some(5));
                    self.view = "queue".to_string();
                    self.render_queue();
                    self.start_clip_for_current();
                }
            }
            KeyCode::Char('C') => {
                if let Some(track) = self.player.current_track().cloned() {
                    let q = format!("{} {}", track.artists, track.title);
                    let th = track.trackhash.clone();
                    let tx = self.tx.clone();
                    self.status_msg = "Searching clips…".to_string();
                    std::thread::spawn(move || {
                        let results = clips::search(&q, 8);
                        let _ = tx.send(BgMsg::ClipResults { trackhash: th, query: q, results });
                    });
                } else {
                    self.status_msg = "Nothing playing".to_string();
                }
            }
            KeyCode::Char('U') => {
                if let Some(track) = self.player.current_track().cloned() {
                    let cur_url = clips::get_cached(&track.trackhash).map(|e| e.url).unwrap_or_default();
                    self.clip_url_modal = Some((track.trackhash, cur_url));
                } else {
                    self.status_msg = "Nothing playing".to_string();
                }
            }
            KeyCode::Char('L') => {
                self.login_modal = Some((
                    self.cfg.server_url.clone(),
                    self.cfg.username.clone(),
                    String::new(),
                    if self.cfg.server_url.is_empty() { 0 } else { 1 },
                ));
            }
            KeyCode::Char('O') => {
                self.settings_modal = Some((0, false, String::new()));
            }
            KeyCode::Char('P') => {
                let sub_cfg = self.cfg.subsonic.clone().or_else(|| self.cfg.navidrome.clone());
                if let Some(sc) = sub_cfg.and_then(|c| subsonic::SubsonicClient::from_cfg(&c)) {
                    let q = self.player.queue.clone();
                    let idx = self.player.index;
                    let pos = self.player.position;
                    let tx = self.tx.clone();
                    self.status_msg = "Pushing queue to Navidrome…".to_string();
                    std::thread::spawn(move || match sc.push_queue(&q, idx, pos) {
                        Ok(msg) => { let _ = tx.send(BgMsg::Status(msg)); }
                        Err(e) => { let _ = tx.send(BgMsg::Status(e)); }
                    });
                } else {
                    self.status_msg = "No navidrome/subsonic URL in config.json".to_string();
                }
            }
            KeyCode::Char('p') if mods.contains(KeyModifiers::CONTROL) => {
                let sub_cfg = self.cfg.subsonic.clone().or_else(|| self.cfg.navidrome.clone());
                if let Some(sc) = sub_cfg.and_then(|c| subsonic::SubsonicClient::from_cfg(&c)) {
                    let tx = self.tx.clone();
                    self.status_msg = "Pulling queue from Navidrome…".to_string();
                    std::thread::spawn(move || match sc.pull_queue() {
                        Ok((tracks, index, pos)) => {
                            let _ = tx.send(BgMsg::PulledQueue { tracks, index, pos });
                        }
                        Err(e) => { let _ = tx.send(BgMsg::Status(e)); }
                    });
                } else {
                    self.status_msg = "No navidrome/subsonic URL in config.json".to_string();
                }
            }
            KeyCode::Char('b') if !mods.contains(KeyModifiers::CONTROL) => {
                let target = self
                    .table_state
                    .selected()
                    .and_then(|i| match self.rows.get(i) {
                        Some(RowItem::Track(t)) => Some(t.clone()),
                        _ => None,
                    })
                    .or_else(|| self.player.current_track().cloned());
                if let Some(t) = target {
                    if !t.albumhash.is_empty() {
                        let alb = Album {
                            albumhash: t.albumhash.clone(),
                            title: if t.album.is_empty() { "Album".to_string() } else { t.album.clone() },
                            artists: t.artists.clone(),
                            image: t.image.clone(),
                            date: t.date,
                            ..Default::default()
                        };
                        let tx = self.tx.clone();
                        let api = self.api.clone();
                        let hash = alb.albumhash.clone();
                        self.status_msg = format!("Loading {}…", alb.title);
                        std::thread::spawn(move || {
                            if let Ok(tracks) = api.get_album_tracks(&hash) {
                                let _ = tx.send(BgMsg::AlbumTracks { album: alb, tracks });
                            }
                        });
                    }
                }
            }
            KeyCode::Char('R') => {
                let target = self
                    .table_state
                    .selected()
                    .and_then(|i| match self.rows.get(i) {
                        Some(RowItem::Track(t)) => Some(t.clone()),
                        _ => None,
                    })
                    .or_else(|| self.player.current_track().cloned());
                if let Some(t) = target {
                    if !t.artisthash.is_empty() && self.online {
                        let ah = t.artisthash.clone();
                        let api = self.api.clone();
                        let tx = self.tx.clone();
                        self.status_msg = format!("Loading {}…", t.artists);
                        std::thread::spawn(move || {
                            if let Ok(page) = api.get_artist_page(&ah) {
                                let _ = tx.send(BgMsg::ArtistPage(page));
                            }
                        });
                    } else if !t.artists.is_empty() {
                        self.run_search(&t.artists);
                    }
                }
            }
            KeyCode::Char('f') => {
                if let Some(idx) = self.table_state.selected() {
                    if let Some(RowItem::Track(t)) = self.rows.get(idx) {
                        let hash = t.trackhash.clone();
                        let fav = t.is_favorite;
                        let api = self.api.clone();
                        let tx = self.tx.clone();
                        std::thread::spawn(move || {
                            if let Ok(new_fav) = api.toggle_favorite(&hash, fav) {
                                let _ = tx.send(BgMsg::FavToggled { trackhash: hash, is_fav: new_fav });
                            }
                        });
                    }
                }
            }
            KeyCode::Char('a') => {
                if let Some(idx) = self.table_state.selected() {
                    if let Some(RowItem::Track(t)) = self.rows.get(idx).cloned() {
                        self.status_msg = format!("Queued: {}", t.title);
                        self.player.enqueue(t);
                    }
                }
            }
            KeyCode::Char('/') => {
                self.search_active = true;
                self.search_input.clear();
                self.search_scope_local = matches!(
                    self.view.as_str(),
                    "favorites" | "playlist_detail" | "album_detail" | "search_local"
                );
            }
            KeyCode::Char('1') => {
                self.nav_state.select(Some(0));
                self.spawn_load_view("home");
            }
            KeyCode::Char('2') => {
                self.nav_state.select(Some(1));
                self.spawn_load_view("favorites");
            }
            KeyCode::Char('3') => {
                self.nav_state.select(Some(2));
                self.spawn_load_view("albums");
            }
            KeyCode::Char('4') => {
                self.nav_state.select(Some(3));
                self.spawn_load_view("artists");
            }
            KeyCode::Char('5') => {
                self.nav_state.select(Some(4));
                self.spawn_load_view("playlists");
            }
            KeyCode::Char('6') => {
                self.nav_state.select(Some(5));
                self.spawn_load_view("queue");
            }
            _ => {}
        }
    }

    fn draw(&mut self, frame: &mut Frame) {
        let area = frame.area();
        // Transparent background: Color::Reset lets kitty transparency + wallpaper blur shine through!
        let tiny = area.width < 30 || area.height < 12;
        let narrow = area.width < 64;

        let outer = if tiny {
            let p_h = if area.height >= 5 { 1 } else { 0 };
            Layout::default()
                .direction(Direction::Vertical)
                .constraints([Constraint::Min(1), Constraint::Length(p_h)])
                .split(area)
        } else {
            Layout::default()
                .direction(Direction::Vertical)
                .constraints([Constraint::Min(3), Constraint::Length(4)])
                .split(area)
        };

        let main_area = outer[0];
        let player_area = outer[1];

        if self.clip_fullscreen {
            self.draw_fullscreen_clip(frame, main_area);
        } else {
            let show_sidebar = !tiny && area.width >= 40;
            let content_area = if show_sidebar {
                let side_w = if narrow { 15 } else { 19 };
                let cols = Layout::default()
                    .direction(Direction::Horizontal)
                    .constraints([Constraint::Length(side_w), Constraint::Min(1)])
                    .split(main_area);
                self.draw_sidebar(frame, cols[0]);
                cols[1]
            } else {
                main_area
            };
            self.draw_main(frame, content_area, tiny, narrow);
        }
        if player_area.height > 0 {
            self.draw_player(frame, player_area, tiny, narrow);
        }

        if let Some((ref ltitle, synced, ref lines, scroll)) = self.lyrics_modal {
            self.draw_lyrics_modal(frame, main_area, ltitle, synced, lines, scroll);
        }
        if let Some((_, ref query, ref results, sel)) = self.clip_picker_modal {
            self.draw_clip_picker_modal(frame, area, query, results, sel);
        }
        if let Some((_, ref url_buf)) = self.clip_url_modal {
            self.draw_clip_url_modal(frame, area, url_buf);
        }
        if let Some((ref srv, ref user, ref pass, field)) = self.login_modal {
            self.draw_login_modal(frame, area, srv, user, pass, field);
        }
        if let Some((row, editing, ref buf)) = self.settings_modal {
            self.draw_settings_modal(frame, area, row, editing, buf);
        }
        if let Some(sel) = self.sort_modal {
            self.draw_sort_modal(frame, area, sel);
        }
        if let Some((ref track, sel, creating, ref new_name)) = self.playlist_modal {
            self.draw_playlist_modal(frame, area, track, sel, creating, new_name);
        }
        if self.help_modal {
            self.draw_help_modal(frame, area);
        }
        if self.pop_modal.is_some() {
            self.draw_pop_modal(frame, area);
        }
    }

    fn draw_sidebar(&mut self, frame: &mut Frame, area: Rect) {
        let block = Block::default()
            .borders(Borders::RIGHT)
            .border_style(Style::default().fg(self.theme.border));
        let inner = block.inner(area);
        frame.render_widget(block, area);

        let chunks = Layout::default()
            .direction(Direction::Vertical)
            .constraints([Constraint::Length(1), Constraint::Min(1), Constraint::Length(2)])
            .split(inner);

        let items: Vec<ListItem> = NAV_ITEMS
            .iter()
            .map(|(_, lbl)| {
                ListItem::new(format!(" {lbl}")).style(Style::default().fg(self.theme.muted))
            })
            .collect();
        let hl_style = if self.focus_sidebar {
            Style::default().bg(self.theme.sel).fg(self.theme.fg_bright).add_modifier(Modifier::BOLD)
        } else {
            Style::default().bg(self.theme.subtle_sel).fg(self.theme.fg).add_modifier(Modifier::BOLD)
        };
        let list = List::new(items).highlight_style(hl_style);
        frame.render_stateful_widget(list, chunks[1], &mut self.nav_state);

        let dot_color = if self.online { self.theme.green } else { self.theme.yellow };
        let host_raw = self
            .cfg
            .server_url
            .replace("http://", "")
            .replace("https://", "");
        let max_w = chunks[2].width.saturating_sub(2) as usize;
        let host = if host_raw.len() > max_w && max_w > 1 {
            format!("{}…", &host_raw[..max_w - 1])
        } else {
            host_raw
        };
        let badge = Paragraph::new(vec![
            Line::from(vec![
                Span::styled(" ● ", Style::default().fg(dot_color)),
                Span::styled(&self.status_user, Style::default().fg(self.theme.fg)),
            ]),
            Line::from(Span::styled(format!(" {host}"), Style::default().fg(self.theme.dim))),
        ]);
        frame.render_widget(badge, chunks[2]);
    }

    fn draw_main(&mut self, frame: &mut Frame, area: Rect, tiny: bool, narrow: bool) {
        let chunks = if tiny {
            Layout::default()
                .direction(Direction::Vertical)
                .constraints([Constraint::Min(1)])
                .split(area)
        } else {
            Layout::default()
                .direction(Direction::Vertical)
                .constraints([
                    Constraint::Length(3),
                    Constraint::Min(1),
                    Constraint::Length(1),
                ])
                .split(area)
        };

        let body_area = if tiny {
            chunks[0]
        } else {
            let top_block = Block::default()
                .borders(Borders::BOTTOM)
                .border_style(Style::default().fg(self.theme.border));
            let top_inner = top_block.inner(chunks[0]);
            frame.render_widget(top_block, chunks[0]);

            if !narrow && top_inner.width > 40 && self.view != "queue" {
                let badge_text = format!(" ⇅ {} ", sort_label(self.current_sort_mode()));
                let badge_w = (badge_text.chars().count() as u16).min(24);
                let hcols = Layout::default()
                    .direction(Direction::Horizontal)
                    .constraints([Constraint::Min(1), Constraint::Length(badge_w + 1)])
                    .split(top_inner);
                let line_y = hcols[0].y + 1.min(hcols[0].height.saturating_sub(1));
                let title = Paragraph::new(Line::from(Span::styled(
                    format!("  {}", self.title),
                    Style::default().fg(self.theme.fg_bright).add_modifier(Modifier::BOLD),
                )));
                frame.render_widget(title, Rect::new(hcols[0].x, line_y, hcols[0].width, 1));
                let badge = Paragraph::new(Line::from(Span::styled(
                    badge_text,
                    Style::default()
                        .fg(self.theme.accent)
                        .bg(self.theme.subtle_sel),
                )))
                .alignment(Alignment::Right);
                frame.render_widget(badge, Rect::new(hcols[1].x, line_y, badge_w, 1));
            } else {
                let line_y = top_inner.y + 1.min(top_inner.height.saturating_sub(1));
                let title = Paragraph::new(Line::from(Span::styled(
                    format!("  {}", self.title),
                    Style::default().fg(self.theme.fg_bright).add_modifier(Modifier::BOLD),
                )));
                frame.render_widget(title, Rect::new(top_inner.x, line_y, top_inner.width, 1));
            }
            chunks[1]
        };

        // Album grid view (Navidrome style!) with inline cover art
        if self.in_album_grid() && !tiny && body_area.width >= 26 {
            self.draw_album_grid(frame, body_area);
            if !tiny {
                let status_text = if self.search_active {
                    let scope = if self.search_scope_local { "This list" } else { "Everywhere" };
                    let lyr = if self.search_lyrics { "ON" } else { "off" };
                    format!(" /{}   [Tab] {scope}   [^l] Lyrics: {lyr}", self.search_input)
                } else {
                    format!("  {} albums  •  hjkl: Move  Enter: Open  v: List view", self.rows.len())
                };
                frame.render_widget(Paragraph::new(status_text).style(Style::default().fg(self.theme.dim)), chunks[2]);
            }
            return;
        }

        // In Album detail view on non-tiny panes, show a compact hero header with cover art
        let body_area = if self.view == "album_detail" && !tiny && body_area.height >= 12 {
            if let Some(alb) = self.current_album_meta.clone() {
                let hero_h = 6u16;
                let parts = Layout::default()
                    .direction(Direction::Vertical)
                    .constraints([Constraint::Length(hero_h), Constraint::Min(1)])
                    .split(body_area);
                let hero_cols = Layout::default()
                    .direction(Direction::Horizontal)
                    .constraints([Constraint::Length(14), Constraint::Min(1)])
                    .split(parts[0]);
                let art_rect = Rect::new(
                    hero_cols[0].x + 1,
                    hero_cols[0].y,
                    hero_cols[0].width.saturating_sub(2),
                    hero_cols[0].height.saturating_sub(1),
                );
                if let Some(proto) = self.cover_cache.get_mut(&alb.albumhash) {
                    frame.render_stateful_widget(StatefulImage::default(), art_rect, proto);
                } else {
                    frame.render_widget(
                        Paragraph::new("\n󰀥")
                            .alignment(Alignment::Center)
                            .style(Style::default().fg(self.theme.accent)),
                        art_rect,
                    );
                }
                let trk_cnt = self.rows.iter().filter(|r| matches!(r, RowItem::Track(_))).count();
                let total_dur: f64 = self
                    .rows
                    .iter()
                    .filter_map(|r| if let RowItem::Track(t) = r { Some(t.duration) } else { None })
                    .sum();
                let year_s = if alb.date > 1000 {
                    format!(" · {}", alb.date)
                } else {
                    String::new()
                };
                let info = Paragraph::new(vec![
                    Line::from(Span::styled(
                        alb.title,
                        Style::default().fg(self.theme.fg_bright).add_modifier(Modifier::BOLD),
                    )),
                    Line::from(Span::styled(alb.artists, Style::default().fg(self.theme.accent))),
                    Line::from(Span::styled(
                        format!("{trk_cnt} tracks · {}{year_s}", fmt_time(total_dur)),
                        Style::default().fg(self.theme.muted),
                    )),
                    Line::from(Span::styled(
                        "Enter: Play · A: Add to playlist · Backspace/^o: Back",
                        Style::default().fg(self.theme.dim),
                    )),
                ]);
                frame.render_widget(info, hero_cols[1]);
                parts[1]
            } else {
                body_area
            }
        } else if self.view == "artist_detail" && !tiny && body_area.height >= 12 {
            if let Some(page) = self.artist_page.clone() {
                let hero_h = 6u16;
                let parts = Layout::default()
                    .direction(Direction::Vertical)
                    .constraints([Constraint::Length(hero_h), Constraint::Min(1)])
                    .split(body_area);
                let hero_cols = Layout::default()
                    .direction(Direction::Horizontal)
                    .constraints([Constraint::Length(14), Constraint::Min(1)])
                    .split(parts[0]);
                let art_rect = Rect::new(
                    hero_cols[0].x + 1,
                    hero_cols[0].y,
                    hero_cols[0].width.saturating_sub(2),
                    hero_cols[0].height.saturating_sub(1),
                );
                let artist_key = format!("artist:{}", page.artist.artisthash);
                let alb_key = page
                    .albums
                    .first()
                    .map(|a| a.albumhash.clone())
                    .filter(|k| !k.is_empty())
                    .unwrap_or_default();
                let cover_key = if self.cover_cache.contains_key(&artist_key) {
                    artist_key
                } else {
                    alb_key
                };
                if let Some(proto) = self.cover_cache.get_mut(&cover_key) {
                    let img_w = StatefulImage::default();
                    frame.render_stateful_widget(img_w, art_rect, proto);
                } else {
                    let placeholder = Paragraph::new("󰠃")
                        .alignment(Alignment::Center)
                        .style(Style::default().fg(self.theme.accent));
                    frame.render_widget(placeholder, art_rect);
                }
                let tab_names = ["Songs", "Albums", "Singles & EPs"];
                let mut tab_spans: Vec<Span> = Vec::new();
                for (ti, name) in tab_names.iter().enumerate() {
                    if ti > 0 {
                        tab_spans.push(Span::raw("  "));
                    }
                    if ti == self.artist_tab % 3 {
                        tab_spans.push(Span::styled(
                            format!(" {name} "),
                            Style::default()
                                .fg(self.theme.fg_bright)
                                .bg(self.theme.subtle_sel)
                                .add_modifier(Modifier::BOLD),
                        ));
                    } else {
                        tab_spans.push(Span::styled(
                            format!(" {name} "),
                            Style::default().fg(self.theme.dim),
                        ));
                    }
                }
                let info = Paragraph::new(vec![
                    Line::from(Span::styled(
                        "ARTIST",
                        Style::default().fg(self.theme.accent).add_modifier(Modifier::BOLD),
                    )),
                    Line::from(Span::styled(
                        page.artist.name.clone(),
                        Style::default().fg(self.theme.fg_bright).add_modifier(Modifier::BOLD),
                    )),
                    Line::from(Span::styled(
                        format!(
                            "{} songs · {} albums · {} singles",
                            page.tracks.len(),
                            page.albums.len(),
                            page.singles.len()
                        ),
                        Style::default().fg(self.theme.muted),
                    )),
                    Line::from(tab_spans),
                    Line::from(Span::styled(
                        "v: Switch tab · Enter: Play/Open · Backspace/^o: Back",
                        Style::default().fg(self.theme.dim),
                    )),
                ]);
                frame.render_widget(info, hero_cols[1]);
                parts[1]
            } else {
                body_area
            }
        } else if self.view == "search" && !tiny && body_area.height >= 12 {
            let best = self.rows.iter().find(|r| !matches!(r, RowItem::Back)).cloned();
            if let Some(best_item) = best {
                let hero_h = 5u16;
                let parts = Layout::default()
                    .direction(Direction::Vertical)
                    .constraints([Constraint::Length(hero_h), Constraint::Min(1)])
                    .split(body_area);
                let (badge, name, sub, cover_key) = match best_item {
                    RowItem::Artist(a) => (
                        "BEST RESULT · ARTIST",
                        a.name,
                        if a.trackcount > 0 || a.albumcount > 0 {
                            format!("{} songs · {} albums", a.trackcount, a.albumcount)
                        } else {
                            "Artist".to_string()
                        },
                        format!("artist:{}", a.artisthash),
                    ),
                    RowItem::Album(a) => (
                        "BEST RESULT · ALBUM",
                        a.title,
                        if a.trackcount > 0 {
                            format!("{} · {} tracks", a.artists, a.trackcount)
                        } else {
                            a.artists
                        },
                        a.albumhash,
                    ),
                    RowItem::Track(t) => (
                        "BEST RESULT · TRACK",
                        t.title,
                        format!("{} · {}", t.artists, t.album),
                        t.trackhash,
                    ),
                    RowItem::Playlist(p) => (
                        "BEST RESULT · PLAYLIST",
                        p.name,
                        format!("{} tracks", p.count),
                        String::new(),
                    ),
                    RowItem::Back => unreachable!(),
                };
                let best_focused = !self.focus_sidebar
                    && self
                        .table_state
                        .selected()
                        .and_then(|idx| self.rows.get(idx))
                        .map(|r| !matches!(r, RowItem::Back))
                        .unwrap_or(false)
                    && self.table_state.selected() == Some(1);
                let border_color = if best_focused {
                    self.theme.accent
                } else {
                    self.theme.border
                };
                let mut card = Block::default()
                    .borders(Borders::ALL)
                    .border_type(if best_focused { BorderType::Thick } else { BorderType::Rounded })
                    .border_style(Style::default().fg(border_color));
                if best_focused {
                    card = card.style(Style::default().bg(self.theme.subtle_sel));
                }
                let inner = card.inner(parts[0]);
                frame.render_widget(card, parts[0]);
                let cols = Layout::default()
                    .direction(Direction::Horizontal)
                    .constraints([Constraint::Length(8), Constraint::Min(1)])
                    .split(inner);
                if let Some(proto) = self.cover_cache.get_mut(&cover_key) {
                    let img_w = StatefulImage::default();
                    frame.render_stateful_widget(img_w, cols[0], proto);
                } else {
                    let glyph = if badge.contains("ARTIST") {
                        "󰠃"
                    } else if badge.contains("ALBUM") {
                        "󰀥"
                    } else {
                        "󰎈"
                    };
                    frame.render_widget(
                        Paragraph::new(glyph)
                            .alignment(Alignment::Center)
                            .style(Style::default().fg(self.theme.accent)),
                        cols[0],
                    );
                }
                let info = Paragraph::new(vec![
                    Line::from(Span::styled(
                        badge,
                        Style::default().fg(self.theme.accent).add_modifier(Modifier::BOLD),
                    )),
                    Line::from(Span::styled(
                        name,
                        Style::default().fg(self.theme.fg_bright).add_modifier(Modifier::BOLD),
                    )),
                    Line::from(Span::styled(sub, Style::default().fg(self.theme.muted))),
                ]);
                frame.render_widget(info, cols[1]);
                parts[1]
            } else {
                body_area
            }
        } else {
            body_area
        };

        // In Queue view, ALWAYS show album art (side-by-side on wide, stacked on narrow!)
        let table_area = if self.view == "queue" && !tiny {
            if body_area.width >= 60 {
                let split = Layout::default()
                    .direction(Direction::Horizontal)
                    .constraints([Constraint::Percentage(40), Constraint::Percentage(60)])
                    .split(body_area);
                self.draw_now_playing_panel(frame, split[0]);
                split[1]
            } else if body_area.height >= 12 {
                let split = Layout::default()
                    .direction(Direction::Vertical)
                    .constraints([Constraint::Percentage(55), Constraint::Percentage(45)])
                    .split(body_area);
                self.draw_now_playing_panel(frame, split[0]);
                split[1]
            } else {
                body_area
            }
        } else {
            body_area
        };

        let local_dir = self.cfg.local_music_dir.clone();
        let cur_hash = self
            .player
            .current_track()
            .map(|t| t.trackhash.clone())
            .unwrap_or_default();

        let has_back_row = matches!(self.rows.first(), Some(RowItem::Back));
        let show_views = !narrow
            && match self.cfg.views_column.as_str() {
                "off" => false,
                "always" => true,
                _ => {
                    self.view == "popular"
                        || matches!(self.current_sort_mode(), "popularity" | "popularity_asc")
                }
            };
        let table_rows: Vec<Row> = self
            .rows
            .iter()
            .enumerate()
            .map(|(i, item)| match item {
                RowItem::Back => {
                    let mut cells = vec![
                        Cell::from(".."),
                        Cell::from("↰ .. (Back)").style(Style::default().fg(self.theme.accent)),
                        Cell::from(""),
                        Cell::from(""),
                        Cell::from(""),
                    ];
                    if show_views {
                        cells.push(Cell::from(""));
                    }
                    Row::new(cells)
                }
                RowItem::Track(t) => {
                    let is_now = !cur_hash.is_empty() && t.trackhash == cur_hash;
                    let display_idx = if has_back_row { i } else { i + 1 };
                    let num = if is_now {
                        "▶".to_string()
                    } else {
                        display_idx.to_string()
                    };
                    let mut badges = String::new();
                    if t.is_favorite {
                        badges.push('♥');
                    }
                    if resolve_local_path(&t.filepath, &local_dir).is_some() {
                        badges.push('↓');
                    }
                    let title_style = if is_now {
                        Style::default().fg(self.theme.green).add_modifier(Modifier::BOLD)
                    } else {
                        Style::default().fg(self.theme.fg)
                    };
                    if narrow {
                        Row::new(vec![
                            Cell::from(num).style(Style::default().fg(if is_now { self.theme.green } else { self.theme.dim })),
                            Cell::from(t.title.clone()).style(title_style),
                        ])
                    } else if show_views {
                        let score_str = self.pop_cell_text(&t.artists, &t.title);
                        Row::new(vec![
                            Cell::from(num).style(Style::default().fg(if is_now { self.theme.green } else { self.theme.dim })),
                            Cell::from(t.title.clone()).style(title_style),
                            Cell::from(t.artists.clone()).style(Style::default().fg(self.theme.muted)),
                            Cell::from(score_str).style(Style::default().fg(self.theme.accent)),
                            Cell::from(fmt_time(t.duration)).style(Style::default().fg(self.theme.dim)),
                            Cell::from(badges).style(Style::default().fg(if t.is_favorite { self.theme.pink } else { self.theme.dim })),
                        ])
                    } else {
                        Row::new(vec![
                            Cell::from(num).style(Style::default().fg(if is_now { self.theme.green } else { self.theme.dim })),
                            Cell::from(t.title.clone()).style(title_style),
                            Cell::from(t.artists.clone()).style(Style::default().fg(self.theme.muted)),
                            Cell::from(fmt_time(t.duration)).style(Style::default().fg(self.theme.dim)),
                            Cell::from(badges).style(Style::default().fg(if t.is_favorite { self.theme.pink } else { self.theme.dim })),
                        ])
                    }
                }
                RowItem::Album(a) => Row::new(vec![
                    Cell::from("󰀥").style(Style::default().fg(self.theme.accent)),
                    Cell::from(a.title.clone()).style(Style::default().fg(self.theme.fg)),
                    Cell::from(a.artists.clone()).style(Style::default().fg(self.theme.muted)),
                    Cell::from(if a.trackcount > 0 { format!("{} trk", a.trackcount) } else { String::new() }).style(Style::default().fg(self.theme.dim)),
                    Cell::from(""),
                ]),
                RowItem::Artist(a) => Row::new(vec![
                    Cell::from("󰠃").style(Style::default().fg(self.theme.accent)),
                    Cell::from(a.name.clone()).style(Style::default().fg(self.theme.fg)),
                    Cell::from(if a.trackcount > 0 || a.albumcount > 0 { format!("{} songs · {} alb", a.trackcount, a.albumcount) } else { "Artist".to_string() })
                        .style(Style::default().fg(self.theme.muted)),
                    Cell::from(""),
                    Cell::from(""),
                ]),
                RowItem::Playlist(p) => Row::new(vec![
                    Cell::from("󰲸").style(Style::default().fg(self.theme.accent)),
                    Cell::from(p.name.clone()).style(Style::default().fg(self.theme.fg)),
                    Cell::from(format!("{} tracks", p.count)).style(Style::default().fg(self.theme.muted)),
                    Cell::from(""),
                    Cell::from(""),
                ]),
            })
            .collect();

        let widths = if narrow {
            vec![Constraint::Length(3), Constraint::Min(1)]
        } else if show_views {
            vec![
                Constraint::Length(4),
                Constraint::Percentage(43),
                Constraint::Percentage(29),
                Constraint::Length(10),
                Constraint::Length(6),
                Constraint::Length(3),
            ]
        } else {
            vec![
                Constraint::Length(4),
                Constraint::Percentage(50),
                Constraint::Percentage(34),
                Constraint::Length(6),
                Constraint::Length(3),
            ]
        };

        let header = if narrow {
            Row::new(vec!["#", "Title"])
        } else if show_views {
            let pop_hdr = match self.pop_basis.as_str() {
                "youtube" => "Views",
                "deezer" => "Deezer",
                _ => "Score",
            };
            Row::new(vec!["#", "Title", "Artist", pop_hdr, "Time", "♥"])
        } else {
            Row::new(vec!["#", "Title", "Artist", "Time", "♥"])
        }
        .style(Style::default().fg(self.theme.accent).add_modifier(Modifier::BOLD));

        let hide_row_hl = self.view == "search"
            && !self.focus_sidebar
            && self.table_state.selected() == Some(1)
            && self.rows.get(1).map(|r| !matches!(r, RowItem::Back)).unwrap_or(false);
        let hl_style = if hide_row_hl {
            Style::default()
        } else {
            Style::default()
                .bg(if self.focus_sidebar { self.theme.subtle_sel } else { self.theme.sel })
                .fg(self.theme.fg_bright)
                .add_modifier(Modifier::BOLD)
        };
        let table = Table::new(table_rows, widths)
            .header(header)
            .row_highlight_style(hl_style)
            .column_spacing(1);
        frame.render_stateful_widget(table, table_area, &mut self.table_state);

        if !tiny {
            let status_text = if self.search_active {
                let scope = if self.search_scope_local { "This list" } else { "Everywhere" };
                let lyr = if self.search_lyrics { "ON" } else { "off" };
                format!(" /{}   [Tab] {scope}   [^l] Lyrics: {lyr}", self.search_input)
            } else if self.status_msg.starts_with("Sort: ") {
                format!("  {}", self.sort_status_text())
            } else {
                format!("  {}", self.status_msg)
            };
            let status_style = if self.search_active {
                Style::default().fg(self.theme.fg_bright).bg(self.theme.subtle_sel)
            } else {
                Style::default().fg(self.theme.dim)
            };
            frame.render_widget(Paragraph::new(status_text).style(status_style), chunks[2]);
        }
    }

    fn draw_album_grid(&mut self, frame: &mut Frame, area: Rect) {
        let usable_w = area.width.saturating_sub(2) as usize;
        let (cols, card_w) = if usable_w < 26 {
            (1usize, usable_w.max(12) as u16)
        } else if usable_w < 42 {
            (2usize, ((usable_w - 1) / 2).min(20) as u16)
        } else if usable_w < 68 {
            (3usize, ((usable_w - 2) / 3).min(22) as u16)
        } else {
            let cols = (usable_w / 22).max(4);
            let card_w = ((usable_w.saturating_sub(cols - 1)) / cols).clamp(18, 28) as u16;
            (cols, card_w)
        };
        self.album_grid_cols = cols;
        // Aim to show at least 2 rows cleanly without wasting the bottom half.
        let max_cover_for_2_rows = (area.height / 2).saturating_sub(4);
        let ideal_cover_h = (card_w.saturating_sub(4)) / 2;
        let cover_h = ideal_cover_h.min(max_cover_for_2_rows).clamp(4, 8);
        let card_h = cover_h + 4; // border(2) + cover + title(1) + artist(1)
        let vis_rows = (area.height / card_h).max(1) as usize;
        let cur_row = self.album_grid_idx / cols;
        if cur_row < self.album_grid_scroll {
            self.album_grid_scroll = cur_row;
        } else if cur_row >= self.album_grid_scroll + vis_rows {
            self.album_grid_scroll = cur_row.saturating_sub(vis_rows.saturating_sub(1));
        }
        let start_row = self.album_grid_scroll;

        let albums: Vec<Album> = self
            .rows
            .iter()
            .filter_map(|r| if let RowItem::Album(a) = r { Some(a.clone()) } else { None })
            .collect();

        // Prefetch covers for visible cards
        let start_idx = start_row * cols;
        let end_idx = ((start_row + vis_rows + 1) * cols).min(albums.len());
        for alb in albums.iter().take(end_idx).skip(start_idx) {
            self.ensure_album_cover(alb);
        }

        for r in 0..vis_rows {
            let row_idx = start_row + r;
            let y = area.y + (r as u16) * card_h;
            if y + card_h > area.y + area.height {
                break;
            }
            for c in 0..cols {
                let idx = row_idx * cols + c;
                if idx >= albums.len() {
                    break;
                }
                let alb = &albums[idx];
                let x = area.x + 1 + (c as u16) * (card_w + 1);
                if x + card_w > area.x + area.width {
                    break;
                }
                let card = Rect::new(x, y, card_w, card_h);
                let selected = idx == self.album_grid_idx && !self.focus_sidebar;
                let border_color = if selected { self.theme.sel } else { self.theme.border };
                let block = Block::default()
                    .borders(Borders::ALL)
                    .border_type(BorderType::Rounded)
                    .border_style(Style::default().fg(border_color));
                let inner = block.inner(card);
                frame.render_widget(block, card);

                let parts = Layout::default()
                    .direction(Direction::Vertical)
                    .constraints([
                        Constraint::Length(cover_h),
                        Constraint::Length(1),
                        Constraint::Length(1),
                    ])
                    .split(inner);

                let art_area = Rect::new(
                    parts[0].x + 1,
                    parts[0].y,
                    parts[0].width.saturating_sub(2),
                    parts[0].height,
                );
                if let Some(proto) = self.cover_cache.get_mut(&alb.albumhash) {
                    frame.render_stateful_widget(StatefulImage::default(), art_area, proto);
                } else {
                    frame.render_widget(
                        Paragraph::new("\n󰀥")
                            .alignment(Alignment::Center)
                            .style(Style::default().fg(self.theme.accent)),
                        art_area,
                    );
                }
                let max_t = inner.width as usize;
                let title = trunc_str(&alb.title, max_t);
                let artist = trunc_str(&alb.artists, max_t);
                frame.render_widget(
                    Paragraph::new(title).style(
                        Style::default()
                            .fg(if selected { self.theme.fg_bright } else { self.theme.fg })
                            .add_modifier(Modifier::BOLD),
                    ),
                    parts[1],
                );
                frame.render_widget(
                    Paragraph::new(artist).style(Style::default().fg(self.theme.accent)),
                    parts[2],
                );
            }
        }
    }

    fn draw_now_playing_panel(&mut self, frame: &mut Frame, area: Rect) {
        let chunks = Layout::default()
            .direction(Direction::Vertical)
            .constraints([
                Constraint::Length(1),
                Constraint::Min(4),
                Constraint::Length(3),
            ])
            .split(area);

        let cur = self.player.current_track().cloned();
        if let Some(ref track) = cur {
            if !self.cover_cache.contains_key(&track.albumhash) {
                self.ensure_cover(track);
            }
            let max_w = chunks[1].width.saturating_sub(2);
            let box_w = if self.clip_on && self.clip_frame.is_some() {
                ((chunks[1].height as f32 * 2.0 * 16.0 / 9.0) as u16).min(max_w)
            } else {
                (chunks[1].height * 2).min(max_w).min(44)
            };
            let box_h = if self.clip_on && self.clip_frame.is_some() {
                ((box_w as f32 * 9.0 / 16.0 / 2.0) as u16).max(3).min(chunks[1].height)
            } else {
                (box_w / 2).max(3).min(chunks[1].height)
            };
            let art_area = Rect::new(
                chunks[1].x + (chunks[1].width.saturating_sub(box_w)) / 2,
                chunks[1].y + (chunks[1].height.saturating_sub(box_h)) / 2,
                box_w,
                box_h,
            );
            if self.clip_on {
                if let Some(proto) = self.clip_frame.as_mut() {
                    let img = StatefulImage::default();
                    frame.render_stateful_widget(img, art_area, proto);
                } else if let Some(proto) = self.cover_cache.get_mut(&track.albumhash) {
                    let img = StatefulImage::default();
                    frame.render_stateful_widget(img, art_area, proto);
                } else {
                    let placeholder = Paragraph::new("\n\nLoading clip…")
                        .alignment(Alignment::Center)
                        .style(Style::default().fg(self.theme.accent));
                    frame.render_widget(placeholder, art_area);
                }
            } else if let Some(proto) = self.cover_cache.get_mut(&track.albumhash) {
                let img = StatefulImage::default();
                frame.render_stateful_widget(img, art_area, proto);
            } else {
                let placeholder = Paragraph::new("\n\n󰀥")
                    .alignment(Alignment::Center)
                    .style(Style::default().fg(self.theme.accent));
                frame.render_widget(placeholder, art_area);
            }
            let fav = if track.is_favorite { " ♥" } else { "" };
            let meta = Paragraph::new(vec![
                Line::from(vec![
                    Span::styled("▶ ", Style::default().fg(self.theme.green)),
                    Span::styled(&track.title, Style::default().fg(self.theme.fg_bright).add_modifier(Modifier::BOLD)),
                    Span::styled(fav, Style::default().fg(self.theme.pink)),
                ]),
                Line::from(Span::styled(&track.artists, Style::default().fg(self.theme.accent))),
            ])
            .alignment(Alignment::Center);
            frame.render_widget(meta, chunks[2]);
        } else {
            let empty = Paragraph::new("\nNothing playing")
                .alignment(Alignment::Center)
                .style(Style::default().fg(self.theme.dim));
            frame.render_widget(empty, chunks[1]);
        }
    }

    fn draw_player(&self, frame: &mut Frame, area: Rect, tiny: bool, narrow: bool) {
        let (icon, icon_color) = if self.player.playing && !self.player.paused {
            ("▶", self.theme.green)
        } else if self.player.current_track().is_some() {
            ("⏸", self.theme.yellow)
        } else {
            ("■", self.theme.dim)
        };
        let (title, artist) = match self.player.current_track() {
            Some(t) => (t.title.as_str(), t.artists.as_str()),
            None => ("Nothing playing", ""),
        };

        if tiny {
            let line = Line::from(vec![
                Span::styled(format!("{icon} "), Style::default().fg(icon_color)),
                Span::styled(title, Style::default().fg(self.theme.fg_bright)),
            ]);
            frame.render_widget(Paragraph::new(line), area);
            return;
        }

        let block = Block::default()
            .borders(Borders::TOP)
            .border_style(Style::default().fg(self.theme.border));
        let inner = block.inner(area);
        frame.render_widget(block, area);

        let cols = if narrow {
            Layout::default()
                .direction(Direction::Horizontal)
                .constraints([Constraint::Min(1), Constraint::Length(13)])
                .split(inner)
        } else {
            Layout::default()
                .direction(Direction::Horizontal)
                .constraints([
                    Constraint::Percentage(34),
                    Constraint::Percentage(40),
                    Constraint::Percentage(26),
                ])
                .split(inner)
        };

        let left = Paragraph::new(vec![
            Line::from(vec![
                Span::styled(format!("  {icon} "), Style::default().fg(icon_color)),
                Span::styled(title, Style::default().fg(self.theme.fg_bright).add_modifier(Modifier::BOLD)),
            ]),
            Line::from(Span::styled(format!("    {artist}"), Style::default().fg(self.theme.muted))),
        ]);
        if !narrow {
            frame.render_widget(left, cols[0]);
        }

        if narrow {
            let rows = Layout::default()
                .direction(Direction::Vertical)
                .constraints([Constraint::Length(2), Constraint::Length(1)])
                .split(inner);
            let top_cols = Layout::default()
                .direction(Direction::Horizontal)
                .constraints([Constraint::Min(1), Constraint::Length(12)])
                .split(rows[0]);
            let left = Paragraph::new(vec![
                Line::from(vec![
                    Span::styled(format!(" {icon} "), Style::default().fg(icon_color)),
                    Span::styled(title, Style::default().fg(self.theme.fg_bright).add_modifier(Modifier::BOLD)),
                ]),
                Line::from(Span::styled(format!("   {artist}"), Style::default().fg(self.theme.muted))),
            ]);
            frame.render_widget(left, top_cols[0]);
            let shf_color = if self.player.shuffle { self.theme.accent } else { self.theme.dim };
            let (rpt_icon, rpt_color) = match self.player.repeat.as_str() {
                "all" => ("󰑖 ", self.theme.accent),
                "one" => ("󰑘 ", self.theme.accent),
                _ => ("󰑖 ", self.theme.dim),
            };
            let vol = Paragraph::new(vec![
                Line::from(vec![
                    Span::styled("󰒟 ", Style::default().fg(shf_color)),
                    Span::styled(rpt_icon, Style::default().fg(rpt_color)),
                    Span::styled(format!("{}% ", self.player.volume), Style::default().fg(self.theme.fg)),
                ]),
                Line::from(Span::styled(format!("Q:{} ", self.player.queue.len()), Style::default().fg(self.theme.dim))),
            ])
            .alignment(Alignment::Right);
            frame.render_widget(vol, top_cols[1]);

            let dur = self.player.duration.max(1.0);
            let ratio = (self.player.position / dur).clamp(0.0, 1.0);
            let bar_w = rows[1].width.saturating_sub(15) as usize;
            let filled = (bar_w as f64 * ratio).round() as usize;
            let empty = bar_w.saturating_sub(filled);
            let progress = Paragraph::new(Line::from(vec![
                Span::styled(format!(" {} ", fmt_time(self.player.position)), Style::default().fg(self.theme.fg)),
                Span::styled("━".repeat(filled), Style::default().fg(self.theme.accent)),
                Span::styled("●", Style::default().fg(self.theme.fg_bright)),
                Span::styled("─".repeat(empty), Style::default().fg(self.theme.border)),
                Span::styled(format!(" {}", fmt_time(self.player.duration)), Style::default().fg(self.theme.muted)),
            ]));
            frame.render_widget(progress, rows[1]);
            return;
        }

        let dur = self.player.duration.max(1.0);
        let ratio = (self.player.position / dur).clamp(0.0, 1.0);
        let bar_w = cols[1].width.saturating_sub(14) as usize;
        let filled = (bar_w as f64 * ratio).round() as usize;
        let empty = bar_w.saturating_sub(filled);
        let progress = Paragraph::new(vec![
            Line::from(""),
            Line::from(vec![
                Span::styled(format!("{} ", fmt_time(self.player.position)), Style::default().fg(self.theme.fg)),
                Span::styled("━".repeat(filled), Style::default().fg(self.theme.accent)),
                Span::styled("●", Style::default().fg(self.theme.fg_bright)),
                Span::styled("─".repeat(empty), Style::default().fg(self.theme.border)),
                Span::styled(format!(" {}", fmt_time(self.player.duration)), Style::default().fg(self.theme.muted)),
            ]),
        ])
        .alignment(Alignment::Center);
        frame.render_widget(progress, cols[1]);

        let shf_color = if self.player.shuffle { self.theme.accent } else { self.theme.dim };
        let (rpt_icon, rpt_color) = match self.player.repeat.as_str() {
            "all" => ("󰑖", self.theme.accent),
            "one" => ("󰑘", self.theme.accent),
            _ => ("󰑖", self.theme.dim),
        };
        let sync_badge = match &self.sync_role {
            Some(sync::SyncRole::Follower(c))
                if c.connected.load(std::sync::atomic::Ordering::Relaxed) =>
            {
                "SYNC · ".to_string()
            }
            Some(sync::SyncRole::Host(h)) if h.follower_count() > 0 => {
                format!("HOST({}) · ", h.follower_count())
            }
            _ => String::new(),
        };
        let right = Paragraph::new(vec![
            Line::from(vec![
                Span::styled("󰒟 ", Style::default().fg(shf_color)),
                Span::styled(format!("{rpt_icon}  "), Style::default().fg(rpt_color)),
                Span::styled(format!("{}%  ", self.player.volume), Style::default().fg(self.theme.fg)),
            ]),
            Line::from(Span::styled(
                format!("{sync_badge}mpv · Q:{}  ", self.player.queue.len()),
                Style::default().fg(if sync_badge.is_empty() { self.theme.dim } else { self.theme.accent }),
            )),
        ])
        .alignment(Alignment::Right);
        frame.render_widget(right, cols[2]);
    }

    fn draw_lyrics_modal(
        &self,
        frame: &mut Frame,
        area: Rect,
        title: &str,
        synced: bool,
        lines: &[(u64, String)],
        scroll: u16,
    ) {
        let w = (area.width.saturating_sub(4)).clamp(36, 92).min(area.width);
        let h = (area.height.saturating_sub(2)).max(10).min(area.height);
        let popup = Rect::new(
            area.x + (area.width.saturating_sub(w)) / 2,
            area.y + (area.height.saturating_sub(h)) / 2,
            w,
            h,
        );
        frame.render_widget(Clear, popup);
        let pos_ms = (self.player.position * 1000.0).max(0.0) as u64;
        let active_idx = if synced {
            lines.iter().rposition(|(ts, _)| *ts <= pos_ms)
        } else {
            None
        };
        let inner_w = w.saturating_sub(8).max(1) as usize;
        let word_wrap_rows = |s: &str| -> u16 {
            let mut rows: u16 = 1;
            let mut col: usize = 0;
            for word in s.split_whitespace() {
                let wl = word.chars().count();
                if col == 0 {
                    if wl > inner_w {
                        rows = rows.saturating_add(((wl - 1) / inner_w) as u16);
                        col = wl % inner_w;
                        if col == 0 {
                            col = inner_w;
                        }
                    } else {
                        col = wl;
                    }
                } else if col + 1 + wl <= inner_w {
                    col += 1 + wl;
                } else {
                    rows = rows.saturating_add(1);
                    if wl > inner_w {
                        rows = rows.saturating_add(((wl - 1) / inner_w) as u16);
                        col = wl % inner_w;
                        if col == 0 {
                            col = inner_w;
                        }
                    } else {
                        col = wl;
                    }
                }
            }
            rows
        };
        let mut rendered_lines: Vec<Line> = Vec::with_capacity(lines.len() * 2);
        let mut visual_row: u16 = 0;
        let mut prev_visual_row: Option<u16> = None;
        let mut active_visual_row: Option<u16> = None;
        for (i, (_, text)) in lines.iter().enumerate() {
            if text.trim().is_empty() {
                rendered_lines.push(Line::from(""));
                visual_row = visual_row.saturating_add(1);
                continue;
            }
            let wrapped = word_wrap_rows(text);
            if let Some(ai) = active_idx {
                if i + 1 == ai {
                    prev_visual_row = Some(visual_row);
                }
                if i == ai {
                    active_visual_row = Some(visual_row);
                    rendered_lines.push(Line::from(Span::styled(
                        text.clone(),
                        Style::default()
                            .fg(self.theme.fg_bright)
                            .add_modifier(Modifier::BOLD),
                    )));
                } else if i + 1 == ai || i == ai + 1 {
                    rendered_lines.push(Line::from(Span::styled(
                        text.clone(),
                        Style::default().fg(self.theme.fg),
                    )));
                } else if i > ai {
                    rendered_lines.push(Line::from(Span::styled(
                        text.clone(),
                        Style::default().fg(self.theme.muted),
                    )));
                } else {
                    rendered_lines.push(Line::from(Span::styled(
                        text.clone(),
                        Style::default().fg(self.theme.dim),
                    )));
                }
            } else {
                rendered_lines.push(Line::from(Span::styled(
                    text.clone(),
                    Style::default().fg(self.theme.fg),
                )));
                rendered_lines.push(Line::from(""));
                visual_row = visual_row.saturating_add(1);
            }
            visual_row = visual_row.saturating_add(wrapped);
        }
        let eff_scroll = if let Some(pr) = prev_visual_row {
            pr
        } else if let Some(ar) = active_visual_row {
            ar
        } else {
            scroll
        };
        let p = Paragraph::new(rendered_lines)
            .alignment(Alignment::Center)
            .wrap(Wrap { trim: false })
            .scroll((eff_scroll, 0))
            .block(
                Block::default()
                    .title(Line::from(Span::styled(
                        format!(" 󰎈 {title} "),
                        Style::default()
                            .fg(self.theme.fg_bright)
                            .add_modifier(Modifier::BOLD),
                    )))
                    .title_bottom(
                        Line::from(Span::styled(
                            " Space: Play/Pause · j/k: scroll · Esc/q/^l: close ",
                            Style::default().fg(self.theme.dim),
                        ))
                        .alignment(Alignment::Center),
                    )
                    .padding(ratatui::widgets::Padding::new(3, 3, 1, 1))
                    .borders(Borders::ALL)
                    .border_type(BorderType::Rounded)
                    .border_style(Style::default().fg(self.theme.accent)),
            );
        frame.render_widget(p, popup);
    }

    fn draw_clip_picker_modal(
        &self,
        frame: &mut Frame,
        area: Rect,
        query: &str,
        results: &[clips::ClipResult],
        sel: usize,
    ) {
        let w = 68u16.min(area.width.saturating_sub(2));
        let h = (results.len() as u16 + 3).clamp(6, area.height.saturating_sub(2));
        let popup = Rect::new(
            area.x + (area.width.saturating_sub(w)) / 2,
            area.y + (area.height.saturating_sub(h)) / 2,
            w,
            h,
        );
        frame.render_widget(Clear, popup);
        let items: Vec<ListItem> = results
            .iter()
            .enumerate()
            .map(|(i, r)| {
                let txt = format!(" {} {}  [{}] {}", i + 1, trunc_str(&r.title, 38), trunc_str(&r.channel, 14), fmt_time(r.duration));
                ListItem::new(txt).style(Style::default().fg(self.theme.fg))
            })
            .collect();
        let mut st = ListState::default();
        st.select(Some(sel));
        let list = List::new(items)
            .highlight_style(Style::default().bg(self.theme.sel).fg(self.theme.fg_bright).add_modifier(Modifier::BOLD))
            .block(
                Block::default()
                    .title(format!(" Clip results for \"{}\" ", trunc_str(query, 28)))
                    .borders(Borders::ALL)
                    .border_type(BorderType::Rounded)
                    .border_style(Style::default().fg(self.theme.accent)),
            );
        frame.render_stateful_widget(list, popup, &mut st);
    }

    fn draw_clip_url_modal(&self, frame: &mut Frame, area: Rect, url_buf: &str) {
        let w = 62u16.min(area.width.saturating_sub(2));
        let h = 6u16.min(area.height.saturating_sub(2));
        let popup = Rect::new(
            area.x + (area.width.saturating_sub(w)) / 2,
            area.y + (area.height.saturating_sub(h)) / 2,
            w,
            h,
        );
        frame.render_widget(Clear, popup);
        let p = Paragraph::new(format!("\n > {url_buf}▌\n\n Enter: Use video   Esc: Cancel"))
            .style(Style::default().fg(self.theme.fg))
            .block(
                Block::default()
                    .title(" Paste YouTube URL ")
                    .borders(Borders::ALL)
                    .border_type(BorderType::Rounded)
                    .border_style(Style::default().fg(self.theme.accent)),
            );
        frame.render_widget(p, popup);
    }

    fn draw_login_modal(
        &self,
        frame: &mut Frame,
        area: Rect,
        srv: &str,
        user: &str,
        pass: &str,
        field: usize,
    ) {
        let w = 50u16.min(area.width.saturating_sub(2));
        let h = 11u16.min(area.height.saturating_sub(2));
        let popup = Rect::new(
            area.x + (area.width.saturating_sub(w)) / 2,
            area.y + (area.height.saturating_sub(h)) / 2,
            w,
            h,
        );
        frame.render_widget(Clear, popup);
        let masked: String = "*".repeat(pass.chars().count());
        let mark = |i: usize| if i == field { "▸" } else { " " };
        let text = format!(
            "\n {} Server:   {}{}\n {} Username: {}{}\n {} Password: {}{}\n\n Tab: Next field   Enter: Login   Esc: Cancel",
            mark(0), srv, if field == 0 { "▌" } else { "" },
            mark(1), user, if field == 1 { "▌" } else { "" },
            mark(2), masked, if field == 2 { "▌" } else { "" },
        );
        let p = Paragraph::new(text)
            .style(Style::default().fg(self.theme.fg))
            .block(
                Block::default()
                    .title(" Swing Music Login ")
                    .borders(Borders::ALL)
                    .border_type(BorderType::Rounded)
                    .border_style(Style::default().fg(self.theme.accent)),
            );
        frame.render_widget(p, popup);
    }

    fn draw_settings_modal(&self, frame: &mut Frame, area: Rect, row: usize, editing: bool, buf: &str) {
        let w = 58u16.min(area.width.saturating_sub(2));
        let h = 11u16.min(area.height.saturating_sub(2));
        let popup = Rect::new(
            area.x + (area.width.saturating_sub(w)) / 2,
            area.y + (area.height.saturating_sub(h)) / 2,
            w,
            h,
        );
        frame.render_widget(Clear, popup);
        let views_label = match self.cfg.views_column.as_str() {
            "off" => "Off",
            "always" => "Always on",
            _ => "Popularity sort only",
        };
        let rows_data = [
            ("Server URL", if editing && row == 0 { format!("{buf}▌") } else { self.cfg.server_url.clone() }),
            ("Local Music", if editing && row == 1 { format!("{buf}▌") } else { self.cfg.local_music_dir.clone() }),
            ("Quality", self.cfg.quality.clone()),
            ("Theme", self.theme.name.to_string()),
            ("Views col", views_label.to_string()),
        ];
        let items: Vec<ListItem> = rows_data
            .iter()
            .map(|(k, v)| ListItem::new(format!(" {k:<12}: {v}")).style(Style::default().fg(self.theme.fg)))
            .collect();
        let mut st = ListState::default();
        st.select(Some(row));
        let list = List::new(items)
            .highlight_style(Style::default().bg(self.theme.sel).fg(self.theme.fg_bright).add_modifier(Modifier::BOLD))
            .block(
                Block::default()
                    .title(" Settings (j/k, Enter, Esc/O) ")
                    .borders(Borders::ALL)
                    .border_type(BorderType::Rounded)
                    .border_style(Style::default().fg(self.theme.accent)),
            );
        frame.render_stateful_widget(list, popup, &mut st);
    }
}

fn trunc_str(s: &str, max_chars: usize) -> String {
    if max_chars <= 1 {
        return s.chars().take(1).collect();
    }
    let count = s.chars().count();
    if count <= max_chars {
        s.to_string()
    } else {
        let mut out: String = s.chars().take(max_chars - 1).collect();
        out.push('…');
        out
    }
}

fn fmt_time(secs: f64) -> String {
    let s = secs.max(0.0) as u64;
    format!("{:02}:{:02}", s / 60, s % 60)
}

fn sort_tracks(tracks: &mut [Track], mode: &str) {
    if matches!(mode, "default" | "popularity") {
        return;
    }
    let has_last_mod = tracks.iter().any(|t| t.last_mod > 0.0);
    match mode {
        "release_desc" => tracks.sort_by(|a, b| {
            let ha = a.date != 0;
            let hb = b.date != 0;
            hb.cmp(&ha)
                .then_with(|| b.date.cmp(&a.date))
                .then_with(|| a.title.to_lowercase().cmp(&b.title.to_lowercase()))
        }),
        "release_asc" => tracks.sort_by(|a, b| {
            let ha = a.date != 0;
            let hb = b.date != 0;
            hb.cmp(&ha)
                .then_with(|| a.date.cmp(&b.date))
                .then_with(|| a.title.to_lowercase().cmp(&b.title.to_lowercase()))
        }),
        "newest" => {
            if has_last_mod {
                tracks.sort_by(|a, b| {
                    b.last_mod
                        .total_cmp(&a.last_mod)
                        .then_with(|| a.title.to_lowercase().cmp(&b.title.to_lowercase()))
                });
            }
        }
        "oldest" => {
            if !has_last_mod {
                tracks.reverse();
            } else {
                tracks.sort_by(|a, b| {
                    a.last_mod
                        .total_cmp(&b.last_mod)
                        .then_with(|| a.title.to_lowercase().cmp(&b.title.to_lowercase()))
                });
            }
        }
        "title_asc" => tracks.sort_by(|a, b| a.title.to_lowercase().cmp(&b.title.to_lowercase())),
        "title_desc" => tracks.sort_by(|a, b| b.title.to_lowercase().cmp(&a.title.to_lowercase())),
        "artist_asc" => tracks.sort_by(|a, b| {
            a.artists
                .to_lowercase()
                .cmp(&b.artists.to_lowercase())
                .then_with(|| a.album.to_lowercase().cmp(&b.album.to_lowercase()))
                .then_with(|| a.track_num.cmp(&b.track_num))
        }),
        "artist_desc" => tracks.sort_by(|a, b| {
            b.artists
                .to_lowercase()
                .cmp(&a.artists.to_lowercase())
                .then_with(|| a.album.to_lowercase().cmp(&b.album.to_lowercase()))
                .then_with(|| a.track_num.cmp(&b.track_num))
        }),
        "artist_count_desc" | "artist_count_asc" => {
            let mut counts: HashMap<String, usize> = HashMap::new();
            for t in tracks.iter() {
                *counts.entry(t.artists.to_lowercase()).or_insert(0) += 1;
            }
            let desc = mode == "artist_count_desc";
            tracks.sort_by(|a, b| {
                let aa = a.artists.to_lowercase();
                let bb = b.artists.to_lowercase();
                let ca = counts.get(&aa).copied().unwrap_or(0);
                let cb = counts.get(&bb).copied().unwrap_or(0);
                let ord = if desc { cb.cmp(&ca) } else { ca.cmp(&cb) };
                ord.then_with(|| aa.cmp(&bb))
                    .then_with(|| a.album.to_lowercase().cmp(&b.album.to_lowercase()))
                    .then_with(|| a.track_num.cmp(&b.track_num))
            });
        }
        "album_asc" => tracks.sort_by(|a, b| {
            a.album
                .to_lowercase()
                .cmp(&b.album.to_lowercase())
                .then_with(|| a.disc.cmp(&b.disc))
                .then_with(|| a.track_num.cmp(&b.track_num))
                .then_with(|| a.title.to_lowercase().cmp(&b.title.to_lowercase()))
        }),
        "album_desc" => tracks.sort_by(|a, b| {
            b.album
                .to_lowercase()
                .cmp(&a.album.to_lowercase())
                .then_with(|| a.disc.cmp(&b.disc))
                .then_with(|| a.track_num.cmp(&b.track_num))
                .then_with(|| a.title.to_lowercase().cmp(&b.title.to_lowercase()))
        }),
        "duration_asc" => tracks.sort_by(|a, b| a.duration.total_cmp(&b.duration)),
        "duration_desc" => tracks.sort_by(|a, b| b.duration.total_cmp(&a.duration)),
        "track_num" => tracks.sort_by(|a, b| {
            let ha = a.track_num > 0;
            let hb = b.track_num > 0;
            hb.cmp(&ha)
                .then_with(|| a.track_num.cmp(&b.track_num))
                .then_with(|| a.title.to_lowercase().cmp(&b.title.to_lowercase()))
        }),
        "random" => {
            if tracks.len() > 1 {
                let mut seed = std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .map(|d| d.as_nanos() as u64)
                    .unwrap_or(0x9e37_79b9_7f4a_7c15);
                for i in (1..tracks.len()).rev() {
                    seed ^= seed >> 12;
                    seed ^= seed << 25;
                    seed ^= seed >> 27;
                    let r = seed.wrapping_mul(0x2545_f491_4f6c_dd1d);
                    let j = (r as usize) % (i + 1);
                    tracks.swap(i, j);
                }
            }
        }
        _ => {}
    }
}

fn main() -> io::Result<()> {
    let start_clip_fs = std::env::args().any(|a| a == "--clip" || a == "--fullscreen-clip");

    // Query terminal graphics protocol BEFORE entering alternate screen (Kitty/Sixel/Halfblocks)
    let picker = Picker::from_query_stdio().unwrap_or_else(|_| Picker::from_fontsize((8, 16)));

    enable_raw_mode()?;
    let mut stdout = io::stdout();
    execute!(stdout, EnterAlternateScreen)?;
    let backend = CrosstermBackend::new(stdout);
    let mut terminal = Terminal::new(backend)?;

    let mut app = App::new(picker);
    if start_clip_fs {
        app.clip_on = true;
        app.clip_fullscreen = true;
        app.status_msg = "Synced fullscreen clip mode (F to toggle)".to_string();
    }

    while !app.should_quit {
        app.handle_bg();
        app.poll_sync();
        if !app.is_follower() {
            app.poll_mpris();
            app.player.poll(&app.api);
            app.broadcast_sync();
        }
        if app.clip_on {
            let cur_hash = app
                .player
                .current_track()
                .map(|t| t.trackhash.as_str())
                .unwrap_or("");
            if !cur_hash.is_empty() && cur_hash != app.clip_trackhash {
                app.start_clip_for_current();
            }
        }
        if app.lyrics_modal.is_some() {
            let cur_hash = app
                .player
                .current_track()
                .map(|t| t.trackhash.as_str())
                .unwrap_or("");
            if !cur_hash.is_empty() && cur_hash != app.lyrics_trackhash {
                app.spawn_lyrics_fetch();
            }
        }
        app.sync_mpris();
        app.check_scrobble();
        // Watchdog: if the clip stream stalled or dropped after a few seconds, auto-reconnect at live position!
        if app.clip_on
            && !app.player.paused
            && !app.clip_stream_url.is_empty()
            && app.clip_last_frame.elapsed() >= Duration::from_millis(2500)
        {
            if app.clip_retries < 4 {
                app.clip_retries += 1;
                app.restart_clip_stream();
            } else {
                app.clip_retries = 0;
                app.clip_stream_url.clear();
                app.start_clip_for_current();
            }
        }
        if app.last_sync.elapsed() >= Duration::from_secs(60) {
            app.last_sync = Instant::now();
            app.spawn_auth_check();
        }
        terminal.draw(|f| app.draw(f))?;

        let poll_ms = if app.clip_on && !app.player.paused { 16 } else { 80 };
        if event::poll(Duration::from_millis(poll_ms))? {
            if let Event::Key(k) = event::read()? {
                if k.kind != KeyEventKind::Release {
                    app.handle_key(k.code, k.modifiers);
                }
            }
        }
    }

    app.stop_clip_stream();
    app.player.shutdown();
    disable_raw_mode()?;
    execute!(terminal.backend_mut(), LeaveAlternateScreen)?;
    terminal.show_cursor()?;
    Ok(())
}

impl App {
    fn rerank_search_rows(&mut self, query: &str) {
        if self.rows.len() <= 1 {
            self.reset_cursor();
            return;
        }
        let q = query.trim().to_lowercase();
        let pop = &self.pop_cache;
        let yt = &self.yt_popularity;
        let score_of = |artist: &str, title: &str| -> Option<f64> {
            let k = yt_cache_key(artist, title);
            if let Some(c) = pop.get(&k).and_then(|e| e.composite) {
                return Some(c);
            }
            yt.get(&k).map(|&v| popularity::normalize_youtube_views(v))
        };
        let mut items: Vec<RowItem> = self.rows.drain(1..).collect();

        let score_item = |r: &RowItem| -> i32 {
            let (name, type_bonus, yt_key, fav_bonus) = match r {
                RowItem::Artist(a) => (a.name.to_lowercase(), 30, String::new(), 0),
                RowItem::Album(a) => (
                    a.title.to_lowercase(),
                    20,
                    yt_cache_key(&a.artists, &a.title),
                    0,
                ),
                RowItem::Track(t) => (
                    t.title.to_lowercase(),
                    15,
                    yt_cache_key(&t.artists, &t.title),
                    if t.is_favorite { 15 } else { 0 },
                ),
                RowItem::Playlist(p) => (p.name.to_lowercase(), 0, String::new(), 0),
                RowItem::Back => return i32::MIN,
            };
            let match_score = if name == q {
                1000
            } else if name.starts_with(&q) {
                500
            } else if name.contains(&format!(" {q}")) {
                300
            } else if name.contains(&q) {
                150
            } else {
                0
            };
            let yt_bonus = if !yt_key.is_empty() {
                if let Some((art, tit)) = yt_key.split_once(" — ") {
                    score_of(art, tit).map(|s| (s * 120.0) as i32).unwrap_or(0)
                } else {
                    0
                }
            } else {
                0
            };
            match_score + type_bonus + fav_bonus + yt_bonus - (name.len().min(60) as i32)
        };

        items.sort_by_key(|r| -score_item(r));

        if let Some(best) = items.first() {
            match best {
                RowItem::Artist(a) => self.ensure_artist_cover(&a.artisthash),
                RowItem::Album(a) => self.ensure_album_cover(a),
                RowItem::Track(t) => self.ensure_cover(t),
                _ => {}
            }
        }

        let mut rows = vec![RowItem::Back];
        rows.extend(items);
        self.rows = rows;
        self.table_state.select(Some(1));
    }

    fn sort_status_text(&self) -> String {
        format_sort_status(self.current_sort_mode())
    }

    fn pop_score_for(&self, artist: &str, title: &str) -> Option<f64> {
        let k = popularity::cache_key(artist, title);
        match self.pop_basis.as_str() {
            "youtube" => {
                if let Some(v) = self.pop_cache.get(&k).and_then(|e| e.youtube_views()) {
                    return Some(popularity::normalize_youtube_views(v));
                }
                self.yt_popularity
                    .get(&k)
                    .map(|&v| popularity::normalize_youtube_views(v))
            }
            "deezer" => self
                .pop_cache
                .get(&k)
                .and_then(|e| e.deezer_rank())
                .map(popularity::normalize_deezer_rank),
            _ => {
                if let Some(c) = self.pop_cache.get(&k).and_then(|e| e.composite) {
                    return Some(c);
                }
                self.yt_popularity
                    .get(&k)
                    .map(|&v| popularity::normalize_youtube_views(v))
            }
        }
    }

    fn pop_cell_text(&self, artist: &str, title: &str) -> String {
        let k = popularity::cache_key(artist, title);
        let entry = self.pop_cache.get(&k);
        match self.pop_basis.as_str() {
            "youtube" => {
                if let Some(v) = entry.and_then(|e| e.youtube_views()) {
                    fmt_views(v)
                } else if let Some(&v) = self.yt_popularity.get(&k) {
                    fmt_views(v)
                } else if entry.map(|e| e.negative).unwrap_or(false) {
                    "—".to_string()
                } else {
                    "…".to_string()
                }
            }
            "deezer" => {
                if let Some(r) = entry.and_then(|e| e.deezer_rank()) {
                    fmt_views(r)
                } else if entry.is_some() {
                    "—".to_string()
                } else {
                    "…".to_string()
                }
            }
            _ => {
                if let Some(e) = entry {
                    if let Some(score) = e.display_score() {
                        format!("{score}·{}/{}", e.coverage_have, e.coverage_total)
                    } else if e.negative {
                        "—".to_string()
                    } else {
                        "…".to_string()
                    }
                } else if let Some(&v) = self.yt_popularity.get(&k) {
                    let s = (popularity::normalize_youtube_views(v) * 100.0).round() as u8;
                    format!("{s}·1/1")
                } else {
                    "…".to_string()
                }
            }
        }
    }

    fn exec_vim_cmd(&mut self, raw: &str) {
        let trimmed = raw.trim();
        if trimmed.is_empty() {
            return;
        }
        // Vim-style :<line> jump to row number
        if let Ok(num) = trimmed.parse::<usize>() {
            if !self.rows.is_empty() {
                let has_back = matches!(self.rows.first(), Some(RowItem::Back));
                let target = if has_back {
                    num.min(self.rows.len().saturating_sub(1))
                } else {
                    num.saturating_sub(1).min(self.rows.len().saturating_sub(1))
                };
                self.table_state.select(Some(target));
                self.status_msg = format!("Row {num}");
            }
            return;
        }
        let mut parts = trimmed.splitn(2, char::is_whitespace);
        let cmd = parts.next().unwrap_or("").to_lowercase();
        let arg = parts.next().unwrap_or("").trim();

        match cmd.as_str() {
            "q" | "q!" | "wq" | "wq!" | "x" | "quit" | "exit" => {
                self.should_quit = true;
            }
            // Navigation
            "home" => self.spawn_load_view("home"),
            "pop" | "popular" | "top" => self.spawn_load_view("popular"),
            "fav" | "favs" | "favorites" => self.spawn_load_view("favorites"),
            "alb" | "albums" => self.spawn_load_view("albums"),
            "art" | "artists" => self.spawn_load_view("artists"),
            "pl" | "playlists" => self.spawn_load_view("playlists"),
            "queue" | "qu" => self.spawn_load_view("queue"),
            // Playback (sync-aware)
            "play" | "pause" | "pp" | "toggle" => {
                if self.is_follower() {
                    self.sync_send(sync::SyncCmd::TogglePause);
                } else {
                    self.player.toggle_pause(&self.api);
                    if self.clip_on {
                        if self.player.paused {
                            self.stop_clip_stream();
                        } else {
                            self.restart_clip_stream();
                        }
                    }
                }
            }
            "next" | "n" => {
                if self.is_follower() {
                    self.sync_send(sync::SyncCmd::Next);
                } else {
                    self.player.next_track(&self.api);
                    if let Some(cur) = self.player.current_track().cloned() {
                        self.ensure_cover(&cur);
                    }
                    if self.clip_on {
                        self.start_clip_for_current();
                    }
                }
            }
            "prev" | "p" => {
                if self.is_follower() {
                    self.sync_send(sync::SyncCmd::Prev);
                } else {
                    self.player.prev_track(&self.api);
                    if let Some(cur) = self.player.current_track().cloned() {
                        self.ensure_cover(&cur);
                    }
                    if self.clip_on {
                        self.start_clip_for_current();
                    }
                }
            }
            "vol" | "volume" => {
                if arg.is_empty() {
                    self.status_msg = format!("Volume: {}%", self.player.volume);
                } else if arg.starts_with('+') || arg.starts_with('-') {
                    if let Ok(d) = arg.parse::<i64>() {
                        if self.is_follower() {
                            self.sync_send(sync::SyncCmd::VolumeDelta(d));
                        } else {
                            self.player.set_volume(self.player.volume + d);
                            self.cfg.volume = self.player.volume;
                            self.cfg.save();
                        }
                        self.status_msg = format!("Volume: {}%", self.player.volume);
                    } else {
                        self.status_msg = format!("Invalid volume delta: {arg}");
                    }
                } else if let Ok(v) = arg.parse::<i64>() {
                    if self.is_follower() {
                        self.sync_send(sync::SyncCmd::VolumeDelta(v - self.player.volume));
                    } else {
                        self.player.set_volume(v);
                        self.cfg.volume = self.player.volume;
                        self.cfg.save();
                    }
                    self.status_msg = format!("Volume: {}%", v.clamp(0, 130));
                } else {
                    self.status_msg = "Usage: :vol <0-130|+5|-5>".to_string();
                }
            }
            "seek" => {
                if let Ok(d) = arg.parse::<f64>() {
                    let delta = if arg.starts_with('+') || arg.starts_with('-') {
                        d
                    } else {
                        d - self.player.position
                    };
                    if self.is_follower() {
                        self.sync_send(sync::SyncCmd::Seek(delta));
                    } else {
                        self.player.seek(delta);
                        if self.clip_on {
                            self.restart_clip_stream();
                        }
                    }
                    self.status_msg = format!("Seek: {:+.0}s", delta);
                } else {
                    self.status_msg = "Usage: :seek <+10|-10|seconds>".to_string();
                }
            }
            "shuffle" | "shuf" => {
                if self.is_follower() {
                    self.sync_send(sync::SyncCmd::ToggleShuffle);
                } else {
                    let on = self.player.toggle_shuffle();
                    self.cfg.shuffle = on;
                    self.cfg.save();
                    self.status_msg = format!("Shuffle: {}", if on { "ON" } else { "OFF" });
                }
            }
            "repeat" => {
                if self.is_follower() {
                    self.sync_send(sync::SyncCmd::CycleRepeat);
                } else {
                    let mode = self.player.cycle_repeat();
                    self.cfg.repeat = mode.clone();
                    self.cfg.save();
                    self.status_msg = format!("Repeat: {}", mode.to_uppercase());
                }
            }
            // Clip & Modals
            "clip" => {
                if self.clip_on {
                    self.clip_on = false;
                    self.clip_fullscreen = false;
                    self.stop_clip_stream();
                    self.clip_frame = None;
                    self.status_msg = "Clip off".to_string();
                } else {
                    self.clip_on = true;
                    self.start_clip_for_current();
                }
            }
            "fs" | "fullscreen" | "clipfs" => {
                self.clip_fullscreen = !self.clip_fullscreen;
                if self.clip_fullscreen {
                    if !self.clip_on {
                        self.clip_on = true;
                        self.start_clip_for_current();
                    } else {
                        self.restart_clip_stream();
                    }
                    self.status_msg = "Fullscreen clip ON (F/:fs to exit)".to_string();
                } else {
                    if self.clip_on {
                        self.restart_clip_stream();
                    }
                    self.status_msg = "Fullscreen clip OFF".to_string();
                }
            }
            "lyrics" | "lyr" => self.spawn_lyrics_fetch(),
            "settings" | "set" | "cfg" => {
                self.settings_modal = Some((0, false, String::new()));
            }
            "login" => {
                self.login_modal = Some((
                    self.cfg.server_url.clone(),
                    self.cfg.username.clone(),
                    String::new(),
                    0,
                ));
            }
            "help" | "h" => {
                self.help_modal = true;
                self.help_scroll = 0;
            }
            "info" | "popinfo" => {
                if let Some(idx) = self.table_state.selected() {
                    match self.rows.get(idx) {
                        Some(RowItem::Track(t)) => {
                            let k = popularity::cache_key(&t.artists, &t.title);
                            let entry = self.pop_cache.get(&k).cloned();
                            self.pop_modal = Some((t.artists.clone(), t.title.clone(), entry));
                        }
                        Some(RowItem::Album(a)) => {
                            let k = popularity::cache_key(&a.artists, &a.title);
                            let entry = self.pop_cache.get(&k).cloned();
                            self.pop_modal = Some((a.artists.clone(), a.title.clone(), entry));
                        }
                        _ => {}
                    }
                }
            }
            // Sort & Popularity
            "sort" => {
                if arg.is_empty() {
                    let cur_mode = self.current_sort_mode();
                    let cur = SORT_MODES.iter().position(|&m| m == cur_mode).unwrap_or(0);
                    self.sort_modal = Some(cur);
                } else {
                    let mode = match arg.to_lowercase().as_str() {
                        "new" | "newest" => "newest",
                        "old" | "oldest" => "oldest",
                        "pop" | "popularity" | "views" | "most" => "popularity",
                        "popasc" | "least" => "popularity_asc",
                        "title" => "title_asc",
                        "artist" => "artist_asc",
                        "album" => "album_asc",
                        "dur" | "duration" => "duration_desc",
                        "rand" | "random" => "random",
                        "rel" | "relevance" => "relevance",
                        _ => {
                            self.status_msg = format!("Unknown sort: {arg}");
                            return;
                        }
                    };
                    self.apply_sort_mode(mode);
                }
            }
            "basis" | "views" => {
                let next = match arg.to_lowercase().as_str() {
                    "views" | "yt" | "youtube" => "youtube",
                    "deezer" | "dz" => "deezer",
                    "score" | "composite" => "composite",
                    "" => match self.pop_basis.as_str() {
                        "youtube" => "deezer",
                        "deezer" => "composite",
                        _ => "youtube",
                    },
                    _ => {
                        self.status_msg = "Usage: :basis <views|deezer|score>".to_string();
                        return;
                    }
                };
                self.pop_basis = next.to_string();
                self.status_msg = format!("Popularity basis: {next}");
                if matches!(self.current_sort_mode(), "popularity" | "popularity_asc") {
                    self.sort_current_by_yt_popularity();
                }
            }
            "syncpop" => {
                self.spawn_yt_popularity_sync();
            }
            // Theme
            "theme" => {
                let next = if arg.is_empty() {
                    next_theme(self.theme.name).to_string()
                } else {
                    arg.to_lowercase()
                };
                if theme::THEME_NAMES.contains(&next.as_str()) {
                    self.theme = get_theme(&next);
                    self.cfg.theme = next.clone();
                    self.cfg.save();
                    self.status_msg = format!("Theme: {next}");
                } else {
                    self.status_msg = format!("Themes: {}", theme::THEME_NAMES.join(", "));
                }
            }
            // Search
            "search" | "s" => {
                if arg.is_empty() {
                    self.search_active = true;
                    self.search_input.clear();
                } else {
                    self.search_input = arg.to_string();
                    self.search_active = false;
                    self.run_search(arg);
                }
            }
            _ => {
                self.status_msg = format!(
                    "Unknown :{cmd} — try :q :pop :fav :alb :art :pl :queue :clip :fs :sort :vol :seek :theme :set"
                );
            }
        }
    }

    fn is_follower(&self) -> bool {
        matches!(&self.sync_role, Some(sync::SyncRole::Follower(c)) if c.connected.load(std::sync::atomic::Ordering::Relaxed))
    }

    fn sync_send(&self, cmd: sync::SyncCmd) {
        if let Some(sync::SyncRole::Follower(c)) = &self.sync_role {
            c.send(cmd);
        }
    }

    fn poll_sync(&mut self) {
        let mut cmds = Vec::new();
        let mut follower_state = None;
        match &self.sync_role {
            Some(sync::SyncRole::Host(h)) => {
                cmds = h.poll_cmds();
            }
            Some(sync::SyncRole::Follower(c)) => {
                follower_state = c.latest_state();
            }
            None => {}
        }
        for cmd in cmds {
            match cmd {
                sync::SyncCmd::TogglePause => {
                    self.player.toggle_pause(&self.api);
                    if self.clip_on {
                        if self.player.paused {
                            self.stop_clip_stream();
                        } else {
                            self.restart_clip_stream();
                        }
                    }
                }
                sync::SyncCmd::Next => {
                    self.player.next_track(&self.api);
                    if let Some(cur) = self.player.current_track().cloned() {
                        self.ensure_cover(&cur);
                    }
                    if self.clip_on {
                        self.start_clip_for_current();
                    }
                }
                sync::SyncCmd::Prev => {
                    self.player.prev_track(&self.api);
                    if let Some(cur) = self.player.current_track().cloned() {
                        self.ensure_cover(&cur);
                    }
                    if self.clip_on {
                        self.start_clip_for_current();
                    }
                }
                sync::SyncCmd::Seek(d) => {
                    self.player.seek(d);
                    if self.clip_on {
                        self.restart_clip_stream();
                    }
                }
                sync::SyncCmd::VolumeDelta(dv) => {
                    self.player.set_volume(self.player.volume + dv);
                    self.cfg.volume = self.player.volume;
                    self.cfg.save();
                }
                sync::SyncCmd::ToggleShuffle => {
                    self.player.toggle_shuffle();
                    if self.view == "queue" {
                        self.render_queue();
                    }
                }
                sync::SyncCmd::CycleRepeat => {
                    self.player.cycle_repeat();
                }
                sync::SyncCmd::PlayQueue { tracks, start_idx } => {
                    self.player.play_queue(tracks, start_idx, &self.api);
                    if let Some(cur) = self.player.current_track().cloned() {
                        self.ensure_cover(&cur);
                    }
                    if self.clip_on {
                        self.start_clip_for_current();
                    }
                }
            }
        }
        if let Some(st) = follower_state {
            let prev_hash = self
                .synced_track
                .as_ref()
                .map(|t| t.trackhash.clone())
                .unwrap_or_default();
            let new_hash = st
                .track
                .as_ref()
                .map(|t| t.trackhash.clone())
                .unwrap_or_default();
            let was_paused = self.player.paused;
            let prev_pos = self.player.position;

            self.player.position = st.position;
            self.player.duration = st.duration;
            self.player.playing = st.playing;
            self.player.paused = st.paused;
            self.player.volume = st.volume;
            self.player.shuffle = st.shuffle;
            self.player.repeat = st.repeat;
            self.player.index = st.queue_idx;
            self.synced_track = st.track.clone();
            if let Some(real_q) = st.queue {
                self.player.queue = real_q;
                self.player.index = st.queue_idx.min(self.player.queue.len().saturating_sub(1));
                if self.view == "queue" {
                    self.render_queue();
                }
            } else if let Some(ref tr) = st.track {
                if self.player.queue.is_empty() {
                    self.player.queue = vec![tr.clone()];
                    self.player.index = 0;
                } else {
                    self.player.index = st.queue_idx.min(self.player.queue.len().saturating_sub(1));
                }
            }
            if let Some(ref tr) = st.track {
                if new_hash != prev_hash {
                    self.ensure_cover(tr);
                }
            }
            if self.clip_on {
                if new_hash != prev_hash && !new_hash.is_empty() {
                    self.clip_trackhash = new_hash;
                    if !st.clip_stream_url.is_empty() {
                        self.clip_entry = st.clip_entry;
                        self.clip_stream_url = st.clip_stream_url;
                        self.restart_clip_stream();
                    } else {
                        self.start_clip_for_current();
                    }
                } else if was_paused != self.player.paused {
                    if self.player.paused {
                        self.stop_clip_stream();
                    } else {
                        self.restart_clip_stream();
                    }
                } else if (self.player.position - prev_pos).abs() > 3.0 {
                    self.restart_clip_stream();
                }
            }
        }
    }

    fn broadcast_sync(&mut self) {
        if self.sync_last_broadcast.elapsed() < Duration::from_millis(150) {
            return;
        }
        self.sync_last_broadcast = Instant::now();
        let Some(sync::SyncRole::Host(ref h)) = self.sync_role else {
            return;
        };
        let fc = h.follower_count();
        if fc == 0 {
            self.sync_last_followers = 0;
            return;
        }
        let new_follower = fc > self.sync_last_followers;
        self.sync_last_followers = fc;
        let q_sig = (
            self.player.queue.len(),
            self.player.queue.first().map(|t| t.trackhash.clone()).unwrap_or_default(),
            self.player.queue.last().map(|t| t.trackhash.clone()).unwrap_or_default(),
        );
        let send_queue = new_follower || q_sig != self.sync_last_queue_sig;
        if send_queue {
            self.sync_last_queue_sig = q_sig;
        }
        let st = sync::SyncState {
            track: self.player.current_track().cloned(),
            position: self.player.position,
            duration: self.player.duration,
            playing: self.player.playing,
            paused: self.player.paused,
            volume: self.player.volume,
            shuffle: self.player.shuffle,
            repeat: self.player.repeat.clone(),
            queue_len: self.player.queue.len(),
            queue_idx: self.player.index,
            queue: if send_queue { Some(self.player.queue.clone()) } else { None },
            clip_entry: self.clip_entry.clone(),
            clip_stream_url: self.clip_stream_url.clone(),
        };
        h.broadcast(&st);
    }

    fn draw_fullscreen_clip(&mut self, frame: &mut Frame, area: Rect) {
        if let Some(proto) = self.clip_frame.as_mut() {
            let (fw, fh) = self.picker.font_size();
            let fw = fw.max(1) as f32;
            let fh = fh.max(1) as f32;
            let area_px_w = area.width as f32 * fw;
            let area_px_h = area.height as f32 * fh;
            let aspect = (self.clip_dims.0 as f32) / (self.clip_dims.1.max(1) as f32);
            let (fit_px_w, fit_px_h) = if area_px_w / area_px_h.max(1.0) > aspect {
                (area_px_h * aspect, area_px_h)
            } else {
                (area_px_w, area_px_w / aspect)
            };
            let w = ((fit_px_w / fw).round() as u16).clamp(1, area.width);
            let h = ((fit_px_h / fh).round() as u16).clamp(1, area.height);
            let x = area.x + (area.width.saturating_sub(w)) / 2;
            let y = area.y + (area.height.saturating_sub(h)) / 2;
            let target = Rect::new(x, y, w, h);
            let img = ratatui_image::StatefulImage::default()
                .resize(ratatui_image::Resize::Fit(None));
            frame.render_stateful_widget(img, target, proto);
        } else {
            let msg = if let Some(tr) = self.player.current_track() {
                if self.player.paused {
                    format!("Paused — {} (F: exit fullscreen)", tr.title)
                } else {
                    format!("Loading clip for {}… (C: pick · F: exit)", tr.title)
                }
            } else {
                "Nothing playing yet — start playback in your main sw-tui window (F: exit)".to_string()
            };
            let p = Paragraph::new(vec![
                Line::from(""),
                Line::from(Span::styled(msg, Style::default().fg(self.theme.accent))),
            ])
            .alignment(Alignment::Center);
            frame.render_widget(p, area);
        }
    }

    fn draw_pop_modal(&self, frame: &mut Frame, area: Rect) {
        let Some((ref artist, ref title, ref entry_opt)) = self.pop_modal else {
            return;
        };
        let w = area.width.min(64).max(38);
        let h = 15u16.min(area.height.saturating_sub(2));
        let x = area.x + (area.width.saturating_sub(w)) / 2;
        let y = area.y + (area.height.saturating_sub(h)) / 2;
        let rect = Rect::new(x, y, w, h);
        frame.render_widget(Clear, rect);
        let block = Block::default()
            .title(" Popularity Breakdown (i/Esc to close) ")
            .borders(Borders::ALL)
            .border_style(Style::default().fg(self.theme.accent));
        let inner = block.inner(rect);
        frame.render_widget(block, rect);

        let mut lines = vec![
            Line::from(vec![
                Span::styled("Track: ", Style::default().fg(self.theme.dim)),
                Span::styled(format!("{title} — {artist}"), Style::default().fg(self.theme.fg_bright).add_modifier(Modifier::BOLD)),
            ]),
            Line::from(""),
        ];
        if let Some(entry) = entry_opt {
            let score_txt = entry
                .display_score()
                .map(|s| format!("{s}/100 ({}/{} sources)", entry.coverage_have, entry.coverage_total))
                .unwrap_or_else(|| if entry.negative { "Not found (negative-cached)".to_string() } else { "Pending".to_string() });
            lines.push(Line::from(vec![
                Span::styled("Composite: ", Style::default().fg(self.theme.dim)),
                Span::styled(score_txt, Style::default().fg(self.theme.accent).add_modifier(Modifier::BOLD)),
            ]));
            lines.push(Line::from(""));
            if entry.sources.is_empty() {
                lines.push(Line::from(Span::styled("  No matched sources yet.", Style::default().fg(self.theme.muted))));
            } else {
                for (name, m) in &entry.sources {
                    let norm_pct = (m.normalized * 100.0).round() as u8;
                    let conf_pct = (m.confidence * 100.0).round() as u8;
                    lines.push(Line::from(vec![
                        Span::styled(format!("  {name:<12} "), Style::default().fg(self.theme.fg_bright)),
                        Span::styled(format!("raw {:<7} ", m.raw_label), Style::default().fg(self.theme.accent)),
                        Span::styled(format!("norm {norm_pct:>3}/100 "), Style::default().fg(self.theme.green)),
                        Span::styled(format!("conf {conf_pct:>3}%"), Style::default().fg(self.theme.dim)),
                    ]));
                }
            }
        } else {
            lines.push(Line::from(Span::styled("  Pending fetch (not yet cached).", Style::default().fg(self.theme.muted))));
        }
        lines.push(Line::from(""));
        lines.push(Line::from(Span::styled("  B: cycle table basis (Score / YT Views / Deezer)", Style::default().fg(self.theme.dim))));
        frame.render_widget(Paragraph::new(lines), inner);
    }

    fn sort_current_by_yt_popularity(&mut self) {
        let asc = self.current_sort_mode() == "popularity_asc";
        if self.view == "albums" {
            let albs: Vec<Album> = self
                .rows
                .iter()
                .filter_map(|r| if let RowItem::Album(a) = r { Some(a.clone()) } else { None })
                .collect();
            let scores: Vec<Option<f64>> = albs
                .iter()
                .map(|a| self.pop_score_for(&a.artists, &a.title))
                .collect();
            let mut idxs: Vec<usize> = (0..albs.len()).collect();
            idxs.sort_by(|&i, &j| {
                let cmp = match (scores[i], scores[j]) {
                    (Some(x), Some(y)) => if asc { x.total_cmp(&y) } else { y.total_cmp(&x) },
                    (Some(_), None) => std::cmp::Ordering::Less,
                    (None, Some(_)) => std::cmp::Ordering::Greater,
                    (None, None) => std::cmp::Ordering::Equal,
                };
                cmp.then_with(|| albs[i].title.to_lowercase().cmp(&albs[j].title.to_lowercase()))
            });
            self.rows = idxs.into_iter().map(|i| RowItem::Album(albs[i].clone())).collect();
            return;
        }
        let tracks: Vec<Track> = self
            .rows
            .iter()
            .filter_map(|r| if let RowItem::Track(t) = r { Some(t.clone()) } else { None })
            .collect();
        if !tracks.is_empty() {
            let has_back = matches!(self.rows.first(), Some(RowItem::Back));
            let scores: Vec<Option<f64>> = tracks
                .iter()
                .map(|t| self.pop_score_for(&t.artists, &t.title))
                .collect();
            let mut idxs: Vec<usize> = (0..tracks.len()).collect();
            idxs.sort_by(|&i, &j| {
                let cmp = match (scores[i], scores[j]) {
                    (Some(x), Some(y)) => if asc { x.total_cmp(&y) } else { y.total_cmp(&x) },
                    (Some(_), None) => std::cmp::Ordering::Less,
                    (None, Some(_)) => std::cmp::Ordering::Greater,
                    (None, None) => std::cmp::Ordering::Equal,
                };
                cmp.then_with(|| tracks[i].title.to_lowercase().cmp(&tracks[j].title.to_lowercase()))
            });
            let tracks: Vec<Track> = idxs.into_iter().map(|i| tracks[i].clone()).collect();
            let title = self.title.clone();
            self.set_tracks_rows(&title, tracks, has_back);
        }
    }

    fn spawn_yt_popularity_sync(&mut self) {
        let now = popularity::now_epoch_secs();
        let ttl = self.cfg.popularity.cache_ttl_hours;
        let mut to_fetch: Vec<popularity::TrackQuery> = Vec::new();
        for r in &self.rows {
            if to_fetch.len() >= 100 {
                break;
            }
            match r {
                RowItem::Track(t) => {
                    let k = popularity::cache_key(&t.artists, &t.title);
                    let fresh = self
                        .pop_cache
                        .get(&k)
                        .map(|e| !e.is_expired(now, ttl))
                        .unwrap_or(false);
                    if !fresh && !to_fetch.iter().any(|eq| eq.key == k) {
                        to_fetch.push(popularity::TrackQuery {
                            key: k,
                            artist: t.artists.clone(),
                            title: t.title.clone(),
                            duration_secs: t.duration,
                            mbid: None,
                        });
                    }
                }
                RowItem::Album(a) => {
                    let k = popularity::cache_key(&a.artists, &a.title);
                    let fresh = self
                        .pop_cache
                        .get(&k)
                        .map(|e| !e.is_expired(now, ttl))
                        .unwrap_or(false);
                    if !fresh && !to_fetch.iter().any(|eq| eq.key == k) {
                        to_fetch.push(popularity::TrackQuery {
                            key: k,
                            artist: a.artists.clone(),
                            title: a.title.clone(),
                            duration_secs: 0.0,
                            mbid: None,
                        });
                    }
                }
                _ => {}
            }
        }
        if to_fetch.is_empty() {
            return;
        }
        let n = to_fetch.len();
        self.status_msg = format!("Syncing multi-source popularity ({n} uncached/expired)…");
        let tx = self.tx.clone();
        let pop_cfg = self.cfg.popularity.clone();
        std::thread::spawn(move || {
            let chunk_size = (to_fetch.len() + 3) / 4;
            let mut handles = Vec::new();
            for chunk in to_fetch.chunks(chunk_size.max(1)) {
                let c = chunk.to_vec();
                let tx_c = tx.clone();
                let cfg_c = pop_cfg.clone();
                handles.push(std::thread::spawn(move || {
                    let mut fetched = Vec::new();
                    for q in c {
                        let entry = popularity::fetch_all_providers(&q, &cfg_c);
                        fetched.push((q.key, entry));
                    }
                    if !fetched.is_empty() {
                        let _ = tx_c.send(BgMsg::MultiPopularity {
                            query: String::new(),
                            entries: fetched,
                        });
                    }
                }));
            }
            for h in handles {
                let _ = h.join();
            }
        });
    }
}

fn format_sort_status(mode: &str) -> String {
    format!("Sort: {}", sort_label(mode))
}

#[cfg(test)]
mod sort_indicator_tests {
    use super::*;

    #[test]
    fn sort_status_matches_top_pill_label() {
        for mode in [
            "newest",
            "oldest",
            "popularity",
            "popularity_asc",
            "relevance",
            "title_asc",
        ] {
            assert_eq!(format_sort_status(mode), format!("Sort: {}", sort_label(mode)));
        }
    }
}

fn yt_cache_key(artist: &str, title: &str) -> String {
    format!("{} — {}", artist.trim().to_lowercase(), title.trim().to_lowercase())
}

fn fmt_views(v: u64) -> String {
    if v >= 1_000_000_000 {
        format!("{:.1}B", v as f64 / 1_000_000_000.0)
    } else if v >= 1_000_000 {
        if v >= 100_000_000 {
            format!("{}M", v / 1_000_000)
        } else {
            format!("{:.1}M", v as f64 / 1_000_000.0)
        }
    } else if v >= 1_000 {
        if v >= 100_000 {
            format!("{}K", v / 1_000)
        } else {
            format!("{:.1}K", v as f64 / 1_000.0)
        }
    } else {
        format!("{v}")
    }
}

/// Deduplicate tracks by normalized (artist, title), keeping favorite > local > longer duration.
fn dedupe_tracks(tracks: Vec<Track>) -> Vec<Track> {
    let mut best: HashMap<String, (usize, Track)> = HashMap::new();
    for (idx, t) in tracks.into_iter().enumerate() {
        let key = yt_cache_key(&t.artists, &t.title);
        let replace = match best.get(&key) {
            None => true,
            Some((_, prev)) => {
                let score = |x: &Track| (x.is_favorite as u8, x.duration.round() as i64);
                score(&t) > score(prev)
            }
        };
        if replace {
            let order = best.get(&key).map(|(i, _)| *i).unwrap_or(idx);
            best.insert(key, (order, t));
        }
    }
    let mut out: Vec<(usize, Track)> = best.into_values().collect();
    out.sort_by_key(|(i, _)| *i);
    out.into_iter().map(|(_, t)| t).collect()
}

fn yt_cache_path() -> std::path::PathBuf {
    let home = std::env::var("HOME").unwrap_or_else(|_| ".".to_string());
    std::path::PathBuf::from(home).join(".cache/sw-tui/yt_popularity.json")
}

fn load_yt_popularity() -> HashMap<String, u64> {
    let p = yt_cache_path();
    let Ok(txt) = std::fs::read_to_string(p) else {
        return HashMap::new();
    };
    serde_json::from_str(&txt).unwrap_or_default()
}

fn save_yt_popularity(map: &HashMap<String, u64>) {
    let p = yt_cache_path();
    if let Some(parent) = p.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    if let Ok(json) = serde_json::to_string(map) {
        let _ = std::fs::write(p, json);
    }
}

fn fetch_yt_views(artist: &str, title: &str) -> Option<u64> {
    let query = format!("ytsearch1:{artist} {title}");
    let out = std::process::Command::new("yt-dlp")
        .args([
            &query,
            "--flat-playlist",
            "--print",
            "%(view_count)s",
            "--no-warnings",
            "--quiet",
        ])
        .output()
        .ok()?;
    if !out.status.success() {
        return None;
    }
    let s = String::from_utf8_lossy(&out.stdout);
    s.lines().next()?.trim().parse::<u64>().ok()
}
