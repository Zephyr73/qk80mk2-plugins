//! Persistent app and per-plugin configuration storage.

use std::path::Path;

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

use crate::manifest::{validate_and_merge_config, ConfigField, ManifestError};
use crate::paths::AppPaths;

pub const DEFAULT_REGISTRY_URL: &str =
    "https://raw.githubusercontent.com/Zephyr73/qk80mk2-plugins/main/registry.json";

fn default_registry_url() -> String {
    DEFAULT_REGISTRY_URL.to_string()
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AppConfig {
    #[serde(default)]
    pub active_plugin: Option<String>,
    #[serde(default)]
    pub port: Option<String>,
    #[serde(default = "default_registry_url")]
    pub registry_url: String,
    #[serde(default)]
    pub fps_override: Option<f32>,
    #[serde(default)]
    pub paused: bool,
}

impl Default for AppConfig {
    fn default() -> Self {
        Self {
            active_plugin: None,
            port: None,
            registry_url: default_registry_url(),
            fps_override: None,
            paused: false,
        }
    }
}

impl AppConfig {
    pub fn load(paths: &AppPaths) -> Self {
        let p = paths.app_config_path();
        std::fs::read_to_string(&p)
            .ok()
            .and_then(|s| serde_json::from_str(&s).ok())
            .unwrap_or_default()
    }

    pub fn save(&self, paths: &AppPaths) -> anyhow::Result<()> {
        paths.ensure_dirs()?;
        let json = serde_json::to_string_pretty(self)?;
        write_atomic(&paths.app_config_path(), json.as_bytes())?;
        Ok(())
    }
}

pub fn load_plugin_config_raw(paths: &AppPaths, plugin_id: &str) -> Map<String, Value> {
    let p = paths.plugin_config_path(plugin_id);
    std::fs::read_to_string(&p)
        .ok()
        .and_then(|s| serde_json::from_str::<Value>(&s).ok())
        .and_then(|v| v.as_object().cloned())
        .unwrap_or_default()
}

pub fn load_plugin_config(
    paths: &AppPaths,
    plugin_id: &str,
    schema: &[ConfigField],
) -> Map<String, Value> {
    let raw = load_plugin_config_raw(paths, plugin_id);
    validate_and_merge_config(schema, &raw, false)
        .unwrap_or_else(|_| validate_and_merge_config(schema, &Map::new(), false).unwrap_or_default())
}

pub fn save_plugin_config(
    paths: &AppPaths,
    plugin_id: &str,
    schema: &[ConfigField],
    updates: &Map<String, Value>,
    merge_existing: bool,
) -> Result<Map<String, Value>, ManifestError> {
    let mut base = if merge_existing {
        load_plugin_config_raw(paths, plugin_id)
    } else {
        Map::new()
    };
    for (k, v) in updates {
        base.insert(k.clone(), v.clone());
    }
    let merged = validate_and_merge_config(schema, &base, true)?;
    let _ = paths.ensure_dirs();
    let json = serde_json::to_string_pretty(&merged)?;
    write_atomic(&paths.plugin_config_path(plugin_id), json.as_bytes())
        .map_err(ManifestError::Io)?;
    Ok(merged)
}

pub fn reset_plugin_config(
    paths: &AppPaths,
    plugin_id: &str,
    schema: &[ConfigField],
) -> Result<Map<String, Value>, ManifestError> {
    let p = paths.plugin_config_path(plugin_id);
    if p.is_file() {
        let _ = std::fs::remove_file(&p);
    }
    validate_and_merge_config(schema, &Map::new(), false)
}

fn write_atomic(path: &Path, bytes: &[u8]) -> std::io::Result<()> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let tmp = path.with_extension("tmp");
    std::fs::write(&tmp, bytes)?;
    std::fs::rename(&tmp, path)
}
