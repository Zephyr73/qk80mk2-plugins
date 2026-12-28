//! Background service daemon owning USB CDC, active plugin subprocess, and local IPC.

use std::collections::VecDeque;
use std::io::{BufRead, BufReader, Write};
use std::net::{TcpListener, TcpStream};
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::time::{Duration, Instant};

use rand::RngCore;
use serde_json::{Map, Value};

use crate::canvas::{LiveCanvas, StreamStats};
use crate::config_store::{
    load_plugin_config, reset_plugin_config, save_plugin_config, AppConfig,
};
use crate::ipc::{
    remove_lock, write_lock, DaemonLock, DaemonStatus, IpcEnvelope, IpcRequest, IpcResponse,
};
use crate::marketplace::{
    fetch_registry, find_plugin, install_from_local_path, install_from_marketplace,
    list_installed_plugins, uninstall_plugin,
};
use crate::paths::AppPaths;
use crate::plugin_host::{PluginMessage, PluginProcess};
use crate::transport::{list_serial_ports, CdcTransport};

const MAX_LOG_LINES: usize = 200;
const HEARTBEAT_INTERVAL: Duration = Duration::from_secs(4);
const RECONNECT_INTERVAL: Duration = Duration::from_secs(2);

#[derive(Debug, Clone)]
pub struct SharedSnapshot {
    pub status: DaemonStatus,
    pub frame_rev: u64,
    pub latest_rgb24: Option<Vec<u8>>,
    pub logs: Vec<String>,
    pub show_window_requested: bool,
    pub registry_url: String,
    pub configured_port: Option<String>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DaemonRevisions {
    pub status_rev: u64,
    pub stats_rev: u64,
    pub frame_rev: u64,
    pub log_rev: u64,
    pub show_window_requested: bool,
}

#[derive(Debug, Clone)]
pub struct UiPollSnapshot {
    pub status: DaemonStatus,
    pub status_rev: u64,
    pub stats_rev: u64,
    pub frame_rev: u64,
    pub log_rev: u64,
    pub new_rgb24: Option<Vec<u8>>,
    pub new_logs: Option<Vec<String>>,
    pub show_window_requested: bool,
    pub registry_url: String,
    pub configured_port: Option<String>,
}

struct InnerState {
    connected: bool,
    port_name: Option<String>,
    active_plugin: Option<String>,
    paused: bool,
    standby_text: Option<String>,
    stats: StreamStats,
    last_error: Option<String>,
    status_rev: u64,
    stats_rev: u64,
    frame_rev: u64,
    log_rev: u64,
    latest_rgb24: Option<Vec<u8>>,
    logs: VecDeque<String>,
    show_window_requested: bool,
    app_config: AppConfig,
}

impl InnerState {
    fn bump_status(&mut self) {
        self.status_rev = self.status_rev.wrapping_add(1);
    }

    fn bump_stats(&mut self) {
        self.stats_rev = self.stats_rev.wrapping_add(1);
    }

    fn push_log_line(&mut self, msg: String) {
        if self.logs.len() >= MAX_LOG_LINES {
            self.logs.pop_front();
        }
        self.logs.push_back(msg);
        self.log_rev = self.log_rev.wrapping_add(1);
    }

    fn revisions(&self) -> DaemonRevisions {
        DaemonRevisions {
            status_rev: self.status_rev,
            stats_rev: self.stats_rev,
            frame_rev: self.frame_rev,
            log_rev: self.log_rev,
            show_window_requested: self.show_window_requested,
        }
    }

