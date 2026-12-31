//! Decoupled multi-source Popularity Engine for sw-tui.
//!
//! Providers:
//! - YouTube (via `yt-dlp ytsearch5 --flat-playlist`, prefers Official/Topic/VEVO, validates duration & variants)
//! - Deezer (`https://api.deezer.com/search/track`, unauthenticated, bounded rank 0..1_000_000)
//! - Last.fm (`track.getInfo`, optional API key via config `popularity.lastfm_api_key` or `LASTFM_API_KEY`)
//! - ListenBrainz (`1/popularity/recording` paired with MusicBrainz MBIDs when present)
//!
//! Spotify / Apple Music are intentionally skipped (require locked-down/paid OAuth credentials).
//! Personal play history is kept strictly separate from global popularity.

use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::PathBuf;
use std::process::Command;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

pub const DEFAULT_CACHE_TTL_HOURS: u64 = 12;
pub const DEFAULT_DURATION_TOLERANCE_SECS: f64 = 15.0;
pub const MIN_MATCH_CONFIDENCE: f64 = 0.55;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PopularityConfig {
    #[serde(default = "default_true")]
    pub youtube_enabled: bool,
    #[serde(default = "default_true")]
    pub deezer_enabled: bool,
    #[serde(default = "default_true")]
    pub lastfm_enabled: bool,
    #[serde(default = "default_true")]
    pub listenbrainz_enabled: bool,
    #[serde(default = "default_w_youtube")]
    pub weight_youtube: f64,
    #[serde(default = "default_w_deezer")]
    pub weight_deezer: f64,
    #[serde(default = "default_w_lastfm")]
    pub weight_lastfm: f64,
    #[serde(default = "default_w_listenbrainz")]
    pub weight_listenbrainz: f64,
    #[serde(default = "default_ttl")]
    pub cache_ttl_hours: u64,
    #[serde(default = "default_tol")]
    pub duration_tolerance_secs: f64,
    #[serde(default)]
    pub lastfm_api_key: String,
}

fn default_true() -> bool {
    true
}
fn default_w_youtube() -> f64 {
    0.45
}
fn default_w_deezer() -> f64 {
    0.35
}
fn default_w_lastfm() -> f64 {
    0.20
}
fn default_w_listenbrainz() -> f64 {
    0.15
}
fn default_ttl() -> u64 {
    DEFAULT_CACHE_TTL_HOURS
}
fn default_tol() -> f64 {
    DEFAULT_DURATION_TOLERANCE_SECS
}

impl Default for PopularityConfig {
    fn default() -> Self {
        Self {
            youtube_enabled: true,
            deezer_enabled: true,
            lastfm_enabled: true,
            listenbrainz_enabled: true,
            weight_youtube: default_w_youtube(),
            weight_deezer: default_w_deezer(),
            weight_lastfm: default_w_lastfm(),
            weight_listenbrainz: default_w_listenbrainz(),
            cache_ttl_hours: DEFAULT_CACHE_TTL_HOURS,
            duration_tolerance_secs: DEFAULT_DURATION_TOLERANCE_SECS,
            lastfm_api_key: String::new(),
        }
    }
}

impl PopularityConfig {
    pub fn weight_for(&self, provider: &str) -> f64 {
        match provider {
            "youtube" if self.youtube_enabled => self.weight_youtube.max(0.0),
            "deezer" if self.deezer_enabled => self.weight_deezer.max(0.0),
            "lastfm" if self.lastfm_enabled => self.weight_lastfm.max(0.0),
            "listenbrainz" if self.listenbrainz_enabled => self.weight_listenbrainz.max(0.0),
            _ => 0.0,
        }
    }

    pub fn enabled_count(&self) -> usize {
        let mut n = 0;
        if self.youtube_enabled {
            n += 1;
        }
        if self.deezer_enabled {
            n += 1;
        }
        if self.lastfm_enabled && !self.effective_lastfm_key().is_empty() {
            n += 1;
        }
        if self.listenbrainz_enabled {
            n += 1;
        }
        n
    }

    pub fn effective_lastfm_key(&self) -> String {
        if !self.lastfm_api_key.trim().is_empty() {
            self.lastfm_api_key.trim().to_string()
        } else {
            std::env::var("LASTFM_API_KEY").unwrap_or_default()
        }
    }
}

