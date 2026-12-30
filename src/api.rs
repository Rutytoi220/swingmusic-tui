use crate::config::{Album, Artist, Playlist, Track};
use serde_json::Value;
use std::time::Duration;

#[derive(Clone)]
pub struct ArtistPage {
    pub artist: Artist,
    pub tracks: Vec<Track>,
    pub albums: Vec<Album>,
    pub singles: Vec<Album>,
}

#[derive(Clone)]
pub struct TopSearchResult {
    pub artists: Vec<Artist>,
    pub albums: Vec<Album>,
    pub tracks: Vec<Track>,
}

#[derive(Clone)]
pub struct ApiClient {
    pub base_url: String,
    pub token: String,
}

impl ApiClient {
    pub fn new(base_url: String, token: String) -> Self {
        Self {
            base_url: base_url.trim_end_matches('/').to_string(),
            token,
        }
    }

    fn agent(&self, timeout_secs: u64) -> ureq::Agent {
        ureq::AgentBuilder::new()
            .timeout(Duration::from_secs(timeout_secs))
            .build()
    }

    fn get_json(&self, path: &str, timeout_secs: u64) -> Result<Value, String> {
        let url = format!("{}{path}", self.base_url);
        let auth = format!("Bearer {}", self.token);
        let resp = self
            .agent(timeout_secs)
            .get(&url)
            .set("Authorization", &auth)
            .call()
            .map_err(|e| e.to_string())?;
        resp.into_json::<Value>().map_err(|e| e.to_string())
    }

    fn post_json(&self, path: &str, body: Value, timeout_secs: u64) -> Result<Value, String> {
        let url = format!("{}{path}", self.base_url);
        let auth = format!("Bearer {}", self.token);
        let resp = self
            .agent(timeout_secs)
            .post(&url)
            .set("Authorization", &auth)
            .send_json(body)
            .map_err(|e| e.to_string())?;
        resp.into_json::<Value>().map_err(|e| e.to_string())
    }

    pub fn check_auth_multi(&self, urls: &[String]) -> (bool, String, String) {
        if urls.is_empty() || self.token.is_empty() {
            return (false, self.base_url.clone(), "Offline".to_string());
        }
        let handles: Vec<_> = urls
            .iter()
            .cloned()
            .map(|u| {
                let tok = self.token.clone();
                std::thread::spawn(move || {
                    let probe = format!("{}/auth/users", u.trim_end_matches('/'));
                    let auth = format!("Bearer {tok}");
                    let agent = ureq::AgentBuilder::new()
                        .timeout(Duration::from_millis(2500))
                        .build();
                    match agent.get(&probe).set("Authorization", &auth).call() {
                        Ok(resp) => {
                            let body = resp.into_json::<Value>().unwrap_or(Value::Null);
                            let name = body
                                .get("users")
                                .and_then(|v| v.as_array())
                                .and_then(|arr| arr.first())
                                .and_then(|obj| obj.get("username"))
                                .and_then(|s| s.as_str())
                                .unwrap_or("online")
                                .to_string();
                            Some((u, name))
                        }
                        Err(_) => None,
                    }
                })
            })
            .collect();

        for h in handles {
            if let Ok(Some((u, name))) = h.join() {
                return (true, u, name);
            }
        }
        (false, self.base_url.clone(), "Offline".to_string())
    }

    pub fn get_favorites(&self) -> Result<Vec<Track>, String> {
        let v = self.get_json("/favorites/tracks?start=0&limit=5000", 8)?;
        let arr = v
            .get("tracks")
            .and_then(|x| x.as_array())
            .cloned()
            .unwrap_or_default();
        Ok(arr.iter().map(|t| parse_track(t, true)).collect())
    }

