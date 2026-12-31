use crate::config::{config_dir, Track};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::fs;
use std::io::Read;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ClipEntry {
    pub url: String,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub offset: f64,
    #[serde(default)]
    pub video_id: String,
    #[serde(default)]
    pub verified: bool,
    #[serde(default)]
    pub synced: bool,
}

#[derive(Debug, Clone)]
pub struct ClipResult {
    pub video_id: String,
    pub title: String,
    pub channel: String,
    pub duration: f64,
}

impl ClipResult {
    pub fn url(&self) -> String {
        format!("https://www.youtube.com/watch?v={}", self.video_id)
    }
}

fn clips_file() -> PathBuf {
    config_dir().join("clips.json")
}

fn cookies_file() -> PathBuf {
    config_dir().join("cookies.txt")
}

static CACHE_LOCK: Mutex<()> = Mutex::new(());

fn read_cache() -> BTreeMap<String, ClipEntry> {
    if let Ok(raw) = fs::read_to_string(clips_file()) {
        if let Ok(map) = serde_json::from_str::<BTreeMap<String, ClipEntry>>(&raw) {
            return map;
        }
    }
    BTreeMap::new()
}

fn write_cache(map: &BTreeMap<String, ClipEntry>) {
    let dir = config_dir();
    let _ = fs::create_dir_all(&dir);
    let path = clips_file();
    if let Ok(raw) = serde_json::to_string_pretty(map) {
        let tmp = path.with_extension("json.tmp");
        if fs::write(&tmp, raw).is_ok() {
            let _ = fs::rename(&tmp, &path);
        }
    }
}

pub fn get_cached(trackhash: &str) -> Option<ClipEntry> {
    read_cache().get(trackhash).cloned()
}

pub fn put_cached(trackhash: &str, entry: ClipEntry) {
    let _g = CACHE_LOCK.lock().ok();
    let mut map = read_cache();
    map.insert(trackhash.to_string(), entry);
    write_cache(&map);
}

pub fn remove_cached(trackhash: &str) {
    let _g = CACHE_LOCK.lock().ok();
    let mut map = read_cache();
    if map.remove(trackhash).is_some() {
        write_cache(&map);
    }
}

pub fn format_offset(seconds: f64) -> String {
    let sign = if seconds >= 0.0 { "+" } else { "−" };
    format!("{sign}{:.1}s", seconds.abs())
}

fn has_cmd(name: &str) -> bool {
    Command::new("which")
        .arg(name)
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map(|s| s.success())
        .unwrap_or(false)
}

fn ytdlp_base_args() -> Vec<String> {
    let mut args = vec!["--no-warnings".to_string()];
    if has_cmd("deno") {
        args.push("--js-runtimes".to_string());
        args.push("deno".to_string());
    }
    let cf = cookies_file();
    if cf.exists() {
        args.push("--cookies".to_string());
        args.push(cf.to_string_lossy().to_string());
    }
    args
}

fn clean_title(title: &str) -> String {
    let mut out = String::with_capacity(title.len());
    let mut depth = 0i32;
    let mut buf = String::new();
    for ch in title.chars() {
        match ch {
            '(' | '[' | '{' => {
                if depth == 0 {
                    buf.clear();
                }
                depth += 1;
                buf.push(ch);
            }
            ')' | ']' | '}' if depth > 0 => {
                depth -= 1;
                buf.push(ch);
                if depth == 0 {
                    let bl = buf.to_lowercase();
                    let noise = ["remaster", "explicit", "album version", "deluxe", "mono", "stereo", "clean", "edit"]
                        .iter()
                        .any(|w| bl.contains(w));
                    if !noise {
                        out.push_str(&buf);
                    }
                    buf.clear();
                }
            }
            _ => {
                if depth > 0 {
                    buf.push(ch);
                } else {
                    out.push(ch);
                }
            }
        }
    }
    if depth > 0 {
        out.push_str(&buf);
    }
    out.split_whitespace().collect::<Vec<_>>().join(" ")
}

