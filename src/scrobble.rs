use crate::config::{config_dir, pending_scrobbles_file, ScrobblerConfig};
use serde::{Deserialize, Serialize};
use std::fs;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PendingScrobble {
    pub title: String,
    pub artists: Vec<String>,
    #[serde(default)]
    pub album: String,
    #[serde(default)]
    pub duration: i64,
    pub timestamp: i64,
    #[serde(default)]
    pub sent_to: Vec<String>,
}

fn load_pending() -> Vec<PendingScrobble> {
    fs::read_to_string(pending_scrobbles_file())
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
}

fn save_pending(items: &[PendingScrobble]) {
    let _ = fs::create_dir_all(config_dir());
    let path = pending_scrobbles_file();
    if let Ok(raw) = serde_json::to_string_pretty(items) {
        let tmp = path.with_extension("json.tmp");
        if fs::write(&tmp, format!("{raw}\n")).is_ok() {
            let _ = fs::rename(&tmp, &path);
        }
    }
}

pub fn queue_scrobble(title: &str, artists_csv: &str, album: &str, duration: f64) {
    let artists: Vec<String> = artists_csv
        .split(',')
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();
    let artists = if artists.is_empty() {
        vec!["Unknown Artist".to_string()]
    } else {
        artists
    };
    let ts = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    let mut items = load_pending();
    items.push(PendingScrobble {
        title: title.trim().to_string(),
        artists,
        album: album.trim().to_string(),
        duration: duration.max(0.0) as i64,
        timestamp: ts,
        sent_to: Vec::new(),
    });
    save_pending(&items);
}

fn send_maloja(cfg: &ScrobblerConfig, entry: &PendingScrobble) -> bool {
    let base = cfg.url.trim().trim_end_matches('/');
    if base.is_empty() || cfg.api_key.is_empty() {
        return false;
    }
    let url = format!("{base}/apis/mlj_1/newscrobble");
    let mut body = serde_json::json!({
        "key": cfg.api_key,
        "artists": entry.artists,
        "title": entry.title,
        "time": entry.timestamp,
    });
    if !entry.album.is_empty() {
        body["album"] = serde_json::json!(entry.album);
    }
    if entry.duration > 0 {
        body["duration"] = serde_json::json!(entry.duration);
    }
    let agent = ureq::AgentBuilder::new()
        .timeout(Duration::from_secs(5))
        .build();
    matches!(agent.post(&url).send_json(body), Ok(resp) if (200..300).contains(&resp.status()))
}

fn send_listenbrainz(cfg: &ScrobblerConfig, entry: &PendingScrobble) -> bool {
    let base = cfg.url.trim().trim_end_matches('/');
    if base.is_empty() || cfg.api_key.is_empty() {
        return false;
    }
    let url = format!("{base}/1/submit-listens");
    let mut meta = serde_json::json!({
        "artist_name": entry.artists.join(", "),
        "track_name": entry.title,
    });
    if !entry.album.is_empty() {
        meta["release_name"] = serde_json::json!(entry.album);
    }
    if entry.duration > 0 {
        meta["additional_info"] = serde_json::json!({ "duration": entry.duration });
    }
    let body = serde_json::json!({
        "listen_type": "single",
        "payload": [{
            "listened_at": entry.timestamp,
            "track_metadata": meta,
        }],
    });
    let auth = format!("Token {}", cfg.api_key);
    let agent = ureq::AgentBuilder::new()
        .timeout(Duration::from_secs(5))
        .build();
    matches!(
        agent.post(&url).set("Authorization", &auth).send_json(body),
        Ok(resp) if (200..300).contains(&resp.status())
    )
}

pub fn flush_pending(scrobblers: &[ScrobblerConfig]) -> usize {
    let active: Vec<&ScrobblerConfig> = scrobblers
        .iter()
        .filter(|s| s.enabled && !s.url.trim().is_empty() && !s.api_key.trim().is_empty())
        .collect();
    if active.is_empty() {
        return 0;
    }
    let items = load_pending();
    if items.is_empty() {
        return 0;
    }
    let target_ids: Vec<String> = active
        .iter()
        .map(|s| format!("{}:{}", s.r#type.to_lowercase(), s.url.trim().trim_end_matches('/')))
        .collect();

    let mut remaining = Vec::new();
    let mut flushed = 0usize;
    for mut entry in items {
        for (cfg, tid) in active.iter().zip(target_ids.iter()) {
            if entry.sent_to.contains(tid) {
                continue;
            }
            let ok = match cfg.r#type.trim().to_lowercase().as_str() {
                "maloja" => send_maloja(cfg, &entry),
                "listenbrainz" | "lb" => send_listenbrainz(cfg, &entry),
                _ => false,
            };
            if ok {
                entry.sent_to.push(tid.clone());
            }
        }
        if target_ids.iter().all(|tid| entry.sent_to.contains(tid)) {
            flushed += 1;
        } else {
            remaining.push(entry);
        }
    }
    save_pending(&remaining);
    flushed
}