    pub fn get_recently_added(&self) -> Result<Vec<Track>, String> {
        if let Ok(v) = self.get_json("/nothome/recents/added?limit=80", 8) {
            let arr = v
                .get("items")
                .or_else(|| v.get("tracks"))
                .and_then(|x| x.as_array())
                .cloned()
                .unwrap_or_default();
            let tracks: Vec<Track> = arr
                .iter()
                .filter_map(|it| it.get("item").or(Some(it)))
                .map(|t| parse_track(t, false))
                .filter(|t| !t.title.is_empty())
                .collect();
            if !tracks.is_empty() {
                return Ok(tracks);
            }
        }
        // Fallback: POST /folder ($home) sorted by newest last_mod (matches Python api.py!)
        let v = self.post_json(
            "/folder",
            serde_json::json!({
                "folder": "$home",
                "start": 0,
                "limit": 80,
                "tracks_only": false,
                "sorttracksby": "last_mod",
                "tracksort_reverse": true,
                "sortfoldersby": "lastmod",
                "foldersort_reverse": true,
            }),
            8,
        )?;
        let arr = v
            .get("tracks")
            .and_then(|x| x.as_array())
            .cloned()
            .unwrap_or_default();
        Ok(arr.iter().map(|t| parse_track(t, false)).collect())
    }

    pub fn get_albums(&self) -> Result<Vec<Album>, String> {
        let v = self.get_json("/getall/albums?start=0&limit=5000&sortby=created_date&reverse=1", 8)?;
        let arr = v
            .get("items")
            .and_then(|x| x.as_array())
            .cloned()
            .unwrap_or_default();
        Ok(arr.iter().map(parse_album).collect())
    }

    pub fn get_album_tracks(&self, albumhash: &str) -> Result<Vec<Track>, String> {
        let v = self.post_json("/album", serde_json::json!({ "albumhash": albumhash }), 8)?;
        let arr = v
            .get("tracks")
            .and_then(|x| x.as_array())
            .cloned()
            .unwrap_or_default();
        Ok(arr.iter().map(|t| parse_track(t, false)).collect())
    }

    pub fn get_artists(&self) -> Result<Vec<Artist>, String> {
        let v = self.get_json("/getall/artists?start=0&limit=500&sortby=name&reverse=0", 8)?;
        let arr = v
            .get("items")
            .and_then(|x| x.as_array())
            .cloned()
            .unwrap_or_default();
        Ok(arr.iter().map(parse_artist).collect())
    }

    pub fn get_artist_page(&self, artisthash: &str) -> Result<ArtistPage, String> {
        let v = self.get_json(
            &format!("/artist/{artisthash}?tracklimit=0&albumlimit=1000"),
            8,
        )?;
        let art_raw = v.get("artist").unwrap_or(&Value::Null);
        let mut artist = parse_artist(art_raw);
        if artist.artisthash.is_empty() {
            artist.artisthash = artisthash.to_string();
        }
        let alb_obj = v.get("albums");
        let mut albums: Vec<Album> = Vec::new();
        let mut singles: Vec<Album> = Vec::new();
        if let Some(obj) = alb_obj.and_then(|x| x.as_object()) {
            for key in ["albums", "compilations"] {
                if let Some(arr) = obj.get(key).and_then(|x| x.as_array()) {
                    albums.extend(arr.iter().map(parse_album));
                }
            }
            for key in ["singles_and_eps", "appearances"] {
                if let Some(arr) = obj.get(key).and_then(|x| x.as_array()) {
                    singles.extend(arr.iter().map(parse_album));
                }
            }
        }
        albums.sort_by(|a, b| b.date.cmp(&a.date).then_with(|| a.title.to_lowercase().cmp(&b.title.to_lowercase())));
        singles.sort_by(|a, b| b.date.cmp(&a.date).then_with(|| a.title.to_lowercase().cmp(&b.title.to_lowercase())));
        let mut tracks: Vec<Track> = v
            .get("tracks")
            .and_then(|x| x.as_array())
            .cloned()
            .unwrap_or_default()
            .iter()
            .map(|t| parse_track(t, false))
            .collect();
        for t in &mut tracks {
            if t.date == 0 {
                if let Some(a) = albums.iter().chain(singles.iter()).find(|a| a.albumhash == t.albumhash && a.date != 0) {
                    t.date = a.date;
                }
            }
        }
        Ok(ArtistPage {
            artist,
            tracks,
            albums,
            singles,
        })
    }

