use crate::config::Track;
use std::collections::HashMap;
use std::sync::mpsc::{self, Receiver, Sender};
use std::sync::{Arc, Mutex};
use zbus::blocking::connection::Builder;
use zbus::interface;
use zbus::zvariant::{ObjectPath, OwnedValue, Value};

const BUS_NAME: &str = "org.mpris.MediaPlayer2.swingmusic-tui";
const OBJECT_PATH: &str = "/org/mpris/MediaPlayer2";
const NO_TRACK_PATH: &str = "/org/mpris/MediaPlayer2/TrackList/NoTrack";

#[derive(Debug, Clone)]
pub enum MprisCmd {
    Play,
    Pause,
    PlayPause,
    Stop,
    Next,
    Previous,
    Seek(f64),        // relative seconds
    SetPosition(f64), // absolute seconds
    SetVolume(f64),   // 0.0..=1.3
    SetShuffle(bool),
    SetLoopStatus(String), // "None" | "Playlist" | "Track"
    Quit,
}

#[derive(Debug, Clone, PartialEq)]
pub struct MprisState {
    pub playback_status: String, // "Playing" | "Paused" | "Stopped"
    pub track_id: String,
    pub title: String,
    pub artist: String,
    pub album: String,
    pub art_url: String,
    pub duration_us: i64,
    pub position_us: i64,
    pub volume: f64,
    pub shuffle: bool,
    pub loop_status: String, // "None" | "Playlist" | "Track"
    pub can_go_next: bool,
    pub can_go_previous: bool,
}

impl Default for MprisState {
    fn default() -> Self {
        Self {
            playback_status: "Stopped".to_string(),
            track_id: NO_TRACK_PATH.to_string(),
            title: String::new(),
            artist: String::new(),
            album: String::new(),
            art_url: String::new(),
            duration_us: 0,
            position_us: 0,
            volume: 1.0,
            shuffle: false,
            loop_status: "None".to_string(),
            can_go_next: false,
            can_go_previous: false,
        }
    }
}

impl MprisState {
    pub fn from_player(
        track: Option<&Track>,
        art_url: String,
        playing: bool,
        paused: bool,
        position_s: f64,
        duration_s: f64,
        volume_pct: i64,
        shuffle: bool,
        repeat: &str,
        queue_len: usize,
        queue_idx: usize,
    ) -> Self {
        let playback_status = if !playing {
            "Stopped"
        } else if paused {
            "Paused"
        } else {
            "Playing"
        }
        .to_string();

        let loop_status = match repeat {
            "all" => "Playlist",
            "one" => "Track",
            _ => "None",
        }
        .to_string();

        let (track_id, title, artist, album, dur) = match track {
            Some(t) => {
                let clean: String = t
                    .trackhash
                    .chars()
                    .filter(|c| c.is_ascii_alphanumeric() || *c == '_')
                    .collect();
                let id = if clean.is_empty() {
                    "/org/mpris/MediaPlayer2/Track/0".to_string()
                } else {
                    format!("/org/mpris/MediaPlayer2/Track/{clean}")
                };
                (
                    id,
                    t.title.clone(),
                    t.artists.clone(),
                    t.album.clone(),
                    if duration_s > 0.0 {
                        duration_s
                    } else {
                        t.duration
                    },
                )
            }
            None => (
                NO_TRACK_PATH.to_string(),
                String::new(),
                String::new(),
                String::new(),
                0.0,
            ),
        };

        let can_go_next = queue_len > 0 && (queue_idx + 1 < queue_len || repeat == "all");
        let can_go_previous = queue_len > 0;

        Self {
            playback_status,
            track_id,
            title,
            artist,
            album,
            art_url,
            duration_us: (dur.max(0.0) * 1_000_000.0) as i64,
            position_us: (position_s.max(0.0) * 1_000_000.0) as i64,
            volume: (volume_pct as f64 / 100.0).clamp(0.0, 1.3),
            shuffle,
            loop_status,
            can_go_next,
            can_go_previous,
        }
    }
}

struct RootIface {
    tx: Sender<MprisCmd>,
}

#[interface(name = "org.mpris.MediaPlayer2")]
impl RootIface {
    fn raise(&self) {}

    fn quit(&self) {
        let _ = self.tx.send(MprisCmd::Quit);
    }

    #[zbus(property)]
    fn can_quit(&self) -> bool {
        true
    }

    #[zbus(property)]
    fn can_raise(&self) -> bool {
        false
    }

