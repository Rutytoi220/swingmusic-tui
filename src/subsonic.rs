use crate::config::{SubsonicConfig, Track};
use serde_json::Value;
use std::time::Duration;

fn percent_encode(s: &str) -> String {
    let mut out = String::with_capacity(s.len() * 2);
    for b in s.bytes() {
        if b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_' | b'.' | b'~') {
            out.push(b as char);
        } else {
            out.push_str(&format!("%{b:02X}"));
        }
    }
    out
}

pub struct SubsonicClient {
    base_url: String,
    username: String,
    password: String,
    token: String,
    salt: String,
}

impl SubsonicClient {
    pub fn from_cfg(cfg: &SubsonicConfig) -> Option<Self> {
        let url = cfg.url.trim().trim_end_matches('/').to_string();
        if url.is_empty() {
            return None;
        }
        let base_url = if url.ends_with("/rest") {
            url
        } else {
            format!("{url}/rest")
        };
        Some(Self {
            base_url,
            username: cfg.username.clone(),
            password: cfg.password.clone(),
            token: cfg.token.clone(),
            salt: cfg.salt.clone(),
        })
    }

    fn auth_query(&self) -> Result<String, String> {
        let mut q = "v=1.16.1&c=swingmusic-tui&f=json".to_string();
        if !self.username.is_empty() && !self.salt.is_empty() && !self.token.is_empty() {
            q.push_str(&format!(
                "&u={}&s={}&t={}",
                percent_encode(&self.username),
                percent_encode(&self.salt),
                percent_encode(&self.token)
            ));
        } else if !self.token.is_empty() {
            q.push_str(&format!("&t={}", percent_encode(&self.token)));
        } else if !self.username.is_empty() && !self.password.is_empty() {
            q.push_str(&format!(
                "&u={}&p={}",
                percent_encode(&self.username),
                percent_encode(&self.password)
            ));
        } else {
            return Err("No Subsonic/Navidrome credentials in config.json".to_string());
        }
        Ok(q)
    }

    fn get(&self, endpoint: &str, extra: &str) -> Result<Value, String> {
        let auth = self.auth_query()?;
        let url = if extra.is_empty() {
            format!("{}/{endpoint}?{auth}", self.base_url)
        } else {
            format!("{}/{endpoint}?{auth}&{extra}", self.base_url)
        };
        let agent = ureq::AgentBuilder::new()
            .timeout(Duration::from_secs(6))
            .build();
        let resp = agent.get(&url).call().map_err(|e| e.to_string())?;
        let v: Value = resp.into_json().map_err(|e| e.to_string())?;
        let payload = v
            .get("subsonic-response")
            .ok_or_else(|| "Unexpected Subsonic response".to_string())?;
        if payload.get("status").and_then(|s| s.as_str()) == Some("failed") {
            let msg = payload
                .get("error")
                .and_then(|e| e.get("message"))
                .and_then(|m| m.as_str())
                .unwrap_or("unknown error");
            return Err(format!("Subsonic error: {msg}"));
        }
        Ok(payload.clone())
    }

    fn search_song_id(&self, track: &Track) -> Option<String> {
        let q = format!("{} {}", track.title, track.artists);
        let payload = self
            .get("search3.view", &format!("query={}&songCount=5&albumCount=0&artistCount=0", percent_encode(&q)))
            .ok()?;
        let songs = payload
            .get("searchResult3")
            .and_then(|r| r.get("song"))
            .and_then(|s| s.as_array())?;
        let tl = track.title.to_lowercase();
        for s in songs {
            let title = s.get("title").and_then(|x| x.as_str()).unwrap_or("").to_lowercase();
            let id = s.get("id").and_then(|x| x.as_str()).unwrap_or("");
            if !id.is_empty() && (title == tl || title.contains(&tl) || tl.contains(&title)) {
                return Some(id.to_string());
            }
        }
        songs
            .first()
            .and_then(|s| s.get("id"))
            .and_then(|x| x.as_str())
            .map(|s| s.to_string())
    }

    pub fn push_queue(&self, queue: &[Track], current_idx: usize, pos_secs: f64) -> Result<String, String> {
        if queue.is_empty() {
            return Err("Queue is empty".to_string());
        }
        let mut ids: Vec<String> = Vec::new();
        let mut current_id: Option<String> = None;
        for (i, t) in queue.iter().take(40).enumerate() {
            if let Some(id) = self.search_song_id(t) {
                if i == current_idx {
                    current_id = Some(id.clone());
                }
                ids.push(id);
            }
        }
        if ids.is_empty() {
            return Err("No matching tracks found on Navidrome".to_string());
        }
        let mut extra = ids
            .iter()
            .map(|id| format!("id={}", percent_encode(id)))
            .collect::<Vec<_>>()
            .join("&");
        if let Some(cid) = current_id {
            extra.push_str(&format!("&current={}", percent_encode(&cid)));
            extra.push_str(&format!("&position={}", (pos_secs.max(0.0) * 1000.0) as u64));
        }
        self.get("savePlayQueue.view", &extra)?;
        Ok(format!("Pushed {} track(s) to Navidrome", ids.len()))
    }

    pub fn pull_queue(&self) -> Result<(Vec<Track>, usize, f64), String> {
        let payload = self.get("getPlayQueue.view", "")?;
        let pq = payload
            .get("playQueue")
            .ok_or_else(|| "No play queue on Navidrome".to_string())?;
        let entries = pq
            .get("entry")
            .and_then(|e| e.as_array())
            .ok_or_else(|| "Navidrome queue is empty".to_string())?;
        let cur_id = pq.get("current").and_then(|x| x.as_str()).unwrap_or("");
        let pos_secs = pq.get("position").and_then(|x| x.as_f64()).unwrap_or(0.0) / 1000.0;
        let mut tracks = Vec::new();
        let mut cur_idx = 0;
        for (i, e) in entries.iter().enumerate() {
            let id = e.get("id").and_then(|x| x.as_str()).unwrap_or("");
            if !cur_id.is_empty() && id == cur_id {
                cur_idx = i;
            }
            tracks.push(Track {
                trackhash: format!("sub:{id}"),
                title: e.get("title").and_then(|x| x.as_str()).unwrap_or("Untitled").to_string(),
                artists: e.get("artist").and_then(|x| x.as_str()).unwrap_or("Unknown").to_string(),
                album: e.get("album").and_then(|x| x.as_str()).unwrap_or("").to_string(),
                duration: e.get("duration").and_then(|x| x.as_f64()).unwrap_or(0.0),
                ..Default::default()
            });
        }
        Ok((tracks, cur_idx, pos_secs))
    }
}