fn score_result(r: &ClipResult, title: &str, artists: &str, duration: f64) -> f64 {
    let t = r.title.to_lowercase();
    let ch = r.channel.to_lowercase();
    let title_l = title.to_lowercase();
    let mut score = 0.0;

    if t.contains("official music video") || t.contains("official video") {
        score += 4.0;
    } else if t.contains("music video") || t.contains("[video]") || t.contains("(video)") || t.contains("videoclip") {
        score += 3.0;
    }
    if t.contains("vevo") || ch.trim_end().ends_with("vevo") {
        score += 2.0;
    }
    if t.contains("official") || ch.contains("official") {
        score += 1.0;
    }
    if ch.contains("topic") {
        score -= 5.0;
    }
    for (w, p) in [
        ("lyric", -4.0),
        ("audio", -4.0),
        ("visuali", -4.0),
        ("album cover", -4.0),
        ("art track", -4.0),
        ("slideshow", -3.0),
        ("wallpaper", -3.0),
        ("static", -3.0),
        ("1 hour", -5.0),
        ("full album", -5.0),
        ("slowed", -3.0),
        ("reverb", -3.0),
        ("nightcore", -3.0),
        ("8d", -3.0),
    ] {
        if t.contains(w) {
            score += p;
        }
    }
    for (w, p) in [
        ("amv", -6.0),
        ("gmv", -6.0),
        ("mmv", -6.0),
        ("anime", -5.0),
        ("fan video", -4.0),
        ("fan-made", -4.0),
        ("fanmade", -4.0),
        ("tribute", -3.0),
    ] {
        if !title_l.contains(w) && t.split(|c: char| !c.is_alphanumeric()).any(|tok| tok == w) {
            score += p;
        }
    }
    let primary_artist = artists.split(',').next().unwrap_or("").trim().to_lowercase();
    if !primary_artist.is_empty() && ch.contains(&primary_artist) && !ch.contains("topic") {
        score += 1.5;
    }
    if t.contains("cover") && !primary_artist.is_empty() && !ch.contains(&primary_artist) {
        score -= 2.0;
    }
    if t.contains("live") && !title_l.contains("live") {
        score -= 2.0;
    }
    if duration > 0.0 && r.duration > 0.0 {
        let diff = (r.duration - duration).abs();
        if diff <= 15.0 {
            score += 2.0;
        } else if diff <= 40.0 {
            score += 1.0;
        } else if diff > 150.0 {
            score -= 3.0;
        }
    }
    score
}

pub fn search(query: &str, limit: usize) -> Vec<ClipResult> {
    let mut cmd = Command::new("yt-dlp");
    for a in ytdlp_base_args() {
        cmd.arg(a);
    }
    cmd.args([
        "--flat-playlist",
        "--skip-download",
        "--print",
        "%(id)s\t%(title)s\t%(channel)s\t%(duration)s",
        &format!("ytsearch{limit}:{query}"),
    ]);
    let Ok(out) = cmd.output() else {
        return Vec::new();
    };
    let stdout = String::from_utf8_lossy(&out.stdout);
    let mut results = Vec::new();
    for line in stdout.lines() {
        let parts: Vec<&str> = line.split('\t').collect();
        if parts.len() < 2 {
            continue;
        }
        let id = parts[0].trim();
        if id.len() != 11 {
            continue;
        }
        let title = parts[1].trim().to_string();
        let channel = parts.get(2).map(|s| s.trim().to_string()).unwrap_or_default();
        let duration = parts
            .get(3)
            .and_then(|s| s.trim().parse::<f64>().ok())
            .unwrap_or(0.0);
        results.push(ClipResult {
            video_id: id.to_string(),
            title,
            channel,
            duration,
        });
    }
    results
}

fn rank(mut results: Vec<ClipResult>, title: &str, artists: &str, duration: f64) -> Vec<ClipResult> {
    results.sort_by(|a, b| {
        let sa = score_result(a, title, artists, duration);
        let sb = score_result(b, title, artists, duration);
        sb.total_cmp(&sa)
    });
    results
}

