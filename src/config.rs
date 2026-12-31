use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::fs;
use std::path::PathBuf;

pub fn config_dir() -> PathBuf {
    dirs::home_dir()
        .unwrap_or_else(|| PathBuf::from("."))
        .join(".config")
        .join("swingmusic-tui")
}

pub fn config_file() -> PathBuf {
    config_dir().join("config.json")
}

pub fn cache_file() -> PathBuf {
    config_dir().join("library_cache.json")
}

pub fn session_file() -> PathBuf {
    config_dir().join("session.json")
}

pub fn pending_scrobbles_file() -> PathBuf {
    config_dir().join("pending_scrobbles.json")
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ScrobblerConfig {
    #[serde(default = "default_maloja")]
    pub r#type: String,
    #[serde(default)]
    pub url: String,
    #[serde(default)]
    pub api_key: String,
    #[serde(default = "default_true")]
    pub enabled: bool,
}

fn default_maloja() -> String {
    "maloja".to_string()
}

fn default_true() -> bool {
    true
}

fn default_local_dir() -> String {
    "~/Music".to_string()
}

fn default_views_column() -> String {
    "auto".to_string()
}

fn default_sort() -> String {
    "newest".to_string()
}

fn default_vol() -> i64 {
    85
}

fn default_repeat() -> String {
    "off".to_string()
}

fn default_theme() -> String {
    "midnight".to_string()
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct SubsonicConfig {
    #[serde(default)]
    pub url: String,
    #[serde(default)]
    pub username: String,
    #[serde(default)]
    pub password: String,
    #[serde(default)]
    pub token: String,
    #[serde(default)]
    pub salt: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AppConfig {
    #[serde(default)]
    pub server_url: String,
    #[serde(default)]
    pub server_urls: Vec<String>,
    #[serde(default = "default_local_dir")]
    pub local_music_dir: String,
    #[serde(default)]
    pub username: String,
    #[serde(default)]
    pub access_token: String,
    #[serde(default)]
    pub refresh_token: String,
    #[serde(default = "default_sort")]
    pub sort_mode: String,
    #[serde(default)]
    pub sort_modes: std::collections::HashMap<String, String>,
    #[serde(default = "default_views_column")]
    pub views_column: String,
    #[serde(default)]
    pub popularity: crate::popularity::PopularityConfig,
    #[serde(default = "default_vol")]
    pub volume: i64,
    #[serde(default)]
    pub shuffle: bool,
    #[serde(default = "default_repeat")]
    pub repeat: String,
    #[serde(default)]
    pub quality: String,
    #[serde(default = "default_theme")]
    pub theme: String,
    #[serde(default)]
    pub subsonic: Option<SubsonicConfig>,
    #[serde(default)]
    pub navidrome: Option<SubsonicConfig>,
    #[serde(default)]
    pub discord_client_id: String,
    #[serde(default)]
    pub scrobblers: Vec<ScrobblerConfig>,
}

impl Default for AppConfig {
    fn default() -> Self {
        Self {
            server_url: String::new(),
            server_urls: Vec::new(),
            local_music_dir: default_local_dir(),
            username: String::new(),
            access_token: String::new(),
            refresh_token: String::new(),
            sort_mode: default_sort(),
            sort_modes: std::collections::HashMap::new(),
            views_column: default_views_column(),
            popularity: crate::popularity::PopularityConfig::default(),
            volume: default_vol(),
            shuffle: false,
            repeat: default_repeat(),
            quality: "original".to_string(),
            theme: default_theme(),
            subsonic: None,
            navidrome: None,
            discord_client_id: String::new(),
            scrobblers: Vec::new(),
        }
    }
}

impl AppConfig {
    pub fn load() -> Self {
        let path = config_file();
        if let Ok(raw) = fs::read_to_string(&path) {
            if let Ok(cfg) = serde_json::from_str::<AppConfig>(&raw) {
                return cfg;
            }
        }
        Self::default()
    }

    pub fn save(&self) {
        let dir = config_dir();
        let _ = fs::create_dir_all(&dir);
        let path = config_file();
        if let Ok(raw) = serde_json::to_string_pretty(self) {
            let tmp = path.with_extension("json.tmp");
            if fs::write(&tmp, format!("{raw}\n")).is_ok() {
                let _ = fs::rename(&tmp, &path);
            }
        }
    }

    pub fn effective_server_urls(&self) -> Vec<String> {
        let mut out = Vec::new();
        for u in self
            .server_urls
            .iter()
            .chain(std::iter::once(&self.server_url))
        {
            let mut s = u.trim().trim_end_matches('/').to_string();
            if s.is_empty() {
                continue;
            }
            if !s.starts_with("http://") && !s.starts_with("https://") {
                s = format!("http://{s}");
            }
            if !out.contains(&s) {
                out.push(s);
            }
        }
        out
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct Track {
    #[serde(default)]
    pub trackhash: String,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub filepath: String,
    #[serde(default)]
    pub artists: String,
    #[serde(default)]
    pub artisthash: String,
    #[serde(default)]
    pub album: String,
    #[serde(default)]
    pub albumhash: String,
    #[serde(default)]
    pub duration: f64,
    #[serde(default)]
    pub track_num: i64,
    #[serde(default)]
    pub disc: i64,
    #[serde(default)]
    pub bitrate: i64,
    #[serde(default)]
    pub is_favorite: bool,
    #[serde(default)]
    pub last_mod: f64,
    #[serde(default)]
    pub date: i64,
    #[serde(default)]
    pub image: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct Album {
    #[serde(default)]
    pub albumhash: String,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub artists: String,
    #[serde(default)]
    pub trackcount: i64,
    #[serde(default)]
    pub duration: f64,
    #[serde(default)]
    pub date: i64,
    #[serde(default)]
    pub image: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct Artist {
    #[serde(default)]
    pub artisthash: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub trackcount: i64,
    #[serde(default)]
    pub albumcount: i64,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct Playlist {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub count: i64,
    #[serde(default)]
    pub duration: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct LibraryCache {
    #[serde(default)]
    pub favorites: Vec<Track>,
    #[serde(default)]
    pub playlists: Vec<Playlist>,
    #[serde(default)]
    pub playlist_tracks: HashMap<String, Vec<Track>>,
}

pub fn load_library_cache() -> LibraryCache {
    if let Ok(raw) = fs::read_to_string(cache_file()) {
        if let Ok(c) = serde_json::from_str::<LibraryCache>(&raw) {
            return c;
        }
    }
    LibraryCache::default()
}

pub fn save_library_cache(cache: &LibraryCache) {
    let dir = config_dir();
    let _ = fs::create_dir_all(&dir);
    let path = cache_file();
    if let Ok(raw) = serde_json::to_string(cache) {
        let tmp = path.with_extension("json.tmp");
        if fs::write(&tmp, raw).is_ok() {
            let _ = fs::rename(&tmp, &path);
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct SessionData {
    #[serde(default)]
    pub queue: Vec<Track>,
    #[serde(default)]
    pub index: i64,
    #[serde(default)]
    pub position: f64,
}

pub fn load_session() -> Option<SessionData> {
    let raw = fs::read_to_string(session_file()).ok()?;
    serde_json::from_str::<SessionData>(&raw).ok()
}

pub fn save_session(queue: &[Track], index: i64, position: f64) {
    let dir = config_dir();
    let _ = fs::create_dir_all(&dir);
    let s = SessionData {
        queue: queue.to_vec(),
        index,
        position: position.max(0.0),
    };
    let path = session_file();
    if let Ok(raw) = serde_json::to_string(&s) {
        let tmp = path.with_extension("json.tmp");
        if fs::write(&tmp, raw).is_ok() {
            let _ = fs::rename(&tmp, &path);
        }
    }
}

pub fn expand_tilde(path: &str) -> PathBuf {
    if let Some(rest) = path.strip_prefix("~/") {
        if let Some(home) = dirs::home_dir() {
            return home.join(rest);
        }
    }
    PathBuf::from(path)
}

pub fn resolve_local_path(filepath: &str, local_music_dir: &str) -> Option<PathBuf> {
    if filepath.is_empty() {
        return None;
    }
    let p = PathBuf::from(filepath);
    if p.is_file() {
        return Some(p);
    }
    let base = expand_tilde(local_music_dir);
    for prefix in ["/music/", "/media/music/", "music/"] {
        if let Some(rel) = filepath.strip_prefix(prefix) {
            let cand = base.join(rel);
            if cand.is_file() {
                return Some(cand);
            }
        }
    }
    if let Some(name) = p.file_name() {
        if let Some(parent) = p.parent().and_then(|x| x.file_name()) {
            let cand = base.join(parent).join(name);
            if cand.is_file() {
                return Some(cand);
            }
        }
        let cand = base.join(name);
        if cand.is_file() {
            return Some(cand);
        }
    }
    None
}

pub fn scan_local_tracks(local_music_dir: &str) -> Vec<Track> {
    let base = expand_tilde(local_music_dir);
    if !base.is_dir() {
        return Vec::new();
    }
    let exts = ["mp3", "flac", "m4a", "ogg", "opus", "wav", "aac", "wma"];
    let mut out = Vec::new();
    let mut stack = vec![base.clone()];
    while let Some(dir) = stack.pop() {
        let Ok(entries) = fs::read_dir(&dir) else {
            continue;
        };
        let mut subdirs = Vec::new();
        let mut files = Vec::new();
        for e in entries.flatten() {
            let p = e.path();
            let name = e.file_name().to_string_lossy().to_string();
            if name.starts_with('.') {
                continue;
            }
            if p.is_dir() {
                subdirs.push(p);
            } else if p.is_file() {
                let ext = p
                    .extension()
                    .and_then(|x| x.to_str())
                    .map(|s| s.to_lowercase())
                    .unwrap_or_default();
                if exts.contains(&ext.as_str()) {
                    files.push(p);
                }
            }
        }
        subdirs.sort();
        files.sort();
        let dir_name = dir
            .file_name()
            .map(|n| n.to_string_lossy().to_string())
            .unwrap_or_default();
        let (dir_artist, dir_album) = if let Some((a, b)) = dir_name.split_once(" - ") {
            (a.trim().to_string(), b.trim().to_string())
        } else {
            (String::new(), dir_name)
        };
        for p in files {
            let stem = p
                .file_stem()
                .map(|s| s.to_string_lossy().to_string())
                .unwrap_or_default();
            let (artist, title) = if dir_artist.is_empty() {
                if let Some((a, b)) = stem.split_once(" - ") {
                    (a.trim().to_string(), b.trim().to_string())
                } else {
                    ("Unknown Artist".to_string(), stem)
                }
            } else {
                (dir_artist.clone(), stem)
            };
            let last_mod = fs::metadata(&p)
                .and_then(|m| m.modified())
                .ok()
                .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
                .map(|d| d.as_secs_f64())
                .unwrap_or(0.0);
            out.push(Track {
                trackhash: format!("local:{}", p.to_string_lossy()),
                title,
                filepath: p.to_string_lossy().to_string(),
                artists: artist,
                album: dir_album.clone(),
                last_mod,
                ..Default::default()
            });
        }
        stack.extend(subdirs);
    }
    out
}
