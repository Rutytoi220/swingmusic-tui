use crate::api::ApiClient;
use crate::config::config_dir;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::fs;
use std::path::PathBuf;

fn pending_file() -> PathBuf {
    config_dir().join("pending_playlist_adds.json")
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PendingAdd {
    pub pid: String,
    pub name: String,
    pub itemhash: String,
    #[serde(default)]
    pub title: String,
}

fn load_pending() -> Vec<PendingAdd> {
    fs::read_to_string(pending_file())
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
}

fn save_pending(items: &[PendingAdd]) {
    let _ = fs::create_dir_all(config_dir());
    let path = pending_file();
    if let Ok(raw) = serde_json::to_string_pretty(items) {
        let tmp = path.with_extension("json.tmp");
        if fs::write(&tmp, format!("{raw}\n")).is_ok() {
            let _ = fs::rename(&tmp, &path);
        }
    }
}

pub fn enqueue(pid: &str, name: &str, itemhash: &str, title: &str) {
    let mut items = load_pending();
    if items
        .iter()
        .any(|it| it.pid == pid && it.name == name && it.itemhash == itemhash)
    {
        return;
    }
    items.push(PendingAdd {
        pid: pid.to_string(),
        name: name.to_string(),
        itemhash: itemhash.to_string(),
        title: title.to_string(),
    });
    save_pending(&items);
}

pub fn flush(api: &ApiClient) -> usize {
    let items = load_pending();
    if items.is_empty() {
        return 0;
    }
    let mut created: HashMap<String, String> = HashMap::new();
    let mut remaining = Vec::new();
    let mut synced = 0usize;
    for it in items {
        let target_pid = if it.pid == "__new__" {
            if let Some(existing) = created.get(&it.name) {
                existing.clone()
            } else if let Ok(pl) = api.create_playlist(&it.name) {
                created.insert(it.name.clone(), pl.id.clone());
                pl.id
            } else {
                remaining.push(it);
                continue;
            }
        } else {
            it.pid.clone()
        };
        if api.add_to_playlist(&target_pid, &it.itemhash).is_ok() {
            synced += 1;
        } else {
            remaining.push(it);
        }
    }
    save_pending(&remaining);
    synced
}