    fn poll_ui(
        &mut self,
        running: bool,
        want_frame_after: Option<u64>,
        want_logs_after: Option<u64>,
    ) -> UiPollSnapshot {
        let show_req = self.show_window_requested;
        self.show_window_requested = false;
        let new_rgb24 = want_frame_after
            .filter(|&rev| rev != self.frame_rev)
            .and_then(|_| self.latest_rgb24.clone());
        let new_logs = want_logs_after
            .filter(|&rev| rev != self.log_rev)
            .map(|_| self.logs.iter().cloned().collect());
        UiPollSnapshot {
            status: DaemonStatus {
                running,
                connected: self.connected,
                port_name: self.port_name.clone(),
                active_plugin: self.active_plugin.clone(),
                paused: self.paused,
                standby_text: self.standby_text.clone(),
                stats: self.stats.clone(),
                last_error: self.last_error.clone(),
            },
            status_rev: self.status_rev,
            stats_rev: self.stats_rev,
            frame_rev: self.frame_rev,
            log_rev: self.log_rev,
            new_rgb24,
            new_logs,
            show_window_requested: show_req,
            registry_url: self.app_config.registry_url.clone(),
            configured_port: self.app_config.port.clone(),
        }
    }
}

enum WorkerCommand {
    StartPlugin(String),
    StopPlugin,
    SetPaused(bool),
    Standby { text: String, timeout_s: u16 },
    ConfigChanged { id: String, config: Map<String, Value> },
    SetPort(Option<String>),
    Shutdown,
}

#[derive(Clone)]
pub struct DaemonHandle {
    pub paths: AppPaths,
    state: Arc<Mutex<InnerState>>,
    cmd_tx: mpsc::Sender<WorkerCommand>,
    running: Arc<AtomicBool>,
}

impl DaemonHandle {
    pub fn start(paths: AppPaths) -> anyhow::Result<Self> {
        paths.ensure_dirs()?;
        let app_config = AppConfig::load(&paths);
        let initial_plugin = app_config.active_plugin.clone();
        let initial_paused = app_config.paused;

        let state = Arc::new(Mutex::new(InnerState {
            connected: false,
            port_name: None,
            active_plugin: initial_plugin.clone(),
            paused: initial_paused,
            standby_text: None,
            stats: StreamStats::default(),
            last_error: None,
            status_rev: 0,
            stats_rev: 0,
            frame_rev: 0,
            log_rev: 0,
            latest_rgb24: None,
            logs: VecDeque::new(),
            show_window_requested: false,
            app_config,
        }));

        let (cmd_tx, cmd_rx) = mpsc::channel::<WorkerCommand>();
        let running = Arc::new(AtomicBool::new(true));

        let handle = Self {
            paths: paths.clone(),
            state: state.clone(),
            cmd_tx: cmd_tx.clone(),
            running: running.clone(),
        };

        // Start authenticated localhost IPC server
        let listener = TcpListener::bind("127.0.0.1:0")?;
        let port = listener.local_addr()?.port();
        listener.set_nonblocking(true)?;
        let mut token_bytes = [0u8; 16];
        rand::thread_rng().fill_bytes(&mut token_bytes);
        let token = hex::encode(token_bytes);
        write_lock(
            &paths,
            &DaemonLock {
                pid: std::process::id(),
                port,
                token: token.clone(),
            },
        )?;

        let ipc_handle = handle.clone();
        let ipc_running = running.clone();
        std::thread::Builder::new()
            .name("qk80-ipc".into())
            .spawn(move || ipc_loop(listener, token, ipc_handle, ipc_running))?;

        // Start main hardware/plugin worker thread
        let worker_paths = paths.clone();
        let worker_state = state.clone();
        let worker_running = running.clone();
        std::thread::Builder::new()
            .name("qk80-worker".into())
            .spawn(move || worker_loop(worker_paths, worker_state, cmd_rx, worker_running))?;

        handle.push_log(format!(
            "Daemon started (IPC 127.0.0.1:{port}, portable={})",
            paths.is_portable
        ));

        if let Some(pid) = initial_plugin {
            if !initial_paused {
                let _ = cmd_tx.send(WorkerCommand::StartPlugin(pid));
            }
        }

        Ok(handle)
    }

    pub fn push_log(&self, line: impl Into<String>) {
        let msg = format!(
            "[{}] {}",
            chrono::Local::now().format("%H:%M:%S"),
            line.into()
        );
        if let Ok(mut st) = self.state.lock() {
            st.push_log_line(msg);
        }
    }