#[derive(Debug, Clone)]
pub struct TrackQuery {
    pub key: String,
    pub artist: String,
    pub title: String,
    pub duration_secs: f64,
    pub mbid: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProviderMetric {
    pub provider: String,
    pub raw_value: u64,
    pub raw_label: String,
    /// Unified normalized score in [0.0, 1.0].
    pub normalized: f64,
    /// Entity match confidence in [0.0, 1.0].
    pub confidence: f64,
    pub external_id: Option<String>,
    pub matched_title: Option<String>,
}

#[derive(Debug, Clone)]
pub enum ProviderOutcome {
    Found(ProviderMetric),
    NotFound,
    Error(String),
}

pub trait PopularityProvider: Send + Sync {
    fn name(&self) -> &'static str;
    fn fetch(&self, query: &TrackQuery, tolerance_secs: f64, timeout_secs: u64) -> ProviderOutcome;
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct CachedPopularityEntry {
    pub fetched_at: u64,
    /// True when queried cleanly and no provider found a high-confidence match (negative cache).
    #[serde(default)]
    pub negative: bool,
    #[serde(default)]
    pub sources: BTreeMap<String, ProviderMetric>,
    #[serde(default)]
    pub composite: Option<f64>,
    #[serde(default)]
    pub coverage_have: usize,
    #[serde(default)]
    pub coverage_total: usize,
}

impl CachedPopularityEntry {
    pub fn is_expired(&self, now_epoch: u64, ttl_hours: u64) -> bool {
        let ttl_secs = ttl_hours.saturating_mul(3600);
        now_epoch.saturating_sub(self.fetched_at) >= ttl_secs
    }

    pub fn recompute(&mut self, cfg: &PopularityConfig) {
        let (comp, have, total) = compute_composite(&self.sources, cfg);
        self.composite = comp;
        self.coverage_have = have;
        self.coverage_total = total;
    }

    pub fn youtube_views(&self) -> Option<u64> {
        self.sources.get("youtube").map(|m| m.raw_value)
    }

    pub fn deezer_rank(&self) -> Option<u64> {
        self.sources.get("deezer").map(|m| m.raw_value)
    }

