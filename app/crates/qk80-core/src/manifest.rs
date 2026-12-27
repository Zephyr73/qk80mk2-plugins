//! Plugin manifest, registry index, and schema-driven config validation.

use std::collections::BTreeMap;
use std::path::Path;

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use thiserror::Error;

#[derive(Debug, Error)]
pub enum ManifestError {
    #[error("Failed to read manifest: {0}")]
    Io(#[from] std::io::Error),
    #[error("Invalid JSON in manifest: {0}")]
    Json(#[from] serde_json::Error),
    #[error("Manifest validation error: {0}")]
    Validation(String),
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum ConfigFieldType {
    Select,
    Boolean,
    Integer,
    Number,
    String,
    Secret,
    Color,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(untagged)]
pub enum SelectOptionRaw {
    Simple(String),
    Labeled { value: String, label: String },
}

impl SelectOptionRaw {
    pub fn value(&self) -> &str {
        match self {
            SelectOptionRaw::Simple(s) => s.as_str(),
            SelectOptionRaw::Labeled { value, .. } => value.as_str(),
        }
    }

    pub fn label(&self) -> &str {
        match self {
            SelectOptionRaw::Simple(s) => s.as_str(),
            SelectOptionRaw::Labeled { label, .. } => label.as_str(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ConfigField {
    pub key: String,
    #[serde(rename = "type")]
    pub field_type: ConfigFieldType,
    pub label: String,
    #[serde(default)]
    pub description: Option<String>,
    #[serde(default)]
    pub group: Option<String>,
    pub default: Value,
    #[serde(default)]
    pub options: Option<Vec<SelectOptionRaw>>,
    #[serde(default)]
    pub min: Option<f64>,
    #[serde(default)]
    pub max: Option<f64>,
    #[serde(default)]
    pub step: Option<f64>,
}

fn default_fps() -> f32 {
    2.0
}

fn default_standby_text() -> String {
    "Live paused".to_string()
}

fn default_standby_timeout() -> u16 {
    10
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PluginManifest {
    pub id: String,
    pub name: String,
    pub version: String,
    pub author: String,
    pub description: String,
    pub runtime: String,
    pub entry: String,
    #[serde(default)]
    pub class: Option<String>,
    #[serde(default = "default_fps")]
    pub default_fps: f32,
    #[serde(default = "default_standby_text")]
    pub standby_text: String,
    #[serde(default = "default_standby_timeout")]
    pub standby_timeout_s: u16,
    #[serde(default)]
    pub dependencies: Vec<String>,
    #[serde(default)]
    pub platform_dependencies: BTreeMap<String, Vec<String>>,
    #[serde(default)]
    pub platforms: Vec<String>,
    #[serde(default)]
    pub permissions: Vec<String>,
    #[serde(default)]
    pub tags: Vec<String>,
    #[serde(default)]
    pub config_schema: Vec<ConfigField>,
}

impl PluginManifest {
    pub fn load_from_dir(dir: &Path) -> Result<Self, ManifestError> {
        let path = dir.join("plugin.json");
        let text = std::fs::read_to_string(&path)?;
        let manifest: Self = serde_json::from_str(&text)?;
        manifest.validate()?;
        Ok(manifest)
    }

    pub fn validate(&self) -> Result<(), ManifestError> {
        if self.id.is_empty()
            || !self
                .id
                .bytes()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-' || b == b'_')
        {
            return Err(ManifestError::Validation(format!(
                "invalid plugin id {:?}",
                self.id
            )));
        }
        if self.runtime != "python" && self.runtime != "executable" {
            return Err(ManifestError::Validation(format!(
                "unsupported runtime {:?}",
                self.runtime
            )));
        }
        if self.standby_text.len() > 62 || !self.standby_text.is_ascii() {
            return Err(ManifestError::Validation(
                "standby_text must be ASCII <= 62 bytes".into(),
            ));
        }
        if !(1..=3600).contains(&self.standby_timeout_s) {
            return Err(ManifestError::Validation(
                "standby_timeout_s must be in 1..=3600".into(),
            ));
        }
        Ok(())
    }

    pub fn effective_dependencies(&self) -> Vec<String> {
        let mut deps = self.dependencies.clone();
        let platform_key = if cfg!(windows) {
            "windows"
        } else if cfg!(target_os = "macos") {
            "macos"
        } else {
            "linux"
        };
        if let Some(extra) = self.platform_dependencies.get(platform_key) {
            for dep in extra {
                if !deps.contains(dep) {
                    deps.push(dep.clone());
                }
            }
        }
        deps
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RegistryEntry {
    pub id: String,
    pub name: String,
    pub version: String,
    pub author: String,
    pub description: String,
    pub runtime: String,
    #[serde(default = "default_fps")]
    pub default_fps: f32,
    #[serde(default = "default_standby_text")]
    pub standby_text: String,
    #[serde(default = "default_standby_timeout")]
    pub standby_timeout_s: u16,
    #[serde(default)]
    pub platforms: Vec<String>,
    #[serde(default)]
    pub permissions: Vec<String>,
    #[serde(default)]
    pub tags: Vec<String>,
    #[serde(default)]
    pub dependencies: Vec<String>,
    #[serde(default)]
    pub platform_dependencies: BTreeMap<String, Vec<String>>,
    #[serde(default)]
    pub config_schema: Vec<ConfigField>,
    #[serde(default)]
    pub source_path: String,
    #[serde(default)]
    pub preview_url: String,
    #[serde(default)]
    pub download_url: String,
    #[serde(default)]
    pub sha256: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RegistryIndex {
    pub schema_version: u32,
    pub repo: String,
    pub generated_at: String,
    pub plugins: Vec<RegistryEntry>,
}

pub fn is_valid_hex_color(s: &str) -> bool {
    let t = s.trim();
    t.len() == 7 && t.starts_with('#') && t[1..].bytes().all(|b| b.is_ascii_hexdigit())
}

pub fn parse_hex_color_rgb(s: &str) -> Option<(u8, u8, u8)> {
    if !is_valid_hex_color(s) {
        return None;
    }
    let t = s.trim();
    let r = u8::from_str_radix(&t[1..3], 16).ok()?;
    let g = u8::from_str_radix(&t[3..5], 16).ok()?;
    let b = u8::from_str_radix(&t[5..7], 16).ok()?;
    Some((r, g, b))
}

fn validate_field_value(field: &ConfigField, value: &Value) -> Result<Value, ManifestError> {
    match field.field_type {
        ConfigFieldType::Select => {
            let s = value.as_str().ok_or_else(|| {
                ManifestError::Validation(format!("field '{}' expects string", field.key))
            })?;
            let opts = field.options.as_deref().unwrap_or(&[]);
            if !opts.iter().any(|o| o.value() == s) {
                let choices: Vec<&str> = opts.iter().map(|o| o.value()).collect();
                return Err(ManifestError::Validation(format!(
                    "invalid value '{}' for '{}'; valid choices: {}",
                    s,
                    field.key,
                    choices.join(", ")
                )));
            }
            Ok(Value::String(s.to_string()))
        }
        ConfigFieldType::Boolean => value
            .as_bool()
            .map(Value::Bool)
            .ok_or_else(|| ManifestError::Validation(format!("field '{}' expects bool", field.key))),
        ConfigFieldType::Integer => {
            let v = value.as_i64().ok_or_else(|| {
                ManifestError::Validation(format!("field '{}' expects integer", field.key))
            })?;
            if let Some(lo) = field.min {
                if (v as f64) < lo {
                    return Err(ManifestError::Validation(format!(
                        "value {v} for '{}' is below min {lo}",
                        field.key
                    )));
                }
            }
            if let Some(hi) = field.max {
                if (v as f64) > hi {
                    return Err(ManifestError::Validation(format!(
                        "value {v} for '{}' is above max {hi}",
                        field.key
                    )));
                }
            }
            Ok(Value::from(v))
        }
        ConfigFieldType::Number => {
            let v = value.as_f64().ok_or_else(|| {
                ManifestError::Validation(format!("field '{}' expects number", field.key))
            })?;
            if let Some(lo) = field.min {
                if v < lo {
                    return Err(ManifestError::Validation(format!(
                        "value {v} for '{}' is below min {lo}",
                        field.key
                    )));
                }
            }
            if let Some(hi) = field.max {
                if v > hi {
                    return Err(ManifestError::Validation(format!(
                        "value {v} for '{}' is above max {hi}",
                        field.key
                    )));
                }
            }
            Ok(Value::from(v))
        }
        ConfigFieldType::Color => {
            let s = value.as_str().ok_or_else(|| {
                ManifestError::Validation(format!("field '{}' expects '#RRGGBB'", field.key))
            })?;
            if !is_valid_hex_color(s) {
                return Err(ManifestError::Validation(format!(
                    "invalid hex color '{}' for '{}' (expected '#RRGGBB')",
                    s, field.key
                )));
            }
            Ok(Value::String(s.trim().to_ascii_uppercase()))
        }
        ConfigFieldType::String | ConfigFieldType::Secret => value
            .as_str()
            .map(|s| Value::String(s.to_string()))
            .ok_or_else(|| {
                ManifestError::Validation(format!("field '{}' expects string", field.key))
            }),
    }
}

pub fn validate_and_merge_config(
    schema: &[ConfigField],
    overrides: &Map<String, Value>,
    strict_unknown: bool,
) -> Result<Map<String, Value>, ManifestError> {
    let mut merged = Map::new();
    let mut by_key = BTreeMap::new();
    for field in schema {
        by_key.insert(field.key.as_str(), field);
        merged.insert(field.key.clone(), validate_field_value(field, &field.default)?);
    }

    for (k, v) in overrides {
        if let Some(field) = by_key.get(k.as_str()) {
            merged.insert(k.clone(), validate_field_value(field, v)?);
        } else if strict_unknown {
            let valid: Vec<&str> = by_key.keys().copied().collect();
            return Err(ManifestError::Validation(format!(
                "unknown config key '{}'; valid keys: {}",
                k,
                if valid.is_empty() {
                    "(none)".to_string()
                } else {
                    valid.join(", ")
                }
            )));
        }
    }
    Ok(merged)
}

pub fn parse_cli_value(field: &ConfigField, raw: &str) -> Result<Value, ManifestError> {
    let val = match field.field_type {
        ConfigFieldType::Boolean => match raw.trim().to_ascii_lowercase().as_str() {
            "true" | "1" | "yes" | "on" => Value::Bool(true),
            "false" | "0" | "no" | "off" => Value::Bool(false),
            _ => {
                return Err(ManifestError::Validation(format!(
                    "invalid bool '{}' for '{}' (use true/false)",
                    raw, field.key
                )))
            }
        },
        ConfigFieldType::Integer => {
            let parsed: i64 = raw.trim().parse().map_err(|_| {
                ManifestError::Validation(format!("invalid integer '{}' for '{}'", raw, field.key))
            })?;
            Value::from(parsed)
        }
        ConfigFieldType::Number => {
            let parsed: f64 = raw.trim().parse().map_err(|_| {
                ManifestError::Validation(format!("invalid number '{}' for '{}'", raw, field.key))
            })?;
            Value::from(parsed)
        }
        _ => Value::String(raw.to_string()),
    };
    validate_field_value(field, &val)
}

pub fn format_config_value(field: &ConfigField, value: &Value) -> String {
    if field.field_type == ConfigFieldType::Secret {
        return match value.as_str() {
            Some(s) if !s.is_empty() => "********".to_string(),
            _ => String::new(),
        };
    }
    match value {
        Value::String(s) => s.clone(),
        other => other.to_string(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validates_all_field_types() {
        let schema: Vec<ConfigField> = serde_json::from_value(serde_json::json!([
            {"key":"theme","type":"select","label":"Theme","default":"obsidian","options":[{"value":"obsidian","label":"Obsidian"},{"value":"midnight","label":"Midnight"}]},
            {"key":"enabled","type":"boolean","label":"Enabled","default":true},
            {"key":"fps","type":"integer","label":"FPS","default":4,"min":1,"max":15},
            {"key":"speed","type":"number","label":"Speed","default":1.5,"min":0.5,"max":4.0},
            {"key":"label","type":"string","label":"Label","default":"hi"},
            {"key":"token","type":"secret","label":"Token","default":""},
            {"key":"accent","type":"color","label":"Accent","default":"#FF4B3E"}
        ])).unwrap();

        let mut overrides = Map::new();
        overrides.insert("theme".into(), Value::String("midnight".into()));
        overrides.insert("accent".into(), Value::String("#00e5ff".into()));
        let merged = validate_and_merge_config(&schema, &overrides, true).unwrap();
        assert_eq!(merged["theme"], "midnight");
        assert_eq!(merged["accent"], "#00E5FF");
        assert_eq!(merged["fps"], 4);

        assert_eq!(parse_cli_value(&schema[1], "false").unwrap(), Value::Bool(false));
        assert_eq!(format_config_value(&schema[5], &Value::String("abc".into())), "********");

        let mut bad = Map::new();
        bad.insert("theme".into(), Value::String("invalid".into()));
        assert!(validate_and_merge_config(&schema, &bad, true).is_err());
    }
}