    pub fn revisions(&self) -> DaemonRevisions {
        self.state.lock().unwrap().revisions()
    }

    pub fn poll_ui(
        &self,
        want_frame_after: Option<u64>,
        want_logs_after: Option<u64>,
    ) -> UiPollSnapshot {
        let running = self.running.load(Ordering::SeqCst);
        self.state
            .lock()
            .unwrap()
            .poll_ui(running, want_frame_after, want_logs_after)
    }

    pub fn snapshot(&self) -> SharedSnapshot {
        let mut st = self.state.lock().unwrap();
        let show_req = st.show_window_requested;
        st.show_window_requested = false;
        SharedSnapshot {
            status: DaemonStatus {
                running: self.running.load(Ordering::SeqCst),
                connected: st.connected,
                port_name: st.port_name.clone(),
                active_plugin: st.active_plugin.clone(),
                paused: st.paused,
                standby_text: st.standby_text.clone(),
                stats: st.stats.clone(),
                last_error: st.last_error.clone(),
            },
            frame_rev: st.frame_rev,
            latest_rgb24: st.latest_rgb24.clone(),
            logs: st.logs.iter().cloned().collect(),
            show_window_requested: show_req,
            registry_url: st.app_config.registry_url.clone(),
            configured_port: st.app_config.port.clone(),
        }
    }

    pub fn set_registry_url(&self, url: String) -> anyhow::Result<()> {
        let mut st = self.state.lock().unwrap();
        st.app_config.registry_url = url;
        st.bump_status();
        st.app_config.save(&self.paths)
    }