    pub fn display_score(&self) -> Option<u8> {
        self.composite.map(|c| (c.clamp(0.0, 1.0) * 100.0).round() as u8)
    }
}

pub fn now_epoch_secs() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

pub fn cache_key(artist: &str, title: &str) -> String {
    format!("{} — {}", artist.trim().to_lowercase(), title.trim().to_lowercase())
}

// ---------------------------------------------------------------------------
// Normalization & Composite Scoring (weight renormalization, no zero-penalty)
// ---------------------------------------------------------------------------

pub fn normalize_youtube_views(views: u64) -> f64 {
    let v = (1.0 + views as f64).log10() / 10.0; // 10B -> 1.0, 1M -> 0.60, 1K -> 0.30
    v.clamp(0.0, 1.0)
}

pub fn normalize_deezer_rank(rank: u64) -> f64 {
    (rank as f64 / 1_000_000.0).clamp(0.0, 1.0)
}

pub fn normalize_lastfm_listeners(listeners: u64) -> f64 {
    ((1.0 + listeners as f64).log10() / 7.0).clamp(0.0, 1.0) // 10M -> 1.0
}

pub fn normalize_listenbrainz_listens(listens: u64) -> f64 {
    ((1.0 + listens as f64).log10() / 7.0).clamp(0.0, 1.0)
}

/// Renormalizes weights strictly over present, high-confidence sources.
/// Missing/offline providers are NEVER treated as 0.
pub fn compute_composite(
    sources: &BTreeMap<String, ProviderMetric>,
    cfg: &PopularityConfig,
) -> (Option<f64>, usize, usize) {
    let total = cfg.enabled_count().max(sources.len());
    let mut num = 0.0;
    let mut den = 0.0;
    let mut have = 0usize;

    for (name, metric) in sources {
        if metric.confidence < MIN_MATCH_CONFIDENCE {
            continue;
        }
        let w = cfg.weight_for(name);
        if w <= 0.0 {
            continue;
        }
        num += w * metric.normalized.clamp(0.0, 1.0);
        den += w;
        have += 1;
    }

    if den <= 0.0 || have == 0 {
        (None, 0, total)
    } else {
        (Some((num / den).clamp(0.0, 1.0)), have, total)
    }
}

// ---------------------------------------------------------------------------
// Entity Resolution, Variant-Token Guard & Duration Validation
// ---------------------------------------------------------------------------

const VARIANT_TOKENS: [&str; 11] = [
    "remix",
    "live",
    "acoustic",
    "demo",
    "slowed",
    "sped",
    "nightcore",
    "daycore",
    "cover",
    "karaoke",
    "instrumental",
];

pub fn normalize_text(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    for ch in input.chars() {
        let lower = ch.to_lowercase().next().unwrap_or(ch);
        let mapped = match lower {
            'à' | 'á' | 'â' | 'ã' | 'ä' | 'å' => 'a',
            'è' | 'é' | 'ê' | 'ë' => 'e',
            'ì' | 'í' | 'î' | 'ï' => 'i',
            'ò' | 'ó' | 'ô' | 'õ' | 'ö' => 'o',
            'ù' | 'ú' | 'û' | 'ü' => 'u',
            'ñ' => 'n',
            'ç' => 'c',
            'ß' => 's',
            c if c.is_ascii_alphanumeric() => c,
            _ => ' ',
        };
        out.push(mapped);
    }
    out.split_whitespace().collect::<Vec<_>>().join(" ")
}

pub fn extract_variant_tokens(text: &str) -> HashSet<&'static str> {
    let norm = normalize_text(text);
    let words: HashSet<&str> = norm.split_whitespace().collect();
    VARIANT_TOKENS
        .iter()
        .copied()
        .filter(|tok| words.contains(tok))
        .collect()
}

pub fn strip_noise_suffixes(title: &str) -> String {
    let mut s = title.trim().to_string();
    loop {
        let lower = s.to_lowercase();
        let mut changed = false;
        for (open, close) in [('(', ')'), ('[', ']')] {
            if lower.ends_with(close) {
                if let Some(pos) = s.rfind(open) {
                    let inner = s[pos + 1..s.len() - 1].to_lowercase();
                    let is_noise = [
                        "feat", "ft.", "remaster", "official", "audio", "video",
                        "lyric", "explicit", "clean", "deluxe", "radio edit", "album version",
                    ]
                    .iter()
                    .any(|k| inner.contains(k));
                    if is_noise && pos > 0 {
                        s = s[..pos].trim().to_string();
                        changed = true;
                        break;
                    }
                }
            }
        }
        if !changed {
            break;
        }
    }
    s
}

pub fn primary_artist(artist: &str) -> String {
    let mut best = artist.trim();
    for sep in ["/", ";", ",", "&", " feat. ", " ft. ", " feat ", " ft "] {
        if let Some((head, _)) = best.split_once(sep) {
            let h = head.trim();
            if !h.is_empty() {
                best = h;
            }
        }
    }
    best.to_string()
}

/// Returns match confidence in [0.0, 1.0], or 0.0 when rejected by variant/duration mismatch.
pub fn score_candidate_match(
    query: &TrackQuery,
    cand_artist: &str,
    cand_title: &str,
    cand_duration_secs: Option<f64>,
    tolerance_secs: f64,
    is_official: bool,
) -> f64 {
    let q_vars = extract_variant_tokens(&query.title);
    let c_vars = extract_variant_tokens(cand_title);
    // Reject if candidate introduces a variant token not in query (e.g. cover/remix/slowed/live)
    if !c_vars.is_subset(&q_vars) || !q_vars.is_subset(&c_vars) {
        return 0.0;
    }

    // Duration check when both sides report duration
    if query.duration_secs > 0.0 {
        if let Some(cd) = cand_duration_secs {
            if cd > 0.0 && (query.duration_secs - cd).abs() > tolerance_secs {
                return 0.0;
            }
        }
    }

    let q_title = normalize_text(&strip_noise_suffixes(&query.title));
    let c_title = normalize_text(&strip_noise_suffixes(cand_title));
    let q_artist = normalize_text(&primary_artist(&query.artist));
    let c_artist = normalize_text(cand_artist);

    let mut score: f64 = 0.0;
    if !q_title.is_empty() && c_title.contains(&q_title) {
        score += 0.45;
    } else if !q_title.is_empty() && q_title.contains(&c_title) && !c_title.is_empty() {
        score += 0.35;
    }
    if !q_artist.is_empty() && (c_artist.contains(&q_artist) || c_title.contains(&q_artist)) {
        score += 0.30;
    }
    if is_official {
        score += 0.25;
    } else {
        score += 0.10;
    }
    score.clamp(0.0, 1.0)
}

// ---------------------------------------------------------------------------
// Cache persistence (+ seamless migration from legacy yt_popularity.json)
// ---------------------------------------------------------------------------

pub fn cache_path() -> PathBuf {
    let home = std::env::var("HOME").unwrap_or_else(|_| ".".to_string());
    PathBuf::from(home).join(".cache/sw-tui/popularity_cache.json")
}

fn legacy_yt_cache_path() -> PathBuf {
    let home = std::env::var("HOME").unwrap_or_else(|_| ".".to_string());
    PathBuf::from(home).join(".cache/sw-tui/yt_popularity.json")
}

pub fn load_cache(cfg: &PopularityConfig) -> HashMap<String, CachedPopularityEntry> {
    let p = cache_path();
    if let Ok(txt) = std::fs::read_to_string(&p) {
        if let Ok(mut map) = serde_json::from_str::<HashMap<String, CachedPopularityEntry>>(&txt) {
            for e in map.values_mut() {
                e.recompute(cfg);
            }
            return map;
        }
    }
    // One-time migration from legacy flat yt_popularity.json
    let mut map = HashMap::new();
    let legacy = legacy_yt_cache_path();
    if let Ok(txt) = std::fs::read_to_string(&legacy) {
        if let Ok(old) = serde_json::from_str::<HashMap<String, u64>>(&txt) {
            let now = now_epoch_secs();
            for (k, views) in old {
                let mut sources = BTreeMap::new();
                sources.insert(
                    "youtube".to_string(),
                    ProviderMetric {
                        provider: "youtube".to_string(),
                        raw_value: views,
                        raw_label: fmt_compact(views),
                        normalized: normalize_youtube_views(views),
                        confidence: 0.70,
                        external_id: None,
                        matched_title: None,
                    },
                );
                let mut entry = CachedPopularityEntry {
                    fetched_at: now,
                    negative: false,
                    sources,
                    composite: None,
                    coverage_have: 0,
                    coverage_total: 0,
                };
                entry.recompute(cfg);
                map.insert(k, entry);
            }
        }
    }
    map
}

pub fn save_cache(map: &HashMap<String, CachedPopularityEntry>) {
    let p = cache_path();
    if let Some(parent) = p.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let tmp = p.with_extension("json.tmp");
    if let Ok(json) = serde_json::to_string(map) {
        if std::fs::write(&tmp, json).is_ok() {
            let _ = std::fs::rename(&tmp, &p);
        }
    }
}

pub fn fmt_compact(v: u64) -> String {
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

fn url_encode(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    for b in input.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => out.push(b as char),
            b' ' => out.push_str("%20"),
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}

// ---------------------------------------------------------------------------
// Verified Providers
// ---------------------------------------------------------------------------

pub struct DeezerProvider;

impl PopularityProvider for DeezerProvider {
    fn name(&self) -> &'static str {
        "deezer"
    }

    fn fetch(&self, query: &TrackQuery, tolerance_secs: f64, timeout_secs: u64) -> ProviderOutcome {
        let artist = primary_artist(&query.artist);
        let title = strip_noise_suffixes(&query.title);
        let q = format!("artist:\"{artist}\" track:\"{title}\"");
        let url = format!("https://api.deezer.com/search/track?q={}&limit=5", url_encode(&q));
        let agent = ureq::AgentBuilder::new().timeout(Duration::from_secs(timeout_secs)).build();
        let resp = match agent.get(&url).call() {
            Ok(r) => r,
            Err(ureq::Error::Status(429, _)) => return ProviderOutcome::Error("rate limited (429)".into()),
            Err(e) => return ProviderOutcome::Error(e.to_string()),
        };
        let Ok(json) = resp.into_json::<serde_json::Value>() else {
            return ProviderOutcome::Error("invalid json".into());
        };
        let Some(arr) = json.get("data").and_then(|d| d.as_array()) else {
            return ProviderOutcome::NotFound;
        };

        let mut best: Option<(f64, ProviderMetric)> = None;
        for item in arr {
            let ct = item.get("title").and_then(|x| x.as_str()).unwrap_or("");
            let ca = item
                .get("artist")
                .and_then(|a| a.get("name"))
                .and_then(|x| x.as_str())
                .unwrap_or("");
            let cd = item.get("duration").and_then(|x| x.as_f64());
            let rank = item.get("rank").and_then(|x| x.as_u64()).unwrap_or(0);
            let conf = score_candidate_match(query, ca, ct, cd, tolerance_secs, true);
            if conf < MIN_MATCH_CONFIDENCE {
                continue;
            }
            let metric = ProviderMetric {
                provider: "deezer".to_string(),
                raw_value: rank,
                raw_label: fmt_compact(rank),
                normalized: normalize_deezer_rank(rank),
                confidence: conf,
                external_id: item.get("id").and_then(|x| x.as_u64()).map(|id| id.to_string()),
                matched_title: Some(format!("{ca} - {ct}")),
            };
            if best.as_ref().map(|(bc, _)| conf > *bc).unwrap_or(true) {
                best = Some((conf, metric));
            }
        }
        best.map(|(_, m)| ProviderOutcome::Found(m)).unwrap_or(ProviderOutcome::NotFound)
    }
}

pub struct YouTubeProvider;

impl PopularityProvider for YouTubeProvider {
    fn name(&self) -> &'static str {
        "youtube"
    }

