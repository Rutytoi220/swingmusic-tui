//! Multi-window playback sync via Unix domain socket (`/tmp/sw-tui-sync.sock`).
//!
//! The first `sw-tui` instance binds the socket as the Primary Host (owns `mpv` audio output,
//! MPRIS, and Discord RPC). Any additional `sw-tui` window automatically connects as a synced
//! Follower:
//! - Independent UI/screen (e.g., Window 1 on Playlists, Window 2 on Fullscreen Clip).
//! - Live synced track, position, duration, pause state, volume, shuffle/repeat, and clip metadata.
//! - Bidirectional controls (`Space`, `n`, `p`, `[`, `]`, `-`, `+`, `z`, `r`, `Enter` on a track)
//!   forward commands straight to the Primary Host — zero double audio.

use crate::clips::ClipEntry;
use crate::config::Track;
use serde::{Deserialize, Serialize};
use std::io::{BufRead, BufReader, Write};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc::{self, Receiver, Sender};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;

pub fn socket_path() -> PathBuf {
    std::env::temp_dir().join("sw-tui-sync.sock")
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct SyncState {
    pub track: Option<Track>,
    pub position: f64,
    pub duration: f64,
    pub playing: bool,
    pub paused: bool,
    pub volume: i64,
    pub shuffle: bool,
    pub repeat: String,
    pub queue_len: usize,
    pub queue_idx: usize,
    #[serde(default)]
    pub queue: Option<Vec<Track>>,
    pub clip_entry: Option<ClipEntry>,
    pub clip_stream_url: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub enum SyncCmd {
    TogglePause,
    Next,
    Prev,
    Seek(f64),
    VolumeDelta(i64),
    ToggleShuffle,
    CycleRepeat,
    PlayQueue { tracks: Vec<Track>, start_idx: usize },
}

pub enum SyncRole {
    Host(SyncHost),
    Follower(SyncClient),
}

pub struct SyncHost {
    clients: Arc<Mutex<Vec<UnixStream>>>,
    client_count: Arc<AtomicUsize>,
    cmd_rx: Receiver<SyncCmd>,
}

impl SyncHost {
    pub fn try_bind() -> Option<Self> {
        let path = socket_path();
        if path.exists() {
            // If someone is already listening, don't steal their socket
            if UnixStream::connect(&path).is_ok() {
                return None;
            }
            let _ = std::fs::remove_file(&path);
        }
        let listener = UnixListener::bind(&path).ok()?;
        let clients: Arc<Mutex<Vec<UnixStream>>> = Arc::new(Mutex::new(Vec::new()));
        let client_count = Arc::new(AtomicUsize::new(0));
        let (cmd_tx, cmd_rx) = mpsc::channel::<SyncCmd>();

        let clients_acc = Arc::clone(&clients);
        let count_acc = Arc::clone(&client_count);
        thread::spawn(move || {
            for incoming in listener.incoming() {
                let Ok(stream) = incoming else {
                    continue;
                };
                let _ = stream.set_write_timeout(Some(Duration::from_millis(80)));
                let Ok(reader_stream) = stream.try_clone() else {
                    continue;
                };
                if let Ok(mut list) = clients_acc.lock() {
                    list.push(stream);
                    count_acc.store(list.len(), Ordering::Relaxed);
                }
                let tx = cmd_tx.clone();
                let count_drop = Arc::clone(&count_acc);
                thread::spawn(move || {
                    let reader = BufReader::new(reader_stream);
                    for line in reader.lines().map_while(Result::ok) {
                        if let Ok(cmd) = serde_json::from_str::<SyncCmd>(&line) {
                            let _ = tx.send(cmd);
                        }
                    }
                    // Client disconnected; stale writer will be pruned on next broadcast
                    let cur = count_drop.load(Ordering::Relaxed);
                    if cur > 0 {
                        count_drop.store(cur - 1, Ordering::Relaxed);
                    }
                });
            }
        });

        Some(Self {
            clients,
            client_count,
            cmd_rx,
        })
    }

    pub fn poll_cmds(&self) -> Vec<SyncCmd> {
        let mut out = Vec::new();
        while let Ok(cmd) = self.cmd_rx.try_recv() {
            out.push(cmd);
        }
        out
    }

    pub fn broadcast(&self, state: &SyncState) {
        let Ok(mut list) = self.clients.lock() else {
            return;
        };
        if list.is_empty() {
            return;
        }
        let Ok(mut payload) = serde_json::to_vec(state) else {
            return;
        };
        payload.push(b'\n');
        list.retain_mut(|stream| stream.write_all(&payload).is_ok());
        self.client_count.store(list.len(), Ordering::Relaxed);
    }

    pub fn follower_count(&self) -> usize {
        self.client_count.load(Ordering::Relaxed)
    }
}

impl Drop for SyncHost {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(socket_path());
    }
}

pub struct SyncClient {
    writer: Sender<SyncCmd>,
    state_rx: Receiver<SyncState>,
    pub connected: Arc<std::sync::atomic::AtomicBool>,
}

impl SyncClient {
    pub fn try_connect() -> Option<Self> {
        let stream = UnixStream::connect(socket_path()).ok()?;
        let _ = stream.set_write_timeout(Some(Duration::from_millis(120)));
        let mut write_stream = stream.try_clone().ok()?;
        let (state_tx, state_rx) = mpsc::channel::<SyncState>();
        let (cmd_tx, cmd_rx) = mpsc::channel::<SyncCmd>();
        let connected = Arc::new(std::sync::atomic::AtomicBool::new(true));

        let conn_r = Arc::clone(&connected);
        thread::spawn(move || {
            let reader = BufReader::new(stream);
            for line in reader.lines().map_while(Result::ok) {
                if let Ok(state) = serde_json::from_str::<SyncState>(&line) {
                    if state_tx.send(state).is_err() {
                        break;
                    }
                }
            }
            conn_r.store(false, Ordering::Relaxed);
        });

        let conn_w = Arc::clone(&connected);
        thread::spawn(move || {
            while let Ok(cmd) = cmd_rx.recv() {
                if let Ok(mut bytes) = serde_json::to_vec(&cmd) {
                    bytes.push(b'\n');
                    if write_stream.write_all(&bytes).is_err() {
                        conn_w.store(false, Ordering::Relaxed);
                        break;
                    }
                }
            }
        });

        Some(Self {
            writer: cmd_tx,
            state_rx,
            connected,
        })
    }

    pub fn send(&self, cmd: SyncCmd) {
        let _ = self.writer.send(cmd);
    }

    pub fn latest_state(&self) -> Option<SyncState> {
        let mut latest = None;
        while let Ok(s) = self.state_rx.try_recv() {
            latest = Some(s);
        }
        latest
    }
}

pub fn connect_or_host() -> Option<SyncRole> {
    if let Some(client) = SyncClient::try_connect() {
        Some(SyncRole::Follower(client))
    } else {
        SyncHost::try_bind().map(SyncRole::Host)
    }
}
