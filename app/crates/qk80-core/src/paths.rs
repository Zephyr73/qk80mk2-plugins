//! Portable data directory and optional local dev-repo discovery.

use std::path::{Path, PathBuf};

#[derive(Debug, Clone)]
pub struct AppPaths {
    pub exe_dir: PathBuf,
    pub data_dir: PathBuf,
    pub config_dir: PathBuf,
    pub plugin_config_dir: PathBuf,
    pub plugins_dir: PathBuf,
    pub cache_dir: PathBuf,
    pub previews_cache_dir: PathBuf,
    pub runtime_dir: PathBuf,
    pub sdk_dir: PathBuf,
    pub lock_file: PathBuf,
    pub is_portable: bool,
    pub dev_repo_root: Option<PathBuf>,
}

impl AppPaths {
    pub fn resolve() -> Self {
        let exe_dir = std::env::current_exe()
            .ok()
            .and_then(|p| p.parent().map(|d| d.to_path_buf()))
            .unwrap_or_else(|| std::env::current_dir().unwrap_or_else(|_| PathBuf::from(".")));

        let (data_dir, is_portable) = choose_data_dir(&exe_dir);
        let config_dir = data_dir.join("config");
        let plugin_config_dir = config_dir.join("plugins");
        let plugins_dir = data_dir.join("plugins");
        let cache_dir = data_dir.join("cache");
        let previews_cache_dir = cache_dir.join("previews");
        let runtime_dir = data_dir.join("runtime");
        let sdk_dir = runtime_dir.join("sdk");
        let lock_file = data_dir.join("daemon.lock");

        let dev_repo_root = find_dev_repo(&exe_dir).or_else(|| {
            std::env::current_dir().ok().and_then(|cwd| find_dev_repo(&cwd))
        });

        Self {
            exe_dir,
            data_dir,
            config_dir,
            plugin_config_dir,
            plugins_dir,
            cache_dir,
            previews_cache_dir,
            runtime_dir,
            sdk_dir,
            lock_file,
            is_portable,
            dev_repo_root,
        }
    }

    pub fn ensure_dirs(&self) -> std::io::Result<()> {
        for d in [
            &self.data_dir,
            &self.config_dir,
            &self.plugin_config_dir,
            &self.plugins_dir,
            &self.cache_dir,
            &self.previews_cache_dir,
            &self.runtime_dir,
            &self.sdk_dir,
        ] {
            std::fs::create_dir_all(d)?;
        }
        Ok(())
    }

    pub fn app_config_path(&self) -> PathBuf {
        self.config_dir.join("app.json")
    }

    pub fn plugin_config_path(&self, plugin_id: &str) -> PathBuf {
        self.plugin_config_dir.join(format!("{plugin_id}.json"))
    }

    pub fn registry_cache_path(&self) -> PathBuf {
        self.cache_dir.join("registry.json")
    }

    pub fn registry_etag_path(&self) -> PathBuf {
        self.cache_dir.join("registry.etag")
    }

    pub fn preview_cache_path(&self, id: &str, version: &str) -> PathBuf {
        self.previews_cache_dir.join(format!("{id}-{version}.png"))
    }
}

fn choose_data_dir(exe_dir: &Path) -> (PathBuf, bool) {
    if let Ok(custom) = std::env::var("QK80_DATA_DIR") {
        let trimmed = custom.trim();
        if !trimmed.is_empty() {
            return (PathBuf::from(trimmed), true);
        }
    }

    if exe_dir.join("portable.txt").is_file() {
        return (exe_dir.join("data"), true);
    }

    let in_program_files = exe_dir
        .to_string_lossy()
        .to_ascii_lowercase()
        .contains("program files");
    if !in_program_files {
        let candidate = exe_dir.join("data");
        if is_dir_writable(exe_dir) {
            return (candidate, true);
        }
    }

    if let Some(base) = user_config_dir() {
        return (base.join("qk80-live"), false);
    }

    (exe_dir.join("data"), true)
}

fn is_dir_writable(dir: &Path) -> bool {
    let probe = dir.join(".qk80_write_probe");
    if std::fs::write(&probe, b"ok").is_ok() {
        let _ = std::fs::remove_file(&probe);
        true
    } else {
        false
    }
}

fn user_config_dir() -> Option<PathBuf> {
    #[cfg(windows)]
    {
        std::env::var_os("APPDATA").map(PathBuf::from)
    }
    #[cfg(target_os = "macos")]
    {
        std::env::var_os("HOME")
            .map(|h| PathBuf::from(h).join("Library").join("Application Support"))
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        std::env::var_os("XDG_CONFIG_HOME")
            .map(PathBuf::from)
            .or_else(|| std::env::var_os("HOME").map(|h| PathBuf::from(h).join(".config")))
    }
}

fn find_dev_repo(start: &Path) -> Option<PathBuf> {
    let mut cur = Some(start);
    for _ in 0..8 {
        let dir = cur?;
        if dir.join("plugins").is_dir() && dir.join("sdk").join("python").join("qk80_sdk").is_dir()
        {
            return Some(dir.to_path_buf());
        }
        cur = dir.parent();
    }
    None
}