    fn fetch(&self, query: &TrackQuery, tolerance_secs: f64, _timeout_secs: u64) -> ProviderOutcome {
        let artist = primary_artist(&query.artist);
        let title = strip_noise_suffixes(&query.title);
        let search = format!("ytsearch5:{artist} {title}");
        let Ok(out) = Command::new("yt-dlp")
            .args([
                &search,
                "--flat-playlist",
                "--print",
                "%(id)s\t%(view_count)s\t%(duration)s\t%(uploader)s\t%(title)s",
                "--no-warnings",
                "--quiet",
            ])
            .output()
        else {
            return ProviderOutcome::Error("yt-dlp unavailable".into());
        };
        if !out.status.success() {
            return ProviderOutcome::Error("yt-dlp failed".into());
        }

        let stdout = String::from_utf8_lossy(&out.stdout);
        let mut best: Option<(f64, u64, ProviderMetric)> = None;
        for line in stdout.lines() {
            let parts: Vec<&str> = line.splitn(5, '\t').collect();
            if parts.len() < 5 {
                continue;
            }
            let id = parts[0].trim();
            let Ok(views) = parts[1].trim().parse::<u64>() else {
                continue;
            };
            let dur = parts[2].trim().parse::<f64>().ok();
            let uploader = parts[3].trim();
            let ctitle = parts[4].trim();

            let up_l = uploader.to_lowercase();
            let t_l = ctitle.to_lowercase();
            let is_official = up_l.contains("vevo")
                || up_l.contains("topic")
                || up_l.contains("official")
                || t_l.contains("official video")
                || t_l.contains("official audio")
                || t_l.contains("official 4k")
                || t_l.contains("official hd");

            let conf = score_candidate_match(query, uploader, ctitle, dur, tolerance_secs, is_official);
            if conf < MIN_MATCH_CONFIDENCE {
                continue;
            }
            let metric = ProviderMetric {
                provider: "youtube".to_string(),
                raw_value: views,
                raw_label: fmt_compact(views),
                normalized: normalize_youtube_views(views),
                confidence: conf,
                external_id: Some(id.to_string()),
                matched_title: Some(ctitle.to_string()),
            };
            // Prefer higher confidence, then higher views (avoids random low-view reuploads)
            let replace = match &best {
                None => true,
                Some((bc, bv, _)) => (conf - bc).abs() > 0.08 && conf > *bc || ((conf - bc).abs() <= 0.08 && views > *bv),
            };
            if replace {
                best = Some((conf, views, metric));
            }
        }
        best.map(|(_, _, m)| ProviderOutcome::Found(m)).unwrap_or(ProviderOutcome::NotFound)
    }
}

