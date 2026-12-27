//! Authenticated localhost JSON-lines IPC between `qk80-app` daemon and `qk80` CLI.

use std::io::{BufRead, BufReader, Write};
use std::net::TcpStream;
use std::time::Duration;

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

use crate::canvas::StreamStats;
use crate::manifest::{RegistryIndex};
use crate::marketplace::InstalledPlugin;
use crate::paths::AppPaths;
use crate::transport::DetectedPort;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DaemonLock {
    pub pid: u32,
    pub port: u16,
    pub token: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DaemonStatus {
    pub running: bool,
    pub connected: bool,
    pub port_name: Option<String>,
    pub active_plugin: Option<String>,
    pub paused: bool,
    pub standby_text: Option<String>,
    pub stats: StreamStats,
    pub last_error: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct IpcEnvelope {
    pub token: String,
    pub request: IpcRequest,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "cmd", rename_all = "snake_case")]
pub enum IpcRequest {
    Ping,
    Status,
    ShowWindow,
    ListPlugins,
    StartPlugin { id: String },
    Pause { paused: bool },
    StopPlugin,
    Standby { text: String, timeout_s: u16 },
    GetConfig { id: String },
    SetConfig { id: String, updates: Map<String, Value> },
    ResetConfig { id: String },
    MarketList { refresh: bool },
    MarketInstall { target: String },
    MarketUpdate { id: Option<String> },
    MarketUninstall { id: String },
    ListPorts,
    SetPort { port: Option<String> },
    GetLogs,
    Shutdown,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum IpcResponse {
    Ok {
        #[serde(default)]
        message: String,
    },
    Error {
        message: String,
    },
    Status {
        status: DaemonStatus,
    },
    Plugins {
        plugins: Vec<InstalledPlugin>,
    },
    Config {
        id: String,
        values: Map<String, Value>,
    },
    Market {
        registry: RegistryIndex,
    },
    Ports {
        ports: Vec<DetectedPort>,
    },
    Logs {
        lines: Vec<String>,
    },
}

pub fn read_lock(paths: &AppPaths) -> Option<DaemonLock> {
    let text = std::fs::read_to_string(&paths.lock_file).ok()?;
    serde_json::from_str(&text).ok()
}

pub fn write_lock(paths: &AppPaths, lock: &DaemonLock) -> anyhow::Result<()> {
    paths.ensure_dirs()?;
    let json = serde_json::to_string_pretty(lock)?;
    std::fs::write(&paths.lock_file, json)?;
    Ok(())
}

pub fn remove_lock(paths: &AppPaths) {
    let _ = std::fs::remove_file(&paths.lock_file);
}

pub fn send_request(paths: &AppPaths, request: IpcRequest) -> anyhow::Result<IpcResponse> {
    let lock = read_lock(paths).ok_or_else(|| anyhow::anyhow!("Daemon service is not running"))?;
    let addr = format!("127.0.0.1:{}", lock.port);
    let mut stream = TcpStream::connect_timeout(
        &addr.parse()?,
        Duration::from_millis(800),
    )?;
    stream.set_read_timeout(Some(Duration::from_secs(30)))?;
    stream.set_write_timeout(Some(Duration::from_secs(5)))?;

    let env = IpcEnvelope {
        token: lock.token,
        request,
    };
    let line = serde_json::to_string(&env)?;
    writeln!(stream, "{line}")?;
    stream.flush()?;

    let mut reader = BufReader::new(stream);
    let mut resp_line = String::new();
    reader.read_line(&mut resp_line)?;
    if resp_line.trim().is_empty() {
        anyhow::bail!("Empty response from daemon service");
    }
    Ok(serde_json::from_str(&resp_line)?)
}

pub fn is_daemon_running(paths: &AppPaths) -> bool {
    matches!(send_request(paths, IpcRequest::Ping), Ok(IpcResponse::Ok { .. }))
}
