//! GitHub marketplace client, SHA-256 verification, safe ZIP extraction, and sideloading.

use std::collections::BTreeMap;
use std::io::Read;
use std::path::{Component, Path, PathBuf};

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::manifest::{PluginManifest, RegistryEntry, RegistryIndex};
use crate::paths::AppPaths;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct InstalledPlugin {
    pub id: String,
    pub source: String, // "installed" | "workspace"
    pub dir: PathBuf,
    pub manifest: PluginManifest,
    pub preview_path: Option<PathBuf>,
}

/// Merge installed plugins (`data/plugins/<id>`) with local dev workspace plugins.
pub fn list_installed_plugins(paths: &AppPaths) -> Vec<InstalledPlugin> {
    let mut map: BTreeMap<String, InstalledPlugin> = BTreeMap::new();

    if let Some(repo_root) = &paths.dev_repo_root {
        scan_plugin_dir(&repo_root.join("plugins"), "workspace", &mut map);
    }
    // User-installed plugins override workspace copies
    scan_plugin_dir(&paths.plugins_dir, "installed", &mut map);

    map.into_values().collect()
}

pub fn find_plugin(paths: &AppPaths, id: &str) -> Option<InstalledPlugin> {
    let key = id.trim().to_ascii_lowercase();
    list_installed_plugins(paths)
        .into_iter()
        .find(|p| p.id.eq_ignore_ascii_case(&key))
}

fn scan_plugin_dir(root: &Path, source: &str, out: &mut BTreeMap<String, InstalledPlugin>) {
    let Ok(entries) = std::fs::read_dir(root) else {
        return;
    };
    for entry in entries.flatten() {
        let dir = entry.path();
        if !dir.is_dir() {
            continue;
        }
        let Some(name) = dir.file_name().and_then(|s| s.to_str()) else {
            continue;
        };
        if name.starts_with('_') || name.starts_with('.') {
            continue;
        }
        if !dir.join("plugin.json").is_file() {
            continue;
        }
        if let Ok(manifest) = PluginManifest::load_from_dir(&dir) {
            let preview = dir.join("preview.png");
            out.insert(
                manifest.id.clone(),
                InstalledPlugin {
                    id: manifest.id.clone(),
                    source: source.to_string(),
                    dir,
                    manifest,
                    preview_path: preview.is_file().then_some(preview),
                },
            );
        }
    }
}

/// Fetch `registry.json` (ETag cached), falling back to cache or local dev repo.
pub fn fetch_registry(
    paths: &AppPaths,
    registry_url: &str,
    force_refresh: bool,
) -> anyhow::Result<RegistryIndex> {
    paths.ensure_dirs()?;
    let cache_path = paths.registry_cache_path();
    let etag_path = paths.registry_etag_path();

    if !force_refresh && cache_path.is_file() {
        if let Ok(text) = std::fs::read_to_string(&cache_path) {
            if let Ok(idx) = serde_json::from_str::<RegistryIndex>(&text) {
                return Ok(idx);
            }
        }
    }

    let agent = ureq::Agent::config_builder()
        .timeout_global(Some(std::time::Duration::from_secs(10)))
        .http_status_as_error(false)
        .build()
        .new_agent();

    let mut req = agent.get(registry_url).header("User-Agent", "qk80-live/0.2");
    if !force_refresh {
        if let Ok(etag) = std::fs::read_to_string(&etag_path) {
            let t = etag.trim();
            if !t.is_empty() {
                req = req.header("If-None-Match", t);
            }
        }
    }

    match req.call() {
        Ok(mut resp) => {
            let code = resp.status().as_u16();
            if code == 304 && cache_path.is_file() {
                let text = std::fs::read_to_string(&cache_path)?;
                return Ok(serde_json::from_str(&text)?);
            }
            if (200..300).contains(&code) {
                if let Some(etag_val) = resp.headers().get("etag").and_then(|v| v.to_str().ok()) {
                    let _ = std::fs::write(&etag_path, etag_val);
                }
                let body = resp.body_mut().read_to_string()?;
                let parsed: RegistryIndex = serde_json::from_str(&body)?;
                let _ = std::fs::write(&cache_path, &body);
                return Ok(parsed);
            }
        }
        Err(_) => {
            // Fall through to cache / local dev repo fallback
        }
    }

    if cache_path.is_file() {
        let text = std::fs::read_to_string(&cache_path)?;
        return Ok(serde_json::from_str(&text)?);
    }

    if let Some(repo_root) = &paths.dev_repo_root {
        let local_reg = repo_root.join("registry.json");
        if local_reg.is_file() {
            let text = std::fs::read_to_string(&local_reg)?;
            return Ok(serde_json::from_str(&text)?);
        }
    }

    anyhow::bail!("Could not fetch marketplace registry from {registry_url} (and no cached/local registry found)")
}