    pub fn handle_request(&self, req: IpcRequest) -> IpcResponse {
        match req {
            IpcRequest::Ping => IpcResponse::Ok {
                message: "pong".into(),
            },
            IpcRequest::ShowWindow => {
                if let Ok(mut st) = self.state.lock() {
                    st.show_window_requested = true;
                }
                IpcResponse::Ok {
                    message: "showing window".into(),
                }
            }
            IpcRequest::Status => IpcResponse::Status {
                status: self.snapshot().status,
            },
            IpcRequest::ListPlugins => IpcResponse::Plugins {
                plugins: list_installed_plugins(&self.paths),
            },
            IpcRequest::StartPlugin { id } => {
                if find_plugin(&self.paths, &id).is_none() {
                    return IpcResponse::Error {
                        message: format!("Plugin '{id}' is not installed"),
                    };
                }
                {
                    let mut st = self.state.lock().unwrap();
                    st.active_plugin = Some(id.clone());
                    st.paused = false;
                    st.app_config.active_plugin = Some(id.clone());
                    st.app_config.paused = false;
                    st.bump_status();
                    let _ = st.app_config.save(&self.paths);
                }
                let _ = self.cmd_tx.send(WorkerCommand::StartPlugin(id.clone()));
                IpcResponse::Ok {
                    message: format!("Activated plugin '{id}'"),
                }
            }
            IpcRequest::Pause { paused } => {
                {
                    let mut st = self.state.lock().unwrap();
                    st.paused = paused;
                    st.app_config.paused = paused;
                    st.bump_status();
                    let _ = st.app_config.save(&self.paths);
                }
                let _ = self.cmd_tx.send(WorkerCommand::SetPaused(paused));
                IpcResponse::Ok {
                    message: if paused {
                        "Paused".into()
                    } else {
                        "Resumed".into()
                    },
                }
            }
            IpcRequest::StopPlugin => {
                {
                    let mut st = self.state.lock().unwrap();
                    st.active_plugin = None;
                    st.app_config.active_plugin = None;
                    st.bump_status();
                    let _ = st.app_config.save(&self.paths);
                }
                let _ = self.cmd_tx.send(WorkerCommand::StopPlugin);
                IpcResponse::Ok {
                    message: "Stopped active plugin".into(),
                }
            }
            IpcRequest::Standby { text, timeout_s } => {
                let _ = self.cmd_tx.send(WorkerCommand::Standby { text, timeout_s });
                IpcResponse::Ok {
                    message: "Sent standby config".into(),
                }
            }
            IpcRequest::GetConfig { id } => match find_plugin(&self.paths, &id) {
                Some(p) => {
                    let values = load_plugin_config(&self.paths, &p.id, &p.manifest.config_schema);
                    IpcResponse::Config { id: p.id, values }
                }
                None => IpcResponse::Error {
                    message: format!("Plugin '{id}' not found"),
                },
            },
            IpcRequest::SetConfig { id, updates } => match find_plugin(&self.paths, &id) {
                Some(p) => {
                    match save_plugin_config(&self.paths, &p.id, &p.manifest.config_schema, &updates, true) {
                        Ok(merged) => {
                            let _ = self.cmd_tx.send(WorkerCommand::ConfigChanged {
                                id: p.id.clone(),
                                config: merged.clone(),
                            });
                            self.push_log(format!("Updated config for '{}'", p.id));
                            IpcResponse::Config {
                                id: p.id,
                                values: merged,
                            }
                        }
                        Err(e) => IpcResponse::Error {
                            message: e.to_string(),
                        },
                    }
                }
                None => IpcResponse::Error {
                    message: format!("Plugin '{id}' not found"),
                },
            },
            IpcRequest::ResetConfig { id } => match find_plugin(&self.paths, &id) {
                Some(p) => match reset_plugin_config(&self.paths, &p.id, &p.manifest.config_schema) {
                    Ok(merged) => {
                        let _ = self.cmd_tx.send(WorkerCommand::ConfigChanged {
                            id: p.id.clone(),
                            config: merged.clone(),
                        });
                        self.push_log(format!("Reset config for '{}' to defaults", p.id));
                        IpcResponse::Config {
                            id: p.id,
                            values: merged,
                        }
                    }
                    Err(e) => IpcResponse::Error {
                        message: e.to_string(),
                    },
                },
                None => IpcResponse::Error {
                    message: format!("Plugin '{id}' not found"),
                },
            },
            IpcRequest::MarketList { refresh } => {
                let url = self.state.lock().unwrap().app_config.registry_url.clone();
                match fetch_registry(&self.paths, &url, refresh) {
                    Ok(registry) => IpcResponse::Market { registry },
                    Err(e) => IpcResponse::Error {
                        message: e.to_string(),
                    },
                }
            }
            IpcRequest::MarketInstall { target } => {
                let path = Path::new(&target);
                let res = if path.is_dir() && path.join("plugin.json").is_file() {
                    install_from_local_path(&self.paths, path)
                } else {
                    let url = self.state.lock().unwrap().app_config.registry_url.clone();
                    install_from_marketplace(&self.paths, &url, &target)
                };
                match res {
                    Ok(inst) => {
                        self.push_log(format!("Installed '{}' v{}", inst.id, inst.manifest.version));
                        IpcResponse::Ok {
                            message: format!("Installed '{}' v{}", inst.id, inst.manifest.version),
                        }
                    }
                    Err(e) => IpcResponse::Error {
                        message: e.to_string(),
                    },
                }
            }
            IpcRequest::MarketUpdate { id } => {
                let url = self.state.lock().unwrap().app_config.registry_url.clone();
                let targets: Vec<String> = match id {
                    Some(one) => vec![one],
                    None => list_installed_plugins(&self.paths)
                        .into_iter()
                        .filter(|p| p.source == "installed")
                        .map(|p| p.id)
                        .collect(),
                };
                let mut updated = Vec::new();
                for tid in targets {
                    match install_from_marketplace(&self.paths, &url, &tid) {
                        Ok(inst) => updated.push(format!("{}@{}", inst.id, inst.manifest.version)),
                        Err(e) => {
                            return IpcResponse::Error {
                                message: format!("Failed updating '{tid}': {e}"),
                            };
                        }
                    }
                }
                IpcResponse::Ok {
                    message: if updated.is_empty() {
                        "No installed plugins to update".into()
                    } else {
                        format!("Updated: {}", updated.join(", "))
                    },
                }
            }
            IpcRequest::MarketUninstall { id } => {
                let was_active = self
                    .state
                    .lock()
                    .unwrap()
                    .active_plugin
                    .as_deref()
                    .is_some_and(|a| a.eq_ignore_ascii_case(&id));
                if was_active {
                    let _ = self.cmd_tx.send(WorkerCommand::StopPlugin);
                }
                match uninstall_plugin(&self.paths, &id) {
                    Ok(true) => {
                        self.push_log(format!("Uninstalled '{id}'"));
                        IpcResponse::Ok {
                            message: format!("Uninstalled '{id}'"),
                        }
                    }
                    Ok(false) => IpcResponse::Error {
                        message: format!("Plugin '{id}' is not installed in portable plugins dir"),
                    },
                    Err(e) => IpcResponse::Error {
                        message: e.to_string(),
                    },
                }
            }
            IpcRequest::ListPorts => IpcResponse::Ports {
                ports: list_serial_ports(),
            },
            IpcRequest::SetPort { port } => {
                {
                    let mut st = self.state.lock().unwrap();
                    st.app_config.port = port.clone();
                    st.bump_status();
                    let _ = st.app_config.save(&self.paths);
                }
                let _ = self.cmd_tx.send(WorkerCommand::SetPort(port));
                IpcResponse::Ok {
                    message: "Updated serial port preference".into(),
                }
            }
            IpcRequest::GetLogs => IpcResponse::Logs {
                lines: self.snapshot().logs,
            },
            IpcRequest::Shutdown => {
                self.shutdown();
                IpcResponse::Ok {
                    message: "Shutting down".into(),
                }
            }
        }
    }