pub struct LastFmProvider {
    pub api_key: String,
}

impl PopularityProvider for LastFmProvider {
    fn name(&self) -> &'static str {
        "lastfm"
    }

    fn fetch(&self, query: &TrackQuery, _tolerance_secs: f64, timeout_secs: u64) -> ProviderOutcome {
        if self.api_key.trim().is_empty() {
            return ProviderOutcome::NotFound;
        }
        let artist = primary_artist(&query.artist);
        let title = strip_noise_suffixes(&query.title);
        let url = format!(
            "https://ws.audioscrobbler.com/2.0/?method=track.getInfo&api_key={}&artist={}&track={}&format=json",
            url_encode(&self.api_key),
            url_encode(&artist),
            url_encode(&title)
        );
        let agent = ureq::AgentBuilder::new().timeout(Duration::from_secs(timeout_secs)).build();
        let Ok(resp) = agent.get(&url).call() else {
            return ProviderOutcome::Error("lastfm request failed".into());
        };
        let Ok(v) = resp.into_json::<serde_json::Value>() else {
            return ProviderOutcome::Error("invalid json".into());
        };
        let Some(track) = v.get("track") else {
            return ProviderOutcome::NotFound;
        };
        let listeners = track
            .get("listeners")
            .and_then(|x| x.as_str())
            .and_then(|s| s.parse::<u64>().ok())
            .unwrap_or(0);
        if listeners == 0 {
            return ProviderOutcome::NotFound;
        }
        ProviderOutcome::Found(ProviderMetric {
            provider: "lastfm".to_string(),
            raw_value: listeners,
            raw_label: fmt_compact(listeners),
            normalized: normalize_lastfm_listeners(listeners),
            confidence: 0.90,
            external_id: track.get("mbid").and_then(|x| x.as_str()).map(|s| s.to_string()),
            matched_title: track.get("name").and_then(|x| x.as_str()).map(|s| s.to_string()),
        })
    }
}