    #[zbus(property)]
    fn has_track_list(&self) -> bool {
        false
    }

    #[zbus(property)]
    fn identity(&self) -> &str {
        "Swing Music TUI"
    }

    #[zbus(property)]
    fn desktop_entry(&self) -> &str {
        "swingmusic-tui"
    }

    #[zbus(property)]
    fn supported_uri_schemes(&self) -> Vec<String> {
        vec!["http".to_string(), "https".to_string(), "file".to_string()]
    }

    #[zbus(property)]
    fn supported_mime_types(&self) -> Vec<String> {
        vec![
            "audio/mpeg".to_string(),
            "audio/flac".to_string(),
            "audio/ogg".to_string(),
            "audio/mp4".to_string(),
        ]
    }
}

struct PlayerIface {
    state: Arc<Mutex<MprisState>>,
    tx: Sender<MprisCmd>,
}

fn build_metadata(st: &MprisState) -> HashMap<String, OwnedValue> {
    let mut map = HashMap::new();
    let tid = ObjectPath::try_from(st.track_id.as_str())
        .or_else(|_| ObjectPath::try_from(NO_TRACK_PATH))
        .unwrap();
    if let Ok(v) = OwnedValue::try_from(Value::from(tid)) {
        map.insert("mpris:trackid".to_string(), v);
    }
    if st.track_id == NO_TRACK_PATH {
        return map;
    }
    let _ = map.insert(
        "mpris:length".to_string(),
        OwnedValue::from(st.duration_us),
    );
    if !st.title.is_empty() {
        if let Ok(v) = OwnedValue::try_from(Value::from(st.title.as_str())) {
            map.insert("xesam:title".to_string(), v);
        }
    }
    if !st.artist.is_empty() {
        let artists: Vec<String> = vec![st.artist.clone()];
        if let Ok(v) = OwnedValue::try_from(Value::from(artists)) {
            map.insert("xesam:artist".to_string(), v);
        }
    }
    if !st.album.is_empty() {
        if let Ok(v) = OwnedValue::try_from(Value::from(st.album.as_str())) {
            map.insert("xesam:album".to_string(), v);
        }
    }
    if !st.art_url.is_empty() {
        if let Ok(v) = OwnedValue::try_from(Value::from(st.art_url.as_str())) {
            map.insert("mpris:artUrl".to_string(), v);
        }
    }
    map
}

#[interface(name = "org.mpris.MediaPlayer2.Player")]
impl PlayerIface {
    fn next(&self) {
        let _ = self.tx.send(MprisCmd::Next);
    }

    fn previous(&self) {
        let _ = self.tx.send(MprisCmd::Previous);
    }

    fn pause(&self) {
        let _ = self.tx.send(MprisCmd::Pause);
    }

    fn play_pause(&self) {
        let _ = self.tx.send(MprisCmd::PlayPause);
    }

    fn stop(&self) {
        let _ = self.tx.send(MprisCmd::Stop);
    }

    fn play(&self) {
        let _ = self.tx.send(MprisCmd::Play);
    }

    fn seek(&self, offset: i64) {
        let _ = self.tx.send(MprisCmd::Seek(offset as f64 / 1_000_000.0));
    }

    fn set_position(&self, _track_id: ObjectPath<'_>, position: i64) {
        let _ = self
            .tx
            .send(MprisCmd::SetPosition((position.max(0) as f64) / 1_000_000.0));
    }

    fn open_uri(&self, _uri: &str) {}

    #[zbus(property)]
    fn playback_status(&self) -> String {
        self.state.lock().unwrap().playback_status.clone()
    }

    #[zbus(property)]
    fn loop_status(&self) -> String {
        self.state.lock().unwrap().loop_status.clone()
    }

    #[zbus(property)]
    fn set_loop_status(&self, status: String) {
        let _ = self.tx.send(MprisCmd::SetLoopStatus(status));
    }

    #[zbus(property)]
    fn rate(&self) -> f64 {
        1.0
    }

    #[zbus(property)]
    fn set_rate(&self, _rate: f64) {}

    #[zbus(property)]
    fn shuffle(&self) -> bool {
        self.state.lock().unwrap().shuffle
    }

    #[zbus(property)]
    fn set_shuffle(&self, shuffle: bool) {
        let _ = self.tx.send(MprisCmd::SetShuffle(shuffle));
    }

    #[zbus(property)]
    fn metadata(&self) -> HashMap<String, OwnedValue> {
        let st = self.state.lock().unwrap().clone();
        build_metadata(&st)
    }