    pub fn shutdown(&self) {
        if self.running.swap(false, Ordering::SeqCst) {
            let _ = self.cmd_tx.send(WorkerCommand::Shutdown);
            remove_lock(&self.paths);
        }
    }
}

fn ipc_loop(
    listener: TcpListener,
    token: String,
    handle: DaemonHandle,
    running: Arc<AtomicBool>,
) {
    while running.load(Ordering::SeqCst) {
        match listener.accept() {
            Ok((stream, _)) => {
                handle_ipc_client(stream, &token, &handle);
            }
            Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                std::thread::sleep(Duration::from_millis(50));
            }
            Err(_) => {
                std::thread::sleep(Duration::from_millis(100));
            }
        }
    }
}

fn handle_ipc_client(stream: TcpStream, expected_token: &str, handle: &DaemonHandle) {
    let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(5)));
    let mut reader = BufReader::new(match stream.try_clone() {
        Ok(s) => s,
        Err(_) => return,
    });
    let mut line = String::new();
    if reader.read_line(&mut line).is_err() || line.trim().is_empty() {
        return;
    }

    let resp = match serde_json::from_str::<IpcEnvelope>(&line) {
        Ok(env) if env.token == expected_token => handle.handle_request(env.request),
        Ok(_) => IpcResponse::Error {
            message: "Unauthorized IPC token".into(),
        },
        Err(e) => IpcResponse::Error {
            message: format!("Invalid IPC request: {e}"),
        },
    };

    let mut writer = stream;
    if let Ok(json) = serde_json::to_string(&resp) {
        let _ = writeln!(writer, "{json}");
        let _ = writer.flush();
    }
}

fn append_log(state: &Arc<Mutex<InnerState>>, msg: impl Into<String>) {
    let line = format!(
        "[{}] {}",
        chrono::Local::now().format("%H:%M:%S"),
        msg.into()
    );
    if let Ok(mut st) = state.lock() {
        st.push_log_line(line);
    }
}

