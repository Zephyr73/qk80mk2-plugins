//! Isolated Python plugin subprocess host speaking the `QK80` stdin/stdout protocol.

use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::mpsc;

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

use crate::manifest::PluginManifest;
use crate::paths::AppPaths;
use crate::protocol::FRAME_RGB24_BYTES;

const BRIDGE_MAGIC: &[u8; 4] = b"QK80";
const MSG_READY: u8 = 0x01;
const MSG_FRAME_RGB24: u8 = 0x02;
const MSG_IDLE: u8 = 0x03;
const MSG_ERROR: u8 = 0x04;
const MSG_LOG: u8 = 0x05;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

// Embed the Python SDK directly into the portable Rust executable so it works
// standalone anywhere without copying extra folders beside the binary.
const EMBED_SDK_INIT: &str = include_str!("../../../../sdk/python/qk80_sdk/__init__.py");
const EMBED_SDK_BASE: &str = include_str!("../../../../sdk/python/qk80_sdk/base.py");
const EMBED_SDK_CONFIG: &str = include_str!("../../../../sdk/python/qk80_sdk/config.py");
const EMBED_SDK_FONTS: &str = include_str!("../../../../sdk/python/qk80_sdk/fonts.py");
const EMBED_SDK_BRIDGE: &str = include_str!("../../../../sdk/python/qk80_sdk/bridge.py");

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ReadyInfo {
    pub name: String,
    pub fps: f32,
    pub standby_text: String,
    pub standby_timeout_s: u16,
}

#[derive(Debug, Clone)]
pub enum PluginMessage {
    Ready(ReadyInfo),
    FrameRgb24(Vec<u8>),
    Idle {
        standby_text: String,
        standby_timeout_s: u16,
    },
    Error(String),
    Log {
        level: String,
        message: String,
    },
    Exited,
}

pub enum PythonRuntime {
    Python(PathBuf),
    Uv {
        uv_exe: PathBuf,
        dependencies: Vec<String>,
    },
}

/// Ensure the embedded `qk80_sdk` package is materialized on disk and return the `sdk/` path.
pub fn ensure_sdk_extracted(paths: &AppPaths) -> anyhow::Result<PathBuf> {
    if let Some(repo_root) = &paths.dev_repo_root {
        let dev_sdk = repo_root.join("sdk").join("python");
        if dev_sdk.join("qk80_sdk").join("bridge.py").is_file() {
            return Ok(dev_sdk);
        }
    }

    paths.ensure_dirs()?;
    let pkg_dir = paths.sdk_dir.join("qk80_sdk");
    std::fs::create_dir_all(&pkg_dir)?;
    write_if_changed(&pkg_dir.join("__init__.py"), EMBED_SDK_INIT)?;
    write_if_changed(&pkg_dir.join("base.py"), EMBED_SDK_BASE)?;
    write_if_changed(&pkg_dir.join("config.py"), EMBED_SDK_CONFIG)?;
    write_if_changed(&pkg_dir.join("fonts.py"), EMBED_SDK_FONTS)?;
    write_if_changed(&pkg_dir.join("bridge.py"), EMBED_SDK_BRIDGE)?;
    Ok(paths.sdk_dir.clone())
}

fn write_if_changed(path: &Path, content: &str) -> std::io::Result<()> {
    if let Ok(existing) = std::fs::read_to_string(path) {
        if existing == content {
            return Ok(());
        }
    }
    std::fs::write(path, content)
}

/// Resolve the fastest working Python runtime for a plugin.
/// Order: (1) local repo `.venv`, (2) `uv` (PATH or `data/runtime/uv`), (3) system `python`.
pub fn resolve_python_runtime(paths: &AppPaths, manifest: &PluginManifest) -> anyhow::Result<PythonRuntime> {
    if let Some(repo_root) = &paths.dev_repo_root {
        let venv_py = if cfg!(windows) {
            repo_root.join(".venv").join("Scripts").join("python.exe")
        } else {
            repo_root.join(".venv").join("bin").join("python")
        };
        if venv_py.is_file() {
            return Ok(PythonRuntime::Python(venv_py));
        }
    }

    let bundled_uv = if cfg!(windows) {
        paths.runtime_dir.join("uv.exe")
    } else {
        paths.runtime_dir.join("uv")
    };
    if bundled_uv.is_file() {
        return Ok(PythonRuntime::Uv {
            uv_exe: bundled_uv,
            dependencies: manifest.effective_dependencies(),
        });
    }

    if let Some(uv_path) = which_in_path(if cfg!(windows) { "uv.exe" } else { "uv" }) {
        return Ok(PythonRuntime::Uv {
            uv_exe: uv_path,
            dependencies: manifest.effective_dependencies(),
        });
    }

    for candidate in if cfg!(windows) {
        &["python.exe", "python3.exe"][..]
    } else {
        &["python3", "python"][..]
    } {
        if let Some(py) = which_in_path(candidate) {
            return Ok(PythonRuntime::Python(py));
        }
    }

    anyhow::bail!(
        "No Python runtime found. Install 'uv' (recommended: https://docs.astral.sh/uv/) or Python 3.11+."
    )
}