pub struct ListenBrainzProvider;

impl PopularityProvider for ListenBrainzProvider {
    fn name(&self) -> &'static str {
        "listenbrainz"
    }

    fn fetch(&self, query: &TrackQuery, _tolerance_secs: f64, timeout_secs: u64) -> ProviderOutcome {
        let Some(mbid) = query.mbid.as_deref() else {
            return ProviderOutcome::NotFound;
        };
        let agent = ureq::AgentBuilder::new().timeout(Duration::from_secs(timeout_secs)).build();
        let body = serde_json::json!({ "recording_mbids": [mbid] });
        let Ok(resp) = agent
            .post("https://api.listenbrainz.org/1/popularity/recording")
            .send_json(body)
        else {
            return ProviderOutcome::Error("listenbrainz request failed".into());
        };
        let Ok(arr) = resp.into_json::<Vec<serde_json::Value>>() else {
            return ProviderOutcome::Error("invalid json".into());
        };
        let Some(first) = arr.first() else {
            return ProviderOutcome::NotFound;
        };
        let Some(listens) = first.get("total_listen_count").and_then(|x| x.as_u64()) else {
            return ProviderOutcome::NotFound;
        };
        ProviderOutcome::Found(ProviderMetric {
            provider: "listenbrainz".to_string(),
            raw_value: listens,
            raw_label: fmt_compact(listens),
            normalized: normalize_listenbrainz_listens(listens),
            confidence: 0.95,
            external_id: Some(mbid.to_string()),
            matched_title: None,
        })
    }
}