    pub fn get_playlists(&self) -> Result<Vec<Playlist>, String> {
        let v = self.get_json("/playlists?no_images=true", 8)?;
        let arr = v
            .get("data")
            .and_then(|x| x.as_array())
            .cloned()
            .unwrap_or_default();
        Ok(arr.iter().map(parse_playlist).collect())
    }

    pub fn get_playlist_tracks(&self, id: &str) -> Result<Vec<Track>, String> {
        let v = self.get_json(&format!("/playlists/{id}?no_tracks=false&start=0&limit=5000"), 8)?;
        let arr = v
            .get("tracks")
            .and_then(|x| x.as_array())
            .cloned()
            .unwrap_or_default();
        Ok(arr.iter().map(|t| parse_track(t, false)).collect())
    }

    pub fn search_top(&self, q: &str) -> Result<TopSearchResult, String> {
        let encoded = q.replace(' ', "%20");
        let v = self.get_json(&format!("/search/top?q={encoded}"), 8)?;
        let artists = v
            .get("artists")
            .and_then(|x| x.as_array())
            .map(|a| a.iter().map(parse_artist).collect())
            .unwrap_or_default();
        let albums = v
            .get("albums")
            .and_then(|x| x.as_array())
            .map(|a| a.iter().map(parse_album).collect())
            .unwrap_or_default();
        let tracks = v
            .get("tracks")
            .and_then(|x| x.as_array())
            .map(|a| a.iter().map(|t| parse_track(t, false)).collect())
            .unwrap_or_default();
        Ok(TopSearchResult {
            artists,
            albums,
            tracks,
        })
    }

    pub fn login(&self, server_url: &str, username: &str, password: &str) -> Result<String, String> {
        let base = server_url.trim().trim_end_matches('/');
        let url = format!("{base}/auth/login");
        let resp = self
            .agent(10)
            .post(&url)
            .send_json(serde_json::json!({ "username": username, "password": password }))
            .map_err(|e| e.to_string())?;
        let v: Value = resp.into_json().map_err(|e| e.to_string())?;
        let token = v
            .get("accesstoken")
            .or_else(|| v.get("access_token"))
            .and_then(|x| x.as_str())
            .unwrap_or("")
            .to_string();
        if token.is_empty() {
            return Err("No access token returned".to_string());
        }
        Ok(token)
    }

    pub fn fetch_lyrics_synced(&self, track: &Track) -> Result<(bool, Vec<(u64, String)>), String> {
        let v = self.post_json(
            "/lyrics",
            serde_json::json!({
                "trackhash": track.trackhash,
                "filepath": track.filepath,
            }),
            8,
        )?;
        let synced = v.get("synced").and_then(|x| x.as_bool()).unwrap_or(false);
        let lyrics = v
            .get("lyrics")
            .ok_or_else(|| "No lyrics found".to_string())?;
        if let Some(s) = lyrics.as_str() {
            return Ok((false, s.lines().map(|l| (0, l.to_string())).collect()));
        }
        if let Some(arr) = lyrics.as_array() {
            let lines: Vec<(u64, String)> = arr
                .iter()
                .filter_map(|item| {
                    let text = item.get("text").and_then(|t| t.as_str())?.to_string();
                    let ts = item
                        .get("time")
                        .and_then(|t| t.as_f64())
                        .unwrap_or(0.0) as u64;
                    Some((ts, text))
                })
                .collect();
            return Ok((synced, lines));
        }
        Err("No lyrics found".to_string())
    }