fn which_in_path(exe: &str) -> Option<PathBuf> {
    let path_var = std::env::var_os("PATH")?;
    for dir in std::env::split_paths(&path_var) {
        let cand = dir.join(exe);
        if cand.is_file() {
            return Some(cand);
        }
    }
    None
}

pub struct PluginProcess {
    child: Child,
    stdin: Option<ChildStdin>,
    rx: mpsc::Receiver<PluginMessage>,
}

impl PluginProcess {
    pub fn spawn(
        paths: &AppPaths,
        plugin_dir: &Path,
        manifest: &PluginManifest,
        config: &Map<String, Value>,
        fps_override: Option<f32>,
        preview: bool,
        at_s: f32,
        log_cb: impl Fn(String) + Send + 'static,
    ) -> anyhow::Result<Self> {
        let sdk_dir = ensure_sdk_extracted(paths)?;
        let runtime = resolve_python_runtime(paths, manifest)?;

        let mut cmd = match runtime {
            PythonRuntime::Python(py) => {
                let mut c = Command::new(py);
                c.args(["-u", "-m", "qk80_sdk.bridge"]);
                c
            }
            PythonRuntime::Uv {
                uv_exe,
                dependencies,
            } => {
                let mut c = Command::new(uv_exe);
                c.args(["run", "--quiet", "--no-project", "--python", ">=3.11"]);
                for dep in dependencies {
                    c.arg("--with").arg(dep);
                }
                c.args(["python", "-u", "-m", "qk80_sdk.bridge"]);
                if paths.is_portable {
                    paths.ensure_dirs()?;
                    if std::env::var_os("UV_CACHE_DIR").is_none() {
                        c.env("UV_CACHE_DIR", paths.runtime_dir.join("uv-cache"));
                    }
                    if std::env::var_os("UV_PYTHON_INSTALL_DIR").is_none() {
                        c.env("UV_PYTHON_INSTALL_DIR", paths.runtime_dir.join("python"));
                    }
                }
                c
            }
        };

        let existing_pp = std::env::var("PYTHONPATH").unwrap_or_default();
        let new_pp = if existing_pp.is_empty() {
            sdk_dir.to_string_lossy().to_string()
        } else {
            let sep = if cfg!(windows) { ";" } else { ":" };
            format!("{}{sep}{existing_pp}", sdk_dir.to_string_lossy())
        };

        cmd.env("PYTHONPATH", new_pp)
            .env("PYTHONIOENCODING", "utf-8")
            .env("PYTHONUNBUFFERED", "1")
            .current_dir(plugin_dir)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(CREATE_NO_WINDOW);
        }

        let mut child = cmd.spawn()?;
        let mut stdin = child.stdin.take().ok_or_else(|| anyhow::anyhow!("no child stdin"))?;
        let stdout = child.stdout.take().ok_or_else(|| anyhow::anyhow!("no child stdout"))?;
        let stderr = child.stderr.take();

        let (tx, rx) = mpsc::channel::<PluginMessage>();
        let tx_out = tx.clone();
        std::thread::Builder::new()
            .name("qk80-plugin-stdout".into())
            .spawn(move || read_stdout_loop(stdout, tx_out))?;

        if let Some(err_stream) = stderr {
            std::thread::Builder::new()
                .name("qk80-plugin-stderr".into())
                .spawn(move || {
                    let reader = BufReader::new(err_stream);
                    for line in reader.lines().map_while(Result::ok) {
                        if !line.trim().is_empty() {
                            log_cb(line);
                        }
                    }
                })?;
        }