pub fn resolve_stream(url: &str) -> Result<String, String> {
    let mut cmd = Command::new("yt-dlp");
    for a in ytdlp_base_args() {
        cmd.arg(a);
    }
    cmd.args([
        "--no-playlist",
        "-f",
        "bv*[protocol*=m3u8][height<=480]/bv*[protocol*=m3u8]/bv*[height<=480][ext=mp4]/bv*[height<=480]/b[height<=480]",
        "-g",
        url,
    ]);
    let out = cmd.output().map_err(|e| format!("yt-dlp failed: {e}"))?;
    if !out.status.success() {
        let err = String::from_utf8_lossy(&out.stderr);
        return Err(err.lines().last().unwrap_or("yt-dlp failed").to_string());
    }
    for line in String::from_utf8_lossy(&out.stdout).lines() {
        let s = line.trim();
        if s.starts_with("http://") || s.starts_with("https://") {
            return Ok(s.to_string());
        }
    }
    Err("yt-dlp returned no video URL".to_string())
}

pub fn resolve_audio(url: &str) -> Result<String, String> {
    let mut cmd = Command::new("yt-dlp");
    for a in ytdlp_base_args() {
        cmd.arg(a);
    }
    cmd.args(["--no-playlist", "-f", "ba/b", "-g", url]);
    let out = cmd.output().map_err(|e| format!("yt-dlp audio failed: {e}"))?;
    if !out.status.success() {
        return Err("yt-dlp audio failed".to_string());
    }
    for line in String::from_utf8_lossy(&out.stdout).lines() {
        let s = line.trim();
        if s.starts_with("http://") || s.starts_with("https://") {
            return Ok(s.to_string());
        }
    }
    Err("yt-dlp returned no audio URL".to_string())
}

fn grab_gray_frame(stream: &str, at: f64) -> Option<Vec<u8>> {
    let out = Command::new("ffmpeg")
        .args([
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            &format!("{:.3}", at.max(0.0)),
            "-i",
            stream,
            "-frames:v",
            "1",
            "-vf",
            "scale=64:64,format=gray",
            "-f",
            "rawvideo",
            "pipe:1",
        ])
        .output()
        .ok()?;
    if !out.status.success() || out.stdout.len() < 4096 {
        return None;
    }
    Some(out.stdout[..4096].to_vec())
}

fn looks_static(stream: &str, duration: f64) -> Option<bool> {
    let span = if duration > 20.0 { duration } else { 120.0 };
    let a = grab_gray_frame(stream, span * 0.25)?;
    let b = grab_gray_frame(stream, span * 0.7)?;
    let sum: f64 = a
        .iter()
        .zip(b.iter())
        .map(|(x, y)| (*x as i32 - *y as i32).abs() as f64)
        .sum();
    Some((sum / a.len() as f64) < 2.0)
}

const ENV_RATE: u32 = 1000;
const ENV_WINDOW: usize = 100; // 10 values per second
const ENV_SCALE: f64 = 10.0;

fn envelope(stream: &str, seconds: f64, headers: &str) -> Vec<f64> {
    let mut cmd = Command::new("ffmpeg");
    cmd.args(["-nostdin", "-hide_banner", "-loglevel", "error"]);
    if !headers.is_empty() && stream.starts_with("http") {
        cmd.args(["-headers", headers]);
    }
    cmd.args([
        "-t",
        &format!("{seconds:.1}"),
        "-i",
        stream,
        "-vn",
        "-ac",
        "1",
        "-ar",
        &ENV_RATE.to_string(),
        "-f",
        "s16le",
        "pipe:1",
    ]);
    let Ok(out) = cmd.output() else {
        return Vec::new();
    };
    let data = &out.stdout;
    let samples: Vec<f64> = data
        .chunks_exact(2)
        .map(|c| i16::from_le_bytes([c[0], c[1]]) as f64)
        .collect();
    let mut vals = Vec::with_capacity(samples.len() / ENV_WINDOW);
    for chunk in samples.chunks_exact(ENV_WINDOW) {
        let energy: f64 = chunk.iter().map(|v| v * v).sum::<f64>() / ENV_WINDOW as f64;
        vals.push(energy.sqrt());
    }
    vals
}