    pub fn search_tracks(&self, q: &str) -> Result<Vec<Track>, String> {
        let encoded = q.replace(' ', "%20");
        let v = self.get_json(&format!("/search/tracks?q={encoded}&limit=100"), 8)?;
        let arr = v
            .get("results")
            .and_then(|x| x.as_array())
            .cloned()
            .unwrap_or_default();
        Ok(arr.iter().map(|t| parse_track(t, false)).collect())
    }

    pub fn toggle_favorite(&self, trackhash: &str, currently_fav: bool) -> Result<bool, String> {
        let path = if currently_fav {
            "/favorites/remove"
        } else {
            "/favorites/add"
        };
        let body = serde_json::json!({ "hash": trackhash, "type": "track" });
        self.post_json(path, body, 6)?;
        Ok(!currently_fav)
    }

    pub fn create_playlist(&self, name: &str) -> Result<Playlist, String> {
        let v = self.post_json(
            "/playlists/new",
            serde_json::json!({ "name": name.trim() }),
            8,
        )?;
        let pl = v.get("playlist").unwrap_or(&v);
        Ok(parse_playlist(pl))
    }

    pub fn add_to_playlist(&self, pid: &str, itemhash: &str) -> Result<(), String> {
        let _ = self.post_json(
            &format!("/playlists/{pid}/add"),
            serde_json::json!({ "itemhash": itemhash, "itemtype": "tracks" }),
            8,
        )?;
        Ok(())
    }

    pub fn stream_url(&self, track: &Track) -> String {
        let fp = track.filepath.replace(' ', "%20");
        format!(
            "{}/file/{}/legacy?filepath={}",
            self.base_url, track.trackhash, fp
        )
    }

    pub fn fetch_cover(&self, image_name: &str) -> Option<Vec<u8>> {
        if self.base_url.is_empty() || image_name.is_empty() {
            return None;
        }
        let auth = format!("Bearer {}", self.token);
        for ep in [
            format!("/img/thumbnail/{image_name}"),
            format!("/img/thumbnail/medium/{image_name}"),
        ] {
            let url = format!("{}{ep}", self.base_url);
            if let Ok(resp) = self.agent(6).get(&url).set("Authorization", &auth).call() {
                let mut bytes = Vec::new();
                use std::io::Read;
                if resp.into_reader().read_to_end(&mut bytes).is_ok() && !bytes.is_empty() {
                    return Some(bytes);
                }
            }
        }
        None
    }

    pub fn fetch_artist_image(&self, artisthash: &str) -> Option<Vec<u8>> {
        if self.base_url.is_empty() || artisthash.is_empty() {
            return None;
        }
        let auth = format!("Bearer {}", self.token);
        for ep in [
            format!("/img/artist/medium/{artisthash}.webp"),
            format!("/img/artist/{artisthash}.webp"),
            format!("/img/artist/medium/{artisthash}.jpg"),
        ] {
            let url = format!("{}{ep}", self.base_url);
            if let Ok(resp) = self.agent(6).get(&url).set("Authorization", &auth).call() {
                let mut bytes = Vec::new();
                use std::io::Read;
                if resp.into_reader().read_to_end(&mut bytes).is_ok() && !bytes.is_empty() {
                    return Some(bytes);
                }
            }
        }
        None
    }

    pub fn download_track(&self, track: &Track, local_music_dir: &str) -> Result<String, String> {
        let base = crate::config::expand_tilde(local_music_dir);
        let rel = track
            .filepath
            .trim_start_matches("/music/")
            .trim_start_matches("/media/music/")
            .trim_start_matches("music/")
            .trim_start_matches('/');
        let dest = base.join(if rel.is_empty() { "track.audio" } else { rel });
        if dest.is_file() {
            return Ok(format!("Already downloaded: {}", track.title));
        }
        if let Some(parent) = dest.parent() {
            std::fs::create_dir_all(parent).map_err(|e| e.to_string())?;
        }
        let url = self.stream_url(track);
        let auth = format!("Bearer {}", self.token);
        let resp = self
            .agent(120)
            .get(&url)
            .set("Authorization", &auth)
            .call()
            .map_err(|e| e.to_string())?;
        let tmp = dest.with_extension("part");
        let mut file = std::fs::File::create(&tmp).map_err(|e| e.to_string())?;
        std::io::copy(&mut resp.into_reader(), &mut file).map_err(|e| e.to_string())?;
        std::fs::rename(&tmp, &dest).map_err(|e| e.to_string())?;
        Ok(format!("Downloaded: {}", track.title))
    }
}