        let init = serde_json::json!({
            "type": "init",
            "plugin_dir": plugin_dir.to_string_lossy(),
            "config": config,
            "fps": fps_override,
            "preview": preview,
            "at": at_s,
        });
        writeln!(stdin, "{init}")?;
        stdin.flush()?;

        Ok(Self {
            child,
            stdin: Some(stdin),
            rx,
        })
    }

    pub fn try_recv(&self) -> Result<PluginMessage, mpsc::TryRecvError> {
        self.rx.try_recv()
    }

    pub fn recv_timeout(&self, dur: std::time::Duration) -> Result<PluginMessage, mpsc::RecvTimeoutError> {
        self.rx.recv_timeout(dur)
    }

    pub fn send_config_update(&mut self, config: &Map<String, Value>) -> std::io::Result<()> {
        if let Some(stdin) = &mut self.stdin {
            let msg = serde_json::json!({
                "type": "config_update",
                "config": config,
            });
            writeln!(stdin, "{msg}")?;
            stdin.flush()?;
        }
        Ok(())
    }

    pub fn stop(mut self) {
        if let Some(mut stdin) = self.stdin.take() {
            let _ = writeln!(stdin, "{{\"type\":\"stop\"}}");
            let _ = stdin.flush();
        }
        for _ in 0..10 {
            if let Ok(Some(_)) = self.child.try_wait() {
                return;
            }
            std::thread::sleep(std::time::Duration::from_millis(50));
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

impl Drop for PluginProcess {
    fn drop(&mut self) {
        if let Some(mut stdin) = self.stdin.take() {
            let _ = writeln!(stdin, "{{\"type\":\"stop\"}}");
            let _ = stdin.flush();
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn read_stdout_loop(mut stdout: ChildStdout, tx: mpsc::Sender<PluginMessage>) {
    let mut hdr = [0u8; 12];
    loop {
        if stdout.read_exact(&mut hdr).is_err() {
            break;
        }
        if &hdr[0..4] != BRIDGE_MAGIC {
            let _ = tx.send(PluginMessage::Error(format!(
                "Invalid bridge magic bytes: {:?}",
                &hdr[0..4]
            )));
            break;
        }
        let msg_type = hdr[4];
        let payload_len = u32::from_le_bytes([hdr[8], hdr[9], hdr[10], hdr[11]]) as usize;
        if payload_len > 2_000_000 {
            let _ = tx.send(PluginMessage::Error(format!(
                "Oversized bridge payload ({payload_len} bytes)"
            )));
            break;
        }
        let mut payload = vec![0u8; payload_len];
        if payload_len > 0 && stdout.read_exact(&mut payload).is_err() {
            break;
        }

        let msg = match msg_type {
            MSG_READY => match serde_json::from_slice::<ReadyInfo>(&payload) {
                Ok(info) => PluginMessage::Ready(info),
                Err(e) => PluginMessage::Error(format!("Bad READY JSON: {e}")),
            },
            MSG_FRAME_RGB24 => {
                if payload.len() != FRAME_RGB24_BYTES {
                    PluginMessage::Error(format!(
                        "Expected {FRAME_RGB24_BYTES} RGB24 bytes, got {}",
                        payload.len()
                    ))
                } else {
                    PluginMessage::FrameRgb24(payload)
                }
            }
            MSG_IDLE => {
                let v: Value = serde_json::from_slice(&payload).unwrap_or(Value::Null);
                let standby_text = v
                    .get("standby_text")
                    .and_then(|s| s.as_str())
                    .unwrap_or("Live paused")
                    .to_string();
                let standby_timeout_s = v
                    .get("standby_timeout_s")
                    .and_then(|n| n.as_u64())
                    .unwrap_or(10) as u16;
                PluginMessage::Idle {
                    standby_text,
                    standby_timeout_s,
                }
            }
            MSG_ERROR => {
                let v: Value = serde_json::from_slice(&payload).unwrap_or(Value::Null);
                let message = v
                    .get("message")
                    .and_then(|s| s.as_str())
                    .unwrap_or("Unknown plugin error")
                    .to_string();
                PluginMessage::Error(message)
            }
            MSG_LOG => {
                let v: Value = serde_json::from_slice(&payload).unwrap_or(Value::Null);
                let level = v
                    .get("level")
                    .and_then(|s| s.as_str())
                    .unwrap_or("info")
                    .to_string();
                let message = v
                    .get("message")
                    .and_then(|s| s.as_str())
                    .unwrap_or("")
                    .to_string();
                PluginMessage::Log { level, message }
            }
            other => PluginMessage::Error(format!("Unknown bridge message type 0x{other:02X}")),
        };

        if tx.send(msg).is_err() {
            break;
        }
    }
    let _ = tx.send(PluginMessage::Exited);
}

/// Render a single offline preview frame (`320x172` RGB24) via the plugin bridge.
pub fn render_preview_rgb24(
    paths: &AppPaths,
    plugin_dir: &Path,
    manifest: &PluginManifest,
    config: &Map<String, Value>,
    at_s: f32,
) -> anyhow::Result<Vec<u8>> {
    let logs = std::sync::Arc::new(std::sync::Mutex::new(Vec::<String>::new()));
    let logs_cb = logs.clone();
    let proc = PluginProcess::spawn(
        paths,
        plugin_dir,
        manifest,
        config,
        None,
        true,
        at_s,
        move |line| {
            if let Ok(mut g) = logs_cb.lock() {
                g.push(line);
            }
        },
    )?;

    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(120);
    loop {
        let now = std::time::Instant::now();
        if now >= deadline {
            anyhow::bail!("Plugin preview timed out after 120s");
        }
        match proc.recv_timeout(deadline - now) {
            Ok(PluginMessage::FrameRgb24(rgb)) => {
                proc.stop();
                return Ok(rgb);
            }
            Ok(PluginMessage::Idle { standby_text, .. }) => {
                proc.stop();
                anyhow::bail!("Plugin returned idle/standby ({standby_text})");
            }
            Ok(PluginMessage::Error(msg)) => {
                proc.stop();
                anyhow::bail!("Plugin error: {msg}");
            }
            Ok(PluginMessage::Exited) => {
                let err_tail = logs.lock().map(|g| g.join("\n")).unwrap_or_default();
                anyhow::bail!("Plugin exited before producing a preview frame.\n{err_tail}");
            }
            Ok(PluginMessage::Ready(_) | PluginMessage::Log { .. }) => continue,
            Err(_) => anyhow::bail!("Plugin preview timed out"),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn resolve_prefers_bundled_uv_when_no_dev_repo() {
        let tmp = std::env::temp_dir().join("qk80_bundled_uv_test");
        let _ = std::fs::remove_dir_all(&tmp);
        let runtime_dir = tmp.join("runtime");
        std::fs::create_dir_all(&runtime_dir).unwrap();
        let uv_name = if cfg!(windows) { "uv.exe" } else { "uv" };
        let uv_path = runtime_dir.join(uv_name);
        std::fs::write(&uv_path, b"stub").unwrap();

        let paths = AppPaths {
            exe_dir: tmp.clone(),
            data_dir: tmp.clone(),
            config_dir: tmp.join("config"),
            plugin_config_dir: tmp.join("config").join("plugins"),
            plugins_dir: tmp.join("plugins"),
            cache_dir: tmp.join("cache"),
            previews_cache_dir: tmp.join("cache").join("previews"),
            runtime_dir: runtime_dir.clone(),
            sdk_dir: runtime_dir.join("sdk"),
            lock_file: tmp.join("daemon.lock"),
            is_portable: true,
            dev_repo_root: None,
        };
        let manifest: PluginManifest = serde_json::from_value(serde_json::json!({
            "id": "demo",
            "name": "Demo",
            "version": "1.0.0",
            "author": "test",
            "description": "test",
            "runtime": "python",
            "entry": "main.py",
            "dependencies": ["pillow>=10.0.0"]
        }))
        .unwrap();

        match resolve_python_runtime(&paths, &manifest).unwrap() {
            PythonRuntime::Uv {
                uv_exe,
                dependencies,
            } => {
                assert_eq!(uv_exe, uv_path);
                assert_eq!(dependencies, vec!["pillow>=10.0.0".to_string()]);
            }
            PythonRuntime::Python(p) => {
                panic!("Expected bundled uv, got system python: {}", p.display());
            }
        }

        let _ = std::fs::remove_dir_all(&tmp);
    }
}