pub fn ensure_preview_bytes(paths: &AppPaths, entry: &RegistryEntry) -> Option<Vec<u8>> {
    // 1. Cached preview
    let cached = paths.preview_cache_path(&entry.id, &entry.version);
    if cached.is_file() {
        if let Ok(bytes) = std::fs::read(&cached) {
            return Some(bytes);
        }
    }

    // 2. Local workspace preview
    if let Some(repo_root) = &paths.dev_repo_root {
        let local = repo_root.join("plugins").join(&entry.id).join("preview.png");
        if local.is_file() {
            if let Ok(bytes) = std::fs::read(&local) {
                return Some(bytes);
            }
        }
    }

    // 3. Installed preview
    let installed = paths.plugins_dir.join(&entry.id).join("preview.png");
    if installed.is_file() {
        if let Ok(bytes) = std::fs::read(&installed) {
            return Some(bytes);
        }
    }

    // 4. Remote download
    if !entry.preview_url.is_empty() {
        let agent = ureq::Agent::config_builder()
            .timeout_global(Some(std::time::Duration::from_secs(8)))
            .build()
            .new_agent();
        if let Ok(mut resp) = agent.get(&entry.preview_url).header("User-Agent", "qk80-live/0.2").call() {
            if let Ok(bytes) = resp.body_mut().read_to_vec() {
                if bytes.len() <= 2_000_000 {
                    let _ = std::fs::create_dir_all(&paths.previews_cache_dir);
                    let _ = std::fs::write(&cached, &bytes);
                    return Some(bytes);
                }
            }
        }
    }

    None
}

pub fn install_from_marketplace(
    paths: &AppPaths,
    registry_url: &str,
    plugin_id: &str,
) -> anyhow::Result<InstalledPlugin> {
    paths.ensure_dirs()?;
    let reg = fetch_registry(paths, registry_url, true)?;
    let entry = reg
        .plugins
        .iter()
        .find(|p| p.id.eq_ignore_ascii_case(plugin_id))
        .ok_or_else(|| anyhow::anyhow!("Plugin '{plugin_id}' not found in marketplace registry"))?;

    let target_dir = paths.plugins_dir.join(&entry.id);

    // Attempt download from release URL with SHA-256 verification
    if !entry.download_url.is_empty() {
        let agent = ureq::Agent::config_builder()
            .timeout_global(Some(std::time::Duration::from_secs(30)))
            .http_status_as_error(false)
            .build()
            .new_agent();

        if let Ok(mut resp) = agent
            .get(&entry.download_url)
            .header("User-Agent", "qk80-live/0.2")
            .call()
        {
            if (200..300).contains(&resp.status().as_u16()) {
                let bytes = resp.body_mut().read_to_vec()?;
                if !entry.sha256.is_empty() {
                    let actual = hex::encode(Sha256::digest(&bytes));
                    if !actual.eq_ignore_ascii_case(&entry.sha256) {
                        anyhow::bail!(
                            "SHA-256 mismatch for '{}' (expected {}, got {})",
                            entry.id,
                            entry.sha256,
                            actual
                        );
                    }
                }
                extract_plugin_zip(&bytes, &entry.id, &target_dir)?;
                let manifest = PluginManifest::load_from_dir(&target_dir)?;
                let preview = target_dir.join("preview.png");
                return Ok(InstalledPlugin {
                    id: manifest.id.clone(),
                    source: "installed".into(),
                    dir: target_dir,
                    manifest,
                    preview_path: preview.is_file().then_some(preview),
                });
            }
        }
    }

    // Fallback when developing locally before release ZIPs are published
    if let Some(repo_root) = &paths.dev_repo_root {
        let src = if !entry.source_path.is_empty() {
            repo_root.join(&entry.source_path)
        } else {
            repo_root.join("plugins").join(&entry.id)
        };
        if src.join("plugin.json").is_file() {
            return install_from_local_path(paths, &src);
        }
    }

    anyhow::bail!(
        "Failed to download plugin '{}' from {}",
        entry.id,
        entry.download_url
    )
}