    #[zbus(property)]
    fn volume(&self) -> f64 {
        self.state.lock().unwrap().volume
    }

    #[zbus(property)]
    fn set_volume(&self, volume: f64) {
        let _ = self.tx.send(MprisCmd::SetVolume(volume.clamp(0.0, 1.3)));
    }

    #[zbus(property)]
    fn position(&self) -> i64 {
        self.state.lock().unwrap().position_us
    }

    #[zbus(property)]
    fn minimum_rate(&self) -> f64 {
        1.0
    }

    #[zbus(property)]
    fn maximum_rate(&self) -> f64 {
        1.0
    }

    #[zbus(property)]
    fn can_go_next(&self) -> bool {
        self.state.lock().unwrap().can_go_next
    }

    #[zbus(property)]
    fn can_go_previous(&self) -> bool {
        self.state.lock().unwrap().can_go_previous
    }

    #[zbus(property)]
    fn can_play(&self) -> bool {
        true
    }

    #[zbus(property)]
    fn can_pause(&self) -> bool {
        true
    }

    #[zbus(property)]
    fn can_seek(&self) -> bool {
        true
    }

    #[zbus(property)]
    fn can_control(&self) -> bool {
        true
    }
}

pub struct MprisHandle {
    state: Arc<Mutex<MprisState>>,
    pub rx: Receiver<MprisCmd>,
    notify_tx: Sender<()>,
    last_emitted: MprisState,
}

impl MprisHandle {
    pub fn start() -> Option<Self> {
        let state = Arc::new(Mutex::new(MprisState::default()));
        let (cmd_tx, cmd_rx) = mpsc::channel();
        let (notify_tx, notify_rx) = mpsc::channel();
        let thread_state = Arc::clone(&state);

        std::thread::Builder::new()
            .name("sw-tui-mpris".to_string())
            .spawn(move || {
                let conn = match Builder::session() {
                    Ok(b) => b,
                    Err(_) => return,
                };
                let conn = match conn
                    .serve_at(OBJECT_PATH, RootIface { tx: cmd_tx.clone() })
                    .and_then(|b| {
                        b.serve_at(
                            OBJECT_PATH,
                            PlayerIface {
                                state: Arc::clone(&thread_state),
                                tx: cmd_tx,
                            },
                        )
                    })
                    .and_then(|b| b.build())
                {
                    Ok(c) => c,
                    Err(_) => return,
                };

                let pid = std::process::id();
                if conn.request_name(BUS_NAME).is_err() {
                    let alt = format!("{BUS_NAME}.{pid}");
                    let _ = conn.request_name(alt.as_str());
                }

                // Wait for state change notifications and emit PropertiesChanged
                while notify_rx.recv().is_ok() {
                    if let Ok(iface_ref) =
                        conn.object_server().interface::<_, PlayerIface>(OBJECT_PATH)
                    {
                        let emitter = iface_ref.signal_emitter();
                        let st = thread_state.lock().unwrap().clone();
                        let iface = iface_ref.get();
                        let _ = iface.playback_status_changed(emitter);
                        let _ = iface.metadata_changed(emitter);
                        let _ = iface.volume_changed(emitter);
                        let _ = iface.shuffle_changed(emitter);
                        let _ = iface.loop_status_changed(emitter);
                        let _ = iface.can_go_next_changed(emitter);
                        let _ = iface.can_go_previous_changed(emitter);
                        let _ = st;
                    }
                }
            })
            .ok()?;

        Some(Self {
            state,
            rx: cmd_rx,
            notify_tx,
            last_emitted: MprisState::default(),
        })
    }

    pub fn update(&mut self, next: MprisState) {
        let pos_only = next.playback_status == self.last_emitted.playback_status
            && next.track_id == self.last_emitted.track_id
            && next.title == self.last_emitted.title
            && next.artist == self.last_emitted.artist
            && next.album == self.last_emitted.album
            && next.art_url == self.last_emitted.art_url
            && next.duration_us == self.last_emitted.duration_us
            && (next.volume - self.last_emitted.volume).abs() < 0.005
            && next.shuffle == self.last_emitted.shuffle
            && next.loop_status == self.last_emitted.loop_status
            && next.can_go_next == self.last_emitted.can_go_next
            && next.can_go_previous == self.last_emitted.can_go_previous;

        if let Ok(mut guard) = self.state.lock() {
            *guard = next.clone();
        }
        if !pos_only {
            self.last_emitted = next;
            let _ = self.notify_tx.send(());
        }
    }
}
