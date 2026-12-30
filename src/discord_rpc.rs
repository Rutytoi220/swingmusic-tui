//! Minimal zero-dependency Discord Rich Presence IPC client (Linux Unix socket).
//!
//! Speaks Discord's IPC framing protocol directly over `discord-ipc-0..9`
//! (including Flatpak Discord, Flatpak Vesktop, and Snap Discord paths).
//! Sets activity type `2` ("Listening to ...") with live start/end timestamps.
//! Stays completely dormant when `discord_client_id` is empty in config.json.

use crate::config::Track;
use serde_json::json;
use std::io::{Read, Write};
use std::os::unix::net::UnixStream;
use std::path::PathBuf;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const OP_HANDSHAKE: u32 = 0;
const OP_FRAME: u32 = 1;

pub struct DiscordRpc {
    client_id: String,
    stream: Option<UnixStream>,
    last_connect_try: Instant,
    last_key: String,
    nonce: u64,
}

impl DiscordRpc {
    pub fn new(client_id: String) -> Self {
        Self {
            client_id: client_id.trim().to_string(),
            stream: None,
            last_connect_try: Instant::now() - Duration::from_secs(60),
            last_key: String::new(),
            nonce: 1,
        }
    }

    pub fn is_enabled(&self) -> bool {
        !self.client_id.is_empty()
    }

    fn candidate_sockets() -> Vec<PathBuf> {
        let mut bases = Vec::new();
        for var in ["XDG_RUNTIME_DIR", "TMPDIR", "TMP", "TEMP"] {
            if let Ok(v) = std::env::var(var) {
                if !v.is_empty() {
                    let b = PathBuf::from(v);
                    bases.push(b.clone());
                    bases.push(b.join("app/com.discordapp.Discord"));
                    bases.push(b.join("app/dev.vencord.Vesktop"));
                    bases.push(b.join("snap.discord"));
                }
            }
        }
        bases.push(PathBuf::from("/tmp"));
        let mut out = Vec::new();
        for b in bases {
            for i in 0..10 {
                let p = b.join(format!("discord-ipc-{i}"));
                if p.exists() {
                    out.push(p);
                }
            }
        }
        out
    }

    fn write_frame(stream: &mut UnixStream, opcode: u32, payload: &serde_json::Value) -> bool {
        let body = payload.to_string();
        let bytes = body.as_bytes();
        let mut header = [0u8; 8];
        header[0..4].copy_from_slice(&opcode.to_le_bytes());
        header[4..8].copy_from_slice(&(bytes.len() as u32).to_le_bytes());
        stream.write_all(&header).is_ok() && stream.write_all(bytes).is_ok()
    }

    fn read_frame(stream: &mut UnixStream) -> Option<String> {
        let mut header = [0u8; 8];
        stream.read_exact(&mut header).ok()?;
        let len = u32::from_le_bytes([header[4], header[5], header[6], header[7]]) as usize;
        if len > 1_048_576 {
            return None;
        }
        let mut buf = vec![0u8; len];
        stream.read_exact(&mut buf).ok()?;
        String::from_utf8(buf).ok()
    }

    fn ensure_connected(&mut self) -> bool {
        if !self.is_enabled() {
            return false;
        }
        if self.stream.is_some() {
            return true;
        }
        if self.last_connect_try.elapsed() < Duration::from_secs(10) {
            return false;
        }
        self.last_connect_try = Instant::now();
        for sock in Self::candidate_sockets() {
            let Ok(mut st) = UnixStream::connect(&sock) else {
                continue;
            };
            let _ = st.set_read_timeout(Some(Duration::from_millis(250)));
            let _ = st.set_write_timeout(Some(Duration::from_millis(250)));
            let hs = json!({ "v": 1, "client_id": self.client_id });
            if Self::write_frame(&mut st, OP_HANDSHAKE, &hs) {
                let _ = Self::read_frame(&mut st);
                self.stream = Some(st);
                self.last_key.clear();
                return true;
            }
        }
        false
    }

    pub fn update(
        &mut self,
        track: Option<&Track>,
        playing: bool,
        paused: bool,
        position_s: f64,
        duration_s: f64,
    ) {
        if !self.is_enabled() {
            return;
        }
        let active_key = match (track, playing && !paused) {
            (Some(t), true) => format!("play:{}:{}", t.trackhash, (position_s / 15.0) as i64),
            (Some(t), false) => format!("pause:{}", t.trackhash),
            (None, _) => "idle".to_string(),
        };
        if active_key == self.last_key {
            return;
        }
        if !self.ensure_connected() {
            return;
        }
        let pid = std::process::id();
        self.nonce += 1;
        let payload = if let (Some(t), true) = (track, playing && !paused) {
            let now_s = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map(|d| d.as_secs_f64())
                .unwrap_or(0.0);
            let start_s = (now_s - position_s.max(0.0)).max(0.0) as i64;
            let dur = if duration_s > 0.0 { duration_s } else { t.duration };
            let mut activity = json!({
                "type": 2, // LISTENING
                "details": if t.title.is_empty() { "Unknown Track" } else { t.title.as_str() },
                "state": if t.artists.is_empty() { "Unknown Artist" } else { t.artists.as_str() },
            });
            if !t.album.is_empty() {
                activity["assets"] = json!({
                    "large_text": t.album,
                });
            }
            if dur > 0.0 {
                activity["timestamps"] = json!({
                    "start": start_s,
                    "end": start_s + dur as i64,
                });
            }
            json!({
                "cmd": "SET_ACTIVITY",
                "args": { "pid": pid, "activity": activity },
                "nonce": self.nonce.to_string(),
            })
        } else {
            json!({
                "cmd": "SET_ACTIVITY",
                "args": { "pid": pid, "activity": serde_json::Value::Null },
                "nonce": self.nonce.to_string(),
            })
        };

        let ok = if let Some(ref mut st) = self.stream {
            let sent = Self::write_frame(st, OP_FRAME, &payload);
            if sent {
                let _ = Self::read_frame(st);
            }
            sent
        } else {
            false
        };
        if ok {
            self.last_key = active_key;
        } else {
            self.stream = None;
            self.last_key.clear();
        }
    }

    pub fn clear(&mut self) {
        if let Some(ref mut st) = self.stream.take() {
            self.nonce += 1;
            let payload = json!({
                "cmd": "SET_ACTIVITY",
                "args": { "pid": std::process::id(), "activity": serde_json::Value::Null },
                "nonce": self.nonce.to_string(),
            });
            let _ = Self::write_frame(st, OP_FRAME, &payload);
        }
    }
}

impl Drop for DiscordRpc {
    fn drop(&mut self) {
        self.clear();
    }
}