/// Cross-correlates the loudness envelope of the YouTube video vs the song
/// (exact same algorithm as Python `clips.py`) to detect the video's intro lead-in.
pub fn estimate_offset(
    video_url: &str,
    song_source: &str,
    duration: f64,
    song_headers: &str,
) -> Option<f64> {
    let video_audio = resolve_audio(video_url).ok()?;
    let song_seconds = if duration > 10.0 {
        duration.min(30.0)
    } else {
        30.0
    };
    let song = envelope(song_source, song_seconds, song_headers);
    if song.len() < 80 {
        return None;
    }
    let video = envelope(&video_audio, song_seconds + 45.0, "");
    if video.len() < song.len() + 10 {
        return None;
    }
    let count = song.len();
    let mean = song.iter().sum::<f64>() / count as f64;
    let mut centred: Vec<f64> = song.iter().map(|v| v - mean).collect();
    let norm = centred.iter().map(|v| v * v).sum::<f64>().sqrt();
    if norm <= 1e-9 {
        return None;
    }
    for v in &mut centred {
        *v /= norm;
    }
    let mut best_lag: Option<usize> = None;
    let mut best_score = -2.0f64;
    for lag in 0..=(video.len() - count) {
        let win = &video[lag..lag + count];
        let wmean = win.iter().sum::<f64>() / count as f64;
        let mut num = 0.0;
        let mut den = 0.0;
        for (val, &r) in win.iter().zip(centred.iter()) {
            let d = val - wmean;
            num += d * r;
            den += d * d;
        }
        if den <= 1e-9 {
            continue;
        }
        let score = num / den.sqrt();
        if score > best_score {
            best_score = score;
            best_lag = Some(lag);
        }
    }
    let lag = best_lag?;
    if best_score < 0.45 {
        return None;
    }
    Some((lag as f64 / ENV_SCALE * 10.0).round() / 10.0)
}

/// Full prepare pipeline: cache check -> ranked search -> reject static covers -> audio-fingerprint sync!
/// Returns (entry, resolved_video_stream_url).
pub fn prepare_and_resolve(
    track: &Track,
    song_source: &str,
    song_headers: &str,
) -> Result<(ClipEntry, String), String> {
    let key = &track.trackhash;
    let mut entry_opt = get_cached(key);
    let mut stream_url = String::new();

    if entry_opt.is_none() {
        let base_q = format!("{} {}", track.artists, clean_title(&track.title));
        let mut results = rank(search(&base_q, 10), &track.title, &track.artists, track.duration);
        if results
            .first()
            .map(|r| score_result(r, &track.title, &track.artists, track.duration) < 1.0)
            .unwrap_or(false)
        {
            let extra = search(&format!("{base_q} official video"), 10);
            for e in extra {
                if !results.iter().any(|x| x.video_id == e.video_id) {
                    results.push(e);
                }
            }
            results = rank(results, &track.title, &track.artists, track.duration);
        }
        if results.is_empty() {
            return Err("No YouTube clip found".to_string());
        }
        let mut chosen = results[0].clone();
        let mut verified = false;
        for cand in results.iter().take(4) {
            if let Ok(s) = resolve_stream(&cand.url()) {
                let dur = if track.duration > 0.0 {
                    track.duration
                } else {
                    cand.duration
                };
                if looks_static(&s, dur) == Some(true) {
                    continue;
                }
                chosen = cand.clone();
                stream_url = s;
                verified = true;
                break;
            }
        }
        let entry = ClipEntry {
            url: chosen.url(),
            title: chosen.title,
            offset: 0.0,
            video_id: chosen.video_id,
            verified,
            synced: false,
        };
        put_cached(key, entry.clone());
        entry_opt = Some(entry);
    }

    let mut entry = entry_opt.unwrap();
    if stream_url.is_empty() {
        stream_url = resolve_stream(&entry.url)?;
    }

    if !entry.verified {
        if looks_static(&stream_url, track.duration) == Some(true) {
            remove_cached(key);
            return Err("Cached video was static art — try again".to_string());
        }
        entry.verified = true;
        put_cached(key, entry.clone());
    }

    if !entry.synced {
        if entry.offset < 1.0 && !song_source.is_empty() {
            if let Some(est) = estimate_offset(&entry.url, song_source, track.duration, song_headers) {
                entry.offset = est;
            }
        }
        entry.synced = true;
        put_cached(key, entry.clone());
    }

    Ok((entry, stream_url))
}