/// Fetch across all enabled providers for one track and build a CachedPopularityEntry.
pub fn fetch_all_providers(query: &TrackQuery, cfg: &PopularityConfig) -> CachedPopularityEntry {
    let mut providers: Vec<Box<dyn PopularityProvider>> = Vec::new();
    if cfg.youtube_enabled {
        providers.push(Box::new(YouTubeProvider));
    }
    if cfg.deezer_enabled {
        providers.push(Box::new(DeezerProvider));
    }
    let lfm_key = cfg.effective_lastfm_key();
    if cfg.lastfm_enabled && !lfm_key.is_empty() {
        providers.push(Box::new(LastFmProvider { api_key: lfm_key }));
    }
    if cfg.listenbrainz_enabled && query.mbid.is_some() {
        providers.push(Box::new(ListenBrainzProvider));
    }

    let mut sources = BTreeMap::new();
    for prov in providers {
        if let ProviderOutcome::Found(metric) = prov.fetch(query, cfg.duration_tolerance_secs, 8) {
            sources.insert(prov.name().to_string(), metric);
        }
    }

    let mut entry = CachedPopularityEntry {
        fetched_at: now_epoch_secs(),
        negative: sources.is_empty(),
        sources,
        composite: None,
        coverage_have: 0,
        coverage_total: 0,
    };
    entry.recompute(cfg);
    entry
}

// ---------------------------------------------------------------------------
// Deterministic Mocked Unit Tests (zero live network access)
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_log_and_bounds_normalization() {
        assert!((normalize_youtube_views(0) - 0.0).abs() < 1e-6);
        assert!((normalize_youtube_views(1_000_000) - 0.6).abs() < 0.01);
        assert!((normalize_youtube_views(10_000_000_000) - 1.0).abs() < 0.01);
        assert!((normalize_deezer_rank(0) - 0.0).abs() < 1e-6);
        assert!((normalize_deezer_rank(500_000) - 0.5).abs() < 1e-6);
        assert!((normalize_deezer_rank(2_000_000) - 1.0).abs() < 1e-6);
    }

    #[test]
    fn test_missing_provider_weight_renormalization() {
        let cfg = PopularityConfig {
            weight_youtube: 0.5,
            weight_deezer: 0.5,
            ..Default::default()
        };
        let mut sources = BTreeMap::new();
        sources.insert(
            "deezer".to_string(),
            ProviderMetric {
                provider: "deezer".into(),
                raw_value: 800_000,
                raw_label: "800K".into(),
                normalized: 0.8,
                confidence: 0.9,
                external_id: None,
                matched_title: None,
            },
        );
        // YouTube missing/offline -> must renormalize to 0.8 (NOT 0.4!)
        let (comp, have, _total) = compute_composite(&sources, &cfg);
        assert_eq!(have, 1);
        assert!((comp.unwrap() - 0.8).abs() < 1e-6);
    }

    #[test]
    fn test_variant_and_duration_mismatch_rejection() {
        let q = TrackQuery {
            key: "korn — freak on a leash".into(),
            artist: "Korn".into(),
            title: "Freak On a Leash".into(),
            duration_secs: 255.0,
            mbid: None,
        };
        // Reject cover / remix / slowed / live when query is original
        assert_eq!(score_candidate_match(&q, "Random", "Freak On a Leash (Cover)", Some(255.0), 15.0, false), 0.0);
        assert_eq!(score_candidate_match(&q, "Korn", "Freak On a Leash (Slowed + Reverb)", Some(255.0), 15.0, false), 0.0);
        assert_eq!(score_candidate_match(&q, "Korn", "Freak On a Leash (Live)", Some(255.0), 15.0, true), 0.0);
        // Reject duration mismatch outside tolerance
        assert_eq!(score_candidate_match(&q, "Korn", "Freak On a Leash", Some(120.0), 15.0, true), 0.0);
        // Accept official original with matching duration
        assert!(score_candidate_match(&q, "KornVEVO", "Korn - Freak On a Leash (Official Video)", Some(260.0), 15.0, true) >= MIN_MATCH_CONFIDENCE);
    }

    #[test]
    fn test_cache_ttl_and_negative_cache() {
        let e = CachedPopularityEntry {
            fetched_at: 1000,
            negative: true,
            sources: BTreeMap::new(),
            composite: None,
            coverage_have: 0,
            coverage_total: 2,
        };
        assert!(!e.is_expired(1000 + 3600, 12));
        assert!(e.is_expired(1000 + 12 * 3600, 12));
        assert!(e.negative);
        assert!(e.composite.is_none());
    }
}