fn worker_loop(
    paths: AppPaths,
    state: Arc<Mutex<InnerState>>,
    cmd_rx: mpsc::Receiver<WorkerCommand>,
    running: Arc<AtomicBool>,
) {
    let mut canvas: Option<LiveCanvas<CdcTransport>> = None;
    let mut active_proc: Option<PluginProcess> = None;
    let mut active_id: Option<String> = None;
    let mut configured_port: Option<String> = state.lock().unwrap().app_config.port.clone();
    let mut last_reconnect = Instant::now() - RECONNECT_INTERVAL;
    let mut last_hb = Instant::now();
    let mut standby_sent = false;
    let mut streaming_active = false;
    let mut desired_plugin: Option<String> = None;
    let mut paused = state.lock().unwrap().paused;

    while running.load(Ordering::SeqCst) {
        // 1. Drain commands
        while let Ok(cmd) = cmd_rx.try_recv() {
            match cmd {
                WorkerCommand::StartPlugin(id) => {
                    desired_plugin = Some(id);
                    paused = false;
                }
                WorkerCommand::StopPlugin => {
                    desired_plugin = None;
                    if let Some(p) = active_proc.take() {
                        p.stop();
                    }
                    active_id = None;
                    if let Some(c) = &mut canvas {
                        let _ = c.disconnect();
                    }
                    streaming_active = false;
                    standby_sent = true;
                    if let Ok(mut st) = state.lock() {
                        st.latest_rgb24 = None;
                        st.frame_rev = st.frame_rev.wrapping_add(1);
                        st.standby_text = None;
                        st.bump_status();
                    }
                }
                WorkerCommand::SetPaused(p) => {
                    paused = p;
                    if p {
                        if let Some(proc) = active_proc.take() {
                            proc.stop();
                        }
                        active_id = None;
                        if let Some(c) = &mut canvas {
                            let _ = c.set_standby("Live paused", 10);
                            let _ = c.disconnect();
                        }
                        streaming_active = false;
                        standby_sent = true;
                        append_log(&state, "Paused live streaming");
                    }
                }
                WorkerCommand::Standby { text, timeout_s } => {
                    if let Some(c) = &mut canvas {
                        let _ = c.set_standby(&text, timeout_s);
                        let _ = c.disconnect();
                    }
                    if let Ok(mut st) = state.lock() {
                        st.standby_text = Some(text);
                        st.bump_status();
                    }
                    streaming_active = false;
                    standby_sent = true;
                }
                WorkerCommand::ConfigChanged { id, config } => {
                    if active_id.as_deref() == Some(id.as_str()) {
                        if let Some(proc) = &mut active_proc {
                            let _ = proc.send_config_update(&config);
                        }
                    }
                }
                WorkerCommand::SetPort(port) => {
                    configured_port = port;
                    if let Some(mut c) = canvas.take() {
                        let _ = c.disconnect();
                    }
                    if let Ok(mut st) = state.lock() {
                        st.connected = false;
                        st.port_name = None;
                        st.bump_status();
                    }
                    last_reconnect = Instant::now() - RECONNECT_INTERVAL;
                }
                WorkerCommand::Shutdown => {
                    running.store(false, Ordering::SeqCst);
                    break;
                }
            }
        }

        if !running.load(Ordering::SeqCst) {
            break;
        }

        // 2. Ensure keyboard serial connection
        if canvas.is_none() && last_reconnect.elapsed() >= RECONNECT_INTERVAL {
            last_reconnect = Instant::now();
            match CdcTransport::open(configured_port.as_deref()) {
                Ok(t) => {
                    let pname = t.port_name.clone();
                    append_log(&state, format!("Connected to QK80 MK2 on {pname}"));
                    canvas = Some(LiveCanvas::new(t));
                    standby_sent = false;
                    streaming_active = false;
                    if let Ok(mut st) = state.lock() {
                        st.connected = true;
                        st.port_name = Some(pname);
                        st.last_error = None;
                        st.bump_status();
                    }
                }
                Err(e) => {
                    if let Ok(mut st) = state.lock() {
                        let msg = e.to_string();
                        if st.connected || st.port_name.is_some() || st.last_error.as_deref() != Some(msg.as_str()) {
                            st.connected = false;
                            st.port_name = None;
                            st.last_error = Some(msg);
                            st.bump_status();
                        }
                    }
                }
            }
        }

        // 3. Ensure desired plugin process matches state
        if !paused {
            if let Some(target_id) = desired_plugin.clone() {
                if active_id.as_deref() != Some(target_id.as_str()) {
                    if let Some(p) = active_proc.take() {
                        p.stop();
                    }
                    match find_plugin(&paths, &target_id) {
                        Some(inst) => {
                            let cfg = load_plugin_config(&paths, &inst.id, &inst.manifest.config_schema);
                            let log_state = state.clone();
                            let pid_log = inst.id.clone();
                            match PluginProcess::spawn(
                                &paths,
                                &inst.dir,
                                &inst.manifest,
                                &cfg,
                                None,
                                false,
                                0.0,
                                move |line| append_log(&log_state, format!("[{pid_log}] {line}")),
                            ) {
                                Ok(proc) => {
                                    active_proc = Some(proc);
                                    active_id = Some(inst.id.clone());
                                    standby_sent = false;
                                    streaming_active = false;
                                    if let Some(c) = &mut canvas {
                                        c.reset_cache();
                                    }
                                    if let Ok(mut st) = state.lock() {
                                        st.latest_rgb24 = None;
                                        st.frame_rev = st.frame_rev.wrapping_add(1);
                                        st.standby_text = None;
                                        st.last_error = None;
                                        st.bump_status();
                                    }
                                    append_log(&state, format!("Started plugin '{}'", inst.id));
                                }
                                Err(e) => {
                                    append_log(&state, format!("Failed starting '{}': {e}", inst.id));
                                    if let Ok(mut st) = state.lock() {
                                        st.last_error = Some(e.to_string());
                                        st.bump_status();
                                    }
                                    desired_plugin = None;
                                }
                            }
                        }
                        None => {
                            append_log(&state, format!("Plugin '{target_id}' not found"));
                            desired_plugin = None;
                        }
                    }
                }
            }
        }

        // 4. Drain plugin messages
        let mut proc_died = false;
        let mut hw_failed = false;
        if let Some(proc) = &active_proc {
            let mut latest_frame: Option<Vec<u8>> = None;
            let mut idle_info: Option<(String, u16)> = None;

            loop {
                match proc.try_recv() {
                    Ok(PluginMessage::Ready(info)) => {
                        append_log(&state, format!("Plugin '{}' ready ({:.1} fps)", info.name, info.fps));
                        if let Some(c) = &mut canvas {
                            if c.set_standby(&info.standby_text, info.standby_timeout_s).is_err() {
                                hw_failed = true;
                            }
                        }
                        if let Ok(mut st) = state.lock() {
                            st.standby_text = Some(info.standby_text);
                            st.bump_status();
                        }
                    }
                    Ok(PluginMessage::FrameRgb24(rgb)) => {
                        latest_frame = Some(rgb);
                        idle_info = None;
                    }
                    Ok(PluginMessage::Idle {
                        standby_text,
                        standby_timeout_s,
                    }) => {
                        latest_frame = None;
                        idle_info = Some((standby_text, standby_timeout_s));
                    }
                    Ok(PluginMessage::Log { level, message }) => {
                        append_log(&state, format!("[{level}] {message}"));
                    }
                    Ok(PluginMessage::Error(err)) => {
                        append_log(&state, format!("Plugin error: {err}"));
                        if let Ok(mut st) = state.lock() {
                            st.last_error = Some(err);
                            st.bump_status();
                        }
                    }
                    Ok(PluginMessage::Exited) => {
                        proc_died = true;
                        break;
                    }
                    Err(mpsc::TryRecvError::Empty) => break,
                    Err(mpsc::TryRecvError::Disconnected) => {
                        proc_died = true;
                        break;
                    }
                }
            }

            if let Some(rgb) = latest_frame {
                standby_sent = false;
                streaming_active = true;
                if let Ok(mut st) = state.lock() {
                    st.latest_rgb24 = Some(rgb.clone());
                    st.frame_rev = st.frame_rev.wrapping_add(1);
                }
                if let Some(c) = &mut canvas {
                    match c.push_rgb24(&rgb, false) {
                        Ok(Some(_)) => {
                            last_hb = Instant::now();
                            if let Ok(mut st) = state.lock() {
                                st.stats = c.stats.clone();
                                st.bump_stats();
                            }
                        }
                        Ok(None) => {
                            if last_hb.elapsed() >= HEARTBEAT_INTERVAL {
                                if c.heartbeat().is_err() {
                                    hw_failed = true;
                                } else {
                                    last_hb = Instant::now();
                                    if let Ok(mut st) = state.lock() {
                                        st.stats = c.stats.clone();
                                        st.bump_stats();
                                    }
                                }
                            }
                        }
                        Err(e) => {
                            append_log(&state, format!("USB write error: {e}"));
                            hw_failed = true;
                        }
                    }
                }
            } else if let Some((st_text, st_timeout)) = idle_info {
                if streaming_active || !standby_sent {
                    if let Some(c) = &mut canvas {
                        let _ = c.set_standby(&st_text, st_timeout);
                        if c.disconnect().is_err() {
                            hw_failed = true;
                        }
                    }
                    if let Ok(mut st) = state.lock() {
                        st.standby_text = Some(st_text);
                        st.bump_status();
                    }
                    streaming_active = false;
                    standby_sent = true;
                }
            }
        } else if streaming_active && !standby_sent {
            if let Some(c) = &mut canvas {
                let _ = c.disconnect();
            }
            streaming_active = false;
            standby_sent = true;
        }

        if proc_died {
            append_log(&state, "Active plugin exited — returning to standby");
            if let Some(p) = active_proc.take() {
                drop(p);
            }
            active_id = None;
            desired_plugin = None;
            if let Some(c) = &mut canvas {
                let _ = c.disconnect();
            }
            streaming_active = false;
            standby_sent = true;
        }

        if hw_failed {
            canvas = None;
            if let Ok(mut st) = state.lock() {
                st.connected = false;
                st.port_name = None;
                st.bump_status();
            }
        }

        std::thread::sleep(Duration::from_millis(25));
    }

    // Clean shutdown: stop plugin and release keyboard back to standby clock
    if let Some(p) = active_proc.take() {
        p.stop();
    }
    if let Some(c) = &mut canvas {
        let _ = c.disconnect();
    }
    remove_lock(&paths);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn revisions_and_poll_ui_avoid_redundant_clones() {
        let mut st = InnerState {
            connected: false,
            port_name: None,
            active_plugin: Some("music".into()),
            paused: false,
            standby_text: None,
            stats: StreamStats::default(),
            last_error: None,
            status_rev: 0,
            stats_rev: 0,
            frame_rev: 1,
            log_rev: 0,
            latest_rgb24: Some(vec![1, 2, 3]),
            logs: VecDeque::new(),
            show_window_requested: false,
            app_config: AppConfig::default(),
        };

        st.push_log_line("hello".into());
        assert_eq!(st.revisions().log_rev, 1);

        // Skipping frame/logs when not wanted or already up to date avoids clones
        let p0 = st.poll_ui(true, None, None);
        assert!(p0.new_rgb24.is_none());
        assert!(p0.new_logs.is_none());

        let p1 = st.poll_ui(true, Some(1), Some(1));
        assert!(p1.new_rgb24.is_none());
        assert!(p1.new_logs.is_none());

        // Requesting older revisions returns the updated payloads
        let p2 = st.poll_ui(true, Some(0), Some(0));
        assert_eq!(p2.new_rgb24.as_deref(), Some(&[1, 2, 3][..]));
        assert_eq!(p2.new_logs.as_deref(), Some(&["hello".to_string()][..]));

        // show_window_requested is peeked by revisions() and cleared by poll_ui()
        st.show_window_requested = true;
        assert!(st.revisions().show_window_requested);
        assert!(st.revisions().show_window_requested);
        assert!(st.poll_ui(true, None, None).show_window_requested);
        assert!(!st.revisions().show_window_requested);

        st.bump_status();
        st.bump_stats();
        assert_eq!(st.revisions().status_rev, 1);
        assert_eq!(st.revisions().stats_rev, 1);
    }
}