/// Active inline ffmpeg frame streamer running in a background thread.
pub struct InlineClip {
    pub stop: Arc<AtomicBool>,
    child: Arc<Mutex<Option<Child>>>,
}

impl InlineClip {
    pub fn spawn<F>(stream_url: String, start_sec: f64, width: u32, height: u32, on_frame: F) -> Self
    where
        F: Fn(Vec<u8>) + Send + 'static,
    {
        let stop = Arc::new(AtomicBool::new(false));
        let child_slot: Arc<Mutex<Option<Child>>> = Arc::new(Mutex::new(None));
        let stop_c = Arc::clone(&stop);
        let child_c = Arc::clone(&child_slot);

        thread::spawn(move || {
            let w = width.clamp(120, 1920);
            let h = height.clamp(80, 1080);
            let Ok(mut child) = Command::new("ffmpeg")
                .args([
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-reconnect",
                    "1",
                    "-reconnect_streamed",
                    "1",
                    "-reconnect_delay_max",
                    "2",
                    "-rw_timeout",
                    "5000000",
                    "-fflags",
                    "nobuffer",
                    "-flags",
                    "low_delay",
                    "-re",
                    "-ss",
                    &format!("{:.2}", start_sec.max(0.0)),
                    "-i",
                    &stream_url,
                    "-an",
                    "-vf",
                    &format!("fps=20,scale={w}:{h}:force_original_aspect_ratio=decrease"),
                    "-q:v",
                    "6",
                    "-f",
                    "image2pipe",
                    "-vcodec",
                    "mjpeg",
                    "pipe:1",
                ])
                .stdout(Stdio::piped())
                .stderr(Stdio::null())
                .spawn()
            else {
                return;
            };
            let Some(mut stdout) = child.stdout.take() else {
                let _ = child.kill();
                return;
            };
            if let Ok(mut slot) = child_c.lock() {
                *slot = Some(child);
            }

            let mut buf: Vec<u8> = Vec::with_capacity(64 * 1024);
            let mut chunk = [0u8; 8192];
            while !stop_c.load(Ordering::Relaxed) {
                match stdout.read(&mut chunk) {
                    Ok(0) | Err(_) => break,
                    Ok(n) => {
                        buf.extend_from_slice(&chunk[..n]);
                        loop {
                            let Some(start) = buf.windows(2).position(|w| w == [0xFF, 0xD8]) else {
                                if buf.len() > 2 {
                                    buf.drain(..buf.len() - 1);
                                }
                                break;
                            };
                            if start > 0 {
                                buf.drain(..start);
                            }
                            let Some(rel_end) = buf[2..].windows(2).position(|w| w == [0xFF, 0xD9]) else {
                                break;
                            };
                            let end = 2 + rel_end + 2;
                            let frame = buf.drain(..end).collect::<Vec<u8>>();
                            on_frame(frame);
                        }
                    }
                }
            }
            if let Ok(mut slot) = child_c.lock() {
                if let Some(mut c) = slot.take() {
                    let _ = c.kill();
                    let _ = c.wait();
                }
            }
        });

        Self {
            stop,
            child: child_slot,
        }
    }

    pub fn kill(&self) {
        self.stop.store(true, Ordering::Relaxed);
        if let Ok(mut slot) = self.child.lock() {
            if let Some(mut c) = slot.take() {
                let _ = c.kill();
            }
        }
    }
}
