use crate::api::ApiClient;
use crate::config::{resolve_local_path, save_session, Track};
use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Write};
use std::os::unix::net::UnixStream;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

pub struct MpvPlayer {
    child: Option<Child>,
    sock_path: PathBuf,
    pub queue: Vec<Track>,
    original_queue: Vec<Track>,
    pub index: usize,
    pub position: f64,
    pub duration: f64,
    pub playing: bool,
    pub paused: bool,
    pub volume: i64,
    pub shuffle: bool,
    pub repeat: String, // "off", "all", "one"
    pub local_music_dir: String,
    pub last_poll: Instant,
    pub last_save: Instant,
    track_started_at: Instant,
    track_has_played: bool,
}

impl MpvPlayer {
    pub fn new(volume: i64, shuffle: bool, repeat: String, local_music_dir: String) -> Self {
        let pid = std::process::id();
        let sock_path = std::env::temp_dir().join(format!("sw-tui-rs-mpv-{pid}.sock"));
        Self {
            child: None,
            sock_path,
            queue: Vec::new(),
            original_queue: Vec::new(),
            index: 0,
            position: 0.0,
            duration: 0.0,
            playing: false,
            paused: false,
            volume: volume.clamp(0, 130),
            shuffle,
            repeat,
            local_music_dir,
            last_poll: Instant::now(),
            last_save: Instant::now(),
            track_started_at: Instant::now(),
            track_has_played: false,
        }
    }

    pub fn current_track(&self) -> Option<&Track> {
        self.queue.get(self.index)
    }

    fn ensure_mpv(&mut self) {
        if let Some(ref mut c) = self.child {
            if c.try_wait().ok().flatten().is_none() {
                return;
            }
        }
        let _ = std::fs::remove_file(&self.sock_path);
        let sock_arg = format!("--input-ipc-server={}", self.sock_path.display());
        let vol_arg = format!("--volume={}", self.volume);
        let child = Command::new("mpv")
            .args([
                "--no-video",
                "--no-terminal",
                "--idle=yes",
                &sock_arg,
                &vol_arg,
                "--audio-client-name=sw-tui",
            ])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn();
        if let Ok(c) = child {
            self.child = Some(c);
            for _ in 0..30 {
                if self.sock_path.exists() {
                    break;
                }
                std::thread::sleep(Duration::from_millis(20));
            }
        }
    }

    fn send_cmd(&self, cmd: Value) -> Option<Value> {
        let mut stream = UnixStream::connect(&self.sock_path).ok()?;
        let _ = stream.set_read_timeout(Some(Duration::from_millis(120)));
        let _ = stream.set_write_timeout(Some(Duration::from_millis(120)));
        let line = format!("{}\n", cmd);
        stream.write_all(line.as_bytes()).ok()?;
        let mut reader = BufReader::new(stream);
        let mut buf = String::new();
        for _ in 0..8 {
            buf.clear();
            if reader.read_line(&mut buf).ok()? == 0 {
                break;
            }
            if let Ok(v) = serde_json::from_str::<Value>(&buf) {
                if v.get("event").is_some() {
                    continue;
                }
                return Some(v);
            }
        }
        None
    }