fn artists_string(v: &Value) -> String {
    if let Some(s) = v.as_str() {
        return s.to_string();
    }
    if let Some(arr) = v.as_array() {
        let names: Vec<String> = arr
            .iter()
            .filter_map(|item| {
                item.get("name")
                    .and_then(|n| n.as_str())
                    .or_else(|| item.as_str())
                    .map(|s| s.to_string())
            })
            .collect();
        return names.join(", ");
    }
    String::new()
}

fn parse_track(v: &Value, force_fav: bool) -> Track {
    let artisthash = v
        .get("artists")
        .and_then(|a| a.as_array())
        .and_then(|arr| arr.first())
        .and_then(|o| o.get("artisthash"))
        .and_then(|s| s.as_str())
        .unwrap_or("")
        .to_string();
    Track {
        trackhash: v.get("trackhash").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        title: v.get("title").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        filepath: v.get("filepath").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        artists: artists_string(v.get("artists").unwrap_or(&Value::Null)),
        artisthash,
        album: v.get("album").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        albumhash: v.get("albumhash").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        duration: v.get("duration").and_then(|x| x.as_f64()).unwrap_or(0.0),
        track_num: v.get("track").and_then(|x| x.as_i64()).unwrap_or(0),
        disc: v.get("disc").and_then(|x| x.as_i64()).unwrap_or(1),
        bitrate: v.get("bitrate").and_then(|x| x.as_i64()).unwrap_or(0),
        is_favorite: force_fav || v.get("is_favorite").and_then(|x| x.as_bool()).unwrap_or(false),
        last_mod: v.get("last_mod").and_then(|x| x.as_f64()).unwrap_or(0.0),
        date: v.get("date").and_then(|x| x.as_i64()).unwrap_or(0),
        image: v.get("image").and_then(|x| x.as_str()).unwrap_or("").to_string(),
    }
}

fn parse_album(v: &Value) -> Album {
    Album {
        albumhash: v.get("albumhash").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        title: v.get("title").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        artists: artists_string(v.get("albumartists").or_else(|| v.get("artists")).unwrap_or(&Value::Null)),
        trackcount: v.get("trackcount").and_then(|x| x.as_i64()).unwrap_or(0),
        duration: v.get("duration").and_then(|x| x.as_f64()).unwrap_or(0.0),
        date: v.get("date").and_then(|x| x.as_i64()).unwrap_or(0),
        image: v.get("image").and_then(|x| x.as_str()).unwrap_or("").to_string(),
    }
}

fn parse_artist(v: &Value) -> Artist {
    Artist {
        artisthash: v.get("artisthash").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        name: v.get("name").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        trackcount: v.get("trackcount").and_then(|x| x.as_i64()).unwrap_or(0),
        albumcount: v.get("albumcount").and_then(|x| x.as_i64()).unwrap_or(0),
    }
}

fn parse_playlist(v: &Value) -> Playlist {
    let id = v
        .get("id")
        .map(|x| {
            if let Some(n) = x.as_i64() {
                n.to_string()
            } else {
                x.as_str().unwrap_or("").to_string()
            }
        })
        .unwrap_or_default();
    Playlist {
        id,
        name: v.get("name").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        count: v.get("count").and_then(|x| x.as_i64()).unwrap_or(0),
        duration: v.get("duration").and_then(|x| x.as_f64()).unwrap_or(0.0),
    }
}