pub fn install_from_local_path(paths: &AppPaths, src_dir: &Path) -> anyhow::Result<InstalledPlugin> {
    paths.ensure_dirs()?;
    let manifest = PluginManifest::load_from_dir(src_dir)?;
    let target_dir = paths.plugins_dir.join(&manifest.id);
    if target_dir.exists() {
        std::fs::remove_dir_all(&target_dir)?;
    }
    copy_dir_recursive(src_dir, &target_dir)?;
    let preview = target_dir.join("preview.png");
    Ok(InstalledPlugin {
        id: manifest.id.clone(),
        source: "installed".into(),
        dir: target_dir,
        manifest,
        preview_path: preview.is_file().then_some(preview),
    })
}

pub fn uninstall_plugin(paths: &AppPaths, plugin_id: &str) -> anyhow::Result<bool> {
    let target_dir = paths.plugins_dir.join(plugin_id.trim());
    if target_dir.is_dir() {
        std::fs::remove_dir_all(&target_dir)?;
        Ok(true)
    } else {
        Ok(false)
    }
}

/// Safely extract a plugin zip into `dest_dir`, blocking Zip Slip traversal.
pub fn extract_plugin_zip(
    zip_bytes: &[u8],
    expected_id: &str,
    dest_dir: &Path,
) -> anyhow::Result<()> {
    let cursor = std::io::Cursor::new(zip_bytes);
    let mut archive = zip::ZipArchive::new(cursor)?;

    let tmp_dir = dest_dir.with_extension("extracting");
    if tmp_dir.exists() {
        std::fs::remove_dir_all(&tmp_dir)?;
    }
    std::fs::create_dir_all(&tmp_dir)?;

    let prefix = format!("{expected_id}/");
    for i in 0..archive.len() {
        let mut file = archive.by_index(i)?;
        let Some(enclosed) = file.enclosed_name().map(|p| p.to_path_buf()) else {
            let _ = std::fs::remove_dir_all(&tmp_dir);
            anyhow::bail!("Unsafe path in plugin zip archive");
        };
        let rel_str = enclosed.to_string_lossy().replace('\\', "/");
        let stripped = rel_str.strip_prefix(&prefix).unwrap_or(&rel_str);
        if stripped.is_empty() {
            continue;
        }
        let rel_path = Path::new(stripped);
        if rel_path
            .components()
            .any(|c| matches!(c, Component::ParentDir | Component::RootDir | Component::Prefix(_)))
        {
            let _ = std::fs::remove_dir_all(&tmp_dir);
            anyhow::bail!("Path traversal detected in plugin zip: {rel_str}");
        }
        let out_path = tmp_dir.join(rel_path);
        if file.is_dir() {
            std::fs::create_dir_all(&out_path)?;
        } else {
            if let Some(parent) = out_path.parent() {
                std::fs::create_dir_all(parent)?;
            }
            let mut data = Vec::new();
            file.read_to_end(&mut data)?;
            std::fs::write(&out_path, data)?;
        }
    }

    if dest_dir.exists() {
        std::fs::remove_dir_all(dest_dir)?;
    }
    std::fs::rename(&tmp_dir, dest_dir)?;
    Ok(())
}

fn copy_dir_recursive(src: &Path, dst: &Path) -> std::io::Result<()> {
    std::fs::create_dir_all(dst)?;
    for entry in std::fs::read_dir(src)? {
        let entry = entry?;
        let name = entry.file_name();
        let name_str = name.to_string_lossy();
        if name_str == "__pycache__" || name_str.ends_with(".pyc") || name_str == ".pytest_cache" {
            continue;
        }
        let sp = entry.path();
        let dp = dst.join(&name);
        if sp.is_dir() {
            copy_dir_recursive(&sp, &dp)?;
        } else {
            std::fs::copy(&sp, &dp)?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    #[test]
    fn rejects_zip_slip_paths() {
        let mut buf = Vec::new();
        {
            let mut zw = zip::ZipWriter::new(std::io::Cursor::new(&mut buf));
            let opts = zip::write::SimpleFileOptions::default();
            zw.start_file("../evil.txt", opts).unwrap();
            zw.write_all(b"boom").unwrap();
            zw.finish().unwrap();
        }
        let tmp = std::env::temp_dir().join("qk80_zip_slip_test");
        let _ = std::fs::remove_dir_all(&tmp);
        assert!(extract_plugin_zip(&buf, "demo", &tmp).is_err());
        let _ = std::fs::remove_dir_all(&tmp);
    }
}