    fn fisher_yates_shuffle(items: &mut [Track]) {
        if items.len() <= 1 {
            return;
        }
        let mut seed = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos() as u64)
            .unwrap_or(0x9e37_79b9_7f4a_7c15);
        for i in (1..items.len()).rev() {
            // xorshift64*
            seed ^= seed >> 12;
            seed ^= seed << 25;
            seed ^= seed >> 27;
            let r = seed.wrapping_mul(0x2545_f491_4f6c_dd1d);
            let j = (r as usize) % (i + 1);
            items.swap(i, j);
        }
    }

    pub fn jump_to(&mut self, idx: usize, api: &ApiClient) {
        if self.queue.is_empty() {
            return;
        }
        self.index = idx.min(self.queue.len() - 1);
        self.play_current(api, 0.0);
    }

    pub fn play_queue(&mut self, tracks: Vec<Track>, start_idx: usize, api: &ApiClient) {
        if tracks.is_empty() {
            return;
        }
        self.original_queue = tracks.clone();
        if self.shuffle {
            let mut rest = tracks;
            let chosen = rest.remove(start_idx.min(rest.len() - 1));
            Self::fisher_yates_shuffle(&mut rest);
            rest.insert(0, chosen);
            self.queue = rest;
            self.index = 0;
        } else {
            self.queue = tracks;
            self.index = start_idx.min(self.queue.len() - 1);
        }
        self.play_current(api, 0.0);
    }

    pub fn toggle_shuffle(&mut self) -> bool {
        self.shuffle = !self.shuffle;
        if self.queue.is_empty() {
            return self.shuffle;
        }
        let cur_hash = self.queue.get(self.index).map(|t| t.trackhash.clone());
        if self.shuffle {
            self.original_queue = self.queue.clone();
            let chosen = self.queue.remove(self.index.min(self.queue.len() - 1));
            Self::fisher_yates_shuffle(&mut self.queue);
            self.queue.insert(0, chosen);
            self.index = 0;
        } else if !self.original_queue.is_empty() {
            self.queue = self.original_queue.clone();
            self.index = cur_hash
                .and_then(|h| self.queue.iter().position(|t| t.trackhash == h))
                .unwrap_or(0);
        }
        self.persist();
        self.shuffle
    }

    pub fn cycle_repeat(&mut self) -> String {
        self.repeat = match self.repeat.as_str() {
            "off" => "all",
            "all" => "one",
            _ => "off",
        }
        .to_string();
        self.repeat.clone()
    }

    pub fn play_current(&mut self, api: &ApiClient, start_pos: f64) {
        let Some(track) = self.queue.get(self.index).cloned() else {
            return;
        };
        self.ensure_mpv();
        let target = if let Some(local) = resolve_local_path(&track.filepath, &self.local_music_dir) {
            local.to_string_lossy().to_string()
        } else if !api.base_url.is_empty() {
            api.stream_url(&track)
        } else {
            return;
        };
        if start_pos > 1.0 {
            let _ = self.send_cmd(json!({
                "command": ["loadfile", target, "replace", -1, { "start": format!("{start_pos:.1}") }]
            }));
        } else {
            let _ = self.send_cmd(json!({ "command": ["loadfile", target, "replace"] }));
        }
        let _ = self.send_cmd(json!({ "command": ["set_property", "pause", false] }));
        let _ = self.send_cmd(json!({ "command": ["set_property", "volume", self.volume] }));
        self.position = start_pos;
        self.duration = track.duration;
        self.playing = true;
        self.paused = false;
        self.track_started_at = Instant::now();
        self.track_has_played = false;
        self.persist();
    }

    pub fn toggle_pause(&mut self, api: &ApiClient) {
        if !self.playing {
            if self.current_track().is_some() {
                let pos = self.position;
                self.play_current(api, pos);
            }
            return;
        }
        let target = !self.paused;
        self.paused = target;
        let _ = self.send_cmd(json!({ "command": ["set_property", "pause", target] }));
    }

    pub fn seek(&mut self, delta: f64) {
        if !self.playing {
            return;
        }
        let _ = self.send_cmd(json!({ "command": ["seek", delta, "relative"] }));
        self.position = (self.position + delta).max(0.0);
    }

    pub fn set_volume(&mut self, vol: i64) {
        self.volume = vol.clamp(0, 130);
        if self.child.is_some() {
            let _ = self.send_cmd(json!({ "command": ["set_property", "volume", self.volume] }));
        }
    }

    pub fn next_track(&mut self, api: &ApiClient) {
        if self.queue.is_empty() {
            return;
        }
        if self.index + 1 < self.queue.len() {
            self.index += 1;
        } else if self.repeat == "all" {
            self.index = 0;
        } else {
            self.playing = false;
            return;
        }
        self.play_current(api, 0.0);
    }

    pub fn prev_track(&mut self, api: &ApiClient) {
        if self.queue.is_empty() {
            return;
        }
        if self.position > 4.0 {
            self.play_current(api, 0.0);
            return;
        }
        if self.index > 0 {
            self.index -= 1;
        } else if self.repeat == "all" {
            self.index = self.queue.len() - 1;
        }
        self.play_current(api, 0.0);
    }

    pub fn enqueue(&mut self, track: Track) {
        self.queue.push(track);
        self.persist();
    }

    /// Poll mpv playback position & detect track end for auto-advance.
    pub fn poll(&mut self, api: &ApiClient) {
        if self.last_poll.elapsed() < Duration::from_millis(350) || self.child.is_none() {
            return;
        }
        self.last_poll = Instant::now();
        if let Some(v) = self.send_cmd(json!({ "command": ["get_property", "time-pos"] })) {
            if let Some(pos) = v.get("data").and_then(|x| x.as_f64()) {
                self.position = pos;
            }
        }
        if let Some(v) = self.send_cmd(json!({ "command": ["get_property", "duration"] })) {
            if let Some(d) = v.get("data").and_then(|x| x.as_f64()) {
                self.duration = d;
            }
        }
        if let Some(v) = self.send_cmd(json!({ "command": ["get_property", "pause"] })) {
            if let Some(p) = v.get("data").and_then(|x| x.as_bool()) {
                self.paused = p;
            }
        }
        if let Some(v) = self.send_cmd(json!({ "command": ["get_property", "idle-active"] })) {
            let idle = v.get("data").and_then(|x| x.as_bool()).unwrap_or(false);
            if !idle {
                self.track_has_played = true;
            } else if self.playing
                && !self.paused
                && (self.track_has_played
                    || self.track_started_at.elapsed() >= Duration::from_secs(4))
            {
                if self.repeat == "one" {
                    self.play_current(api, 0.0);
                } else {
                    self.next_track(api);
                }
            }
        }
        if self.last_save.elapsed() > Duration::from_secs(10) && !self.queue.is_empty() {
            self.persist();
        }
    }

    pub fn persist(&mut self) {
        self.last_save = Instant::now();
        save_session(&self.queue, self.index as i64, self.position);
    }

    pub fn shutdown(&mut self) {
        if !self.queue.is_empty() {
            save_session(&self.queue, self.index as i64, self.position);
        }
        if let Some(ref mut c) = self.child {
            let _ = c.kill();
            let _ = c.wait();
        }
        let _ = std::fs::remove_file(&self.sock_path);
    }
}

impl Drop for MpvPlayer {
    fn drop(&mut self) {
        self.shutdown();
    }
}
