//! Full-parity CLI for QK80 MK2 Live Display (`qk80`).
//!
//! Works standalone (no GUI or background service required) AND can also
//! control the running `qk80-app` tray daemon over authenticated local IPC.

use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use anyhow::Context;
use clap::{Parser, Subcommand};
use image::imageops::FilterType;
use qk80_core::canvas::LiveCanvas;
use qk80_core::config_store::{
    load_plugin_config, reset_plugin_config, save_plugin_config, AppConfig,
};
use qk80_core::ipc::{is_daemon_running, send_request, IpcRequest, IpcResponse};
use qk80_core::manifest::{
    format_config_value, parse_cli_value, ConfigField, ConfigFieldType, PluginManifest,
};
use qk80_core::marketplace::{
    fetch_registry, find_plugin, install_from_local_path, install_from_marketplace,
    list_installed_plugins, uninstall_plugin,
};
use qk80_core::paths::AppPaths;
use qk80_core::plugin_host::{render_preview_rgb24, PluginMessage, PluginProcess};
use qk80_core::protocol::{LCD_HEIGHT, LCD_WIDTH};
use qk80_core::startup::{is_autostart_enabled, set_autostart_enabled};
use qk80_core::transport::{list_serial_ports, CdcTransport};
use serde_json::{Map, Value};

#[derive(Parser)]
#[command(
    name = "qk80",
    version,
    about = "CLI host, marketplace manager, and plugin runner for QK80 MK2 'Live' firmware"
)]
struct Cli {
    #[command(subcommand)]
    command: Commands,
}

#[derive(Subcommand)]
enum Commands {
    /// List installed and workspace plugins
    List,
    /// Show serial port, daemon, and active plugin status
    Status,
    /// List available serial ports (highlighting QK80 MK2 514B:4D02)
    Ports,
    /// Stream a plugin directly over USB CDC (no GUI or daemon needed)
    Run {
        /// Plugin id or path to a local plugin folder
        plugin: String,
        #[arg(long)]
        port: Option<String>,
        #[arg(long)]
        fps: Option<f32>,
        #[arg(long, default_value_t = 0.0)]
        seconds: f32,
        /// One-shot config override (KEY=VALUE), repeatable
        #[arg(long = "set", value_name = "KEY=VALUE")]
        overrides: Vec<String>,
        #[arg(long)]
        verbose: bool,
    },
    /// Render a single offline preview frame to PNG
    Preview {
        /// Plugin id or path to a local plugin folder
        plugin: String,
        #[arg(long, short, default_value = "preview.png")]
        out: PathBuf,
        #[arg(long, default_value_t = 0.8)]
        at: f32,
        #[arg(long = "set", value_name = "KEY=VALUE")]
        overrides: Vec<String>,
    },
    /// Push a static PNG/JPEG image directly to the keyboard
    Push {
        image: PathBuf,
        #[arg(long)]
        port: Option<String>,
    },
    /// Configure standby clock message & timeout, then disconnect to standby
    Standby {
        text: String,
        #[arg(long, default_value_t = 10)]
        timeout: u16,
        #[arg(long)]
        port: Option<String>,
    },
    /// Disconnect immediately back to the pure-black big-clock screensaver
    Off {
        #[arg(long)]
        port: Option<String>,
    },
    /// View or modify schema-driven plugin configuration
    Config {
        plugin: String,
        #[command(subcommand)]
        action: Option<ConfigAction>,
    },
    /// Browse, install, update, or remove plugins from the GitHub marketplace
    Market {
        #[command(subcommand)]
        action: MarketAction,
    },
    /// Control the background qk80-app tray daemon via local IPC
    Service {
        #[command(subcommand)]
        action: ServiceAction,
    },
    /// Manage Windows login autostart for the tray daemon
    Startup {
        #[command(subcommand)]
        action: StartupAction,
    },
}

#[derive(Subcommand)]
enum ConfigAction {
    /// Show all config options, current values, and choices
    Show,
    /// Set one or more KEY=VALUE config options (hot-reloads running daemon)
    Set {
        #[arg(required = true)]
        pairs: Vec<String>,
    },
    /// Reset plugin config back to schema defaults
    Reset,
}

#[derive(Subcommand)]
enum MarketAction {
    /// List plugins published in the marketplace registry
    List {
        #[arg(long)]
        refresh: bool,
    },
    /// Install a plugin by marketplace id or sideload from a local folder path
    Install { target: String },
    /// Update one or all installed marketplace plugins
    Update { id: Option<String> },
    /// Remove an installed plugin from data/plugins/
    Uninstall { id: String },
}

#[derive(Subcommand)]
enum ServiceAction {
    /// Launch qk80-app in the background (with --tray)
    Start {
        #[arg(long)]
        window: bool,
    },
    /// Stop the running qk80-app daemon cleanly
    Stop,
    /// Show daemon status and streaming stats
    Status,
    /// Switch the daemon's active plugin
    Switch { plugin: String },
    /// Pause daemon streaming (returns screen to standby)
    Pause,
    /// Resume daemon streaming
    Resume,
}

#[derive(Subcommand)]
enum StartupAction {
    Enable,
    Disable,
    Status,
}

fn resolve_plugin_ref(paths: &AppPaths, target: &str) -> anyhow::Result<(String, PathBuf, PluginManifest)> {
    let as_path = Path::new(target);
    if as_path.is_dir() && as_path.join("plugin.json").is_file() {
        let manifest = PluginManifest::load_from_dir(as_path)?;
        return Ok((manifest.id.clone(), as_path.canonicalize()?, manifest));
    }
    let found = find_plugin(paths, target)
        .ok_or_else(|| anyhow::anyhow!("Plugin '{target}' not found. Run `qk80 list` or `qk80 market list`."))?;
    Ok((found.id, found.dir, found.manifest))
}

fn parse_kv_overrides(manifest: &PluginManifest, pairs: &[String]) -> anyhow::Result<Map<String, Value>> {
    let mut map = Map::new();
    for pair in pairs {
        let (k, raw_v) = pair
            .split_once('=')
            .ok_or_else(|| anyhow::anyhow!("Expected KEY=VALUE, got '{pair}'"))?;
        let key = k.trim();
        let field = manifest
            .config_schema
            .iter()
            .find(|f| f.key == key)
            .ok_or_else(|| {
                let valid: Vec<&str> = manifest.config_schema.iter().map(|f| f.key.as_str()).collect();
                anyhow::anyhow!(
                    "Unknown config key '{key}' for '{}'. Valid keys: {}",
                    manifest.id,
                    if valid.is_empty() {
                        "(none)".to_string()
                    } else {
                        valid.join(", ")
                    }
                )
            })?;
        let parsed = parse_cli_value(field, raw_v)?;
        map.insert(key.to_string(), parsed);
    }
    Ok(map)
}

fn print_config_table(manifest: &PluginManifest, values: &Map<String, Value>) {
    println!("Config for '{}' (v{}):", manifest.id, manifest.version);
    if manifest.config_schema.is_empty() {
        println!("  (no configurable options)");
        return;
    }
    for f in &manifest.config_schema {
        let cur = values.get(&f.key).unwrap_or(&f.default);
        let formatted = format_config_value(f, cur);
        println!(
            "  {:<16} = {:<16} [{}]  {}",
            f.key,
            formatted,
            field_type_label(f),
            f.label
        );
        if let Some(desc) = &f.description {
            println!("    {desc}");
        }
        if let Some(opts) = &f.options {
            let list: Vec<String> = opts
                .iter()
                .map(|o| format!("{} ({})", o.value(), o.label()))
                .collect();
            println!("    choices: {}", list.join(", "));
        }
        if f.min.is_some() || f.max.is_some() {
            println!(
                "    range: {} .. {}",
                f.min.map(|v| v.to_string()).unwrap_or_else(|| "-inf".into()),
                f.max.map(|v| v.to_string()).unwrap_or_else(|| "+inf".into())
            );
        }
    }
}

fn field_type_label(f: &ConfigField) -> &'static str {
    match f.field_type {
        ConfigFieldType::Select => "select",
        ConfigFieldType::Boolean => "boolean",
        ConfigFieldType::Integer => "integer",
        ConfigFieldType::Number => "number",
        ConfigFieldType::String => "string",
        ConfigFieldType::Secret => "secret",
        ConfigFieldType::Color => "color",
    }
}

fn main() -> anyhow::Result<()> {
    let cli = Cli::parse();
    let paths = AppPaths::resolve();

    match cli.command {
        Commands::List => {
            let plugins = list_installed_plugins(&paths);
            if plugins.is_empty() {
                println!("No plugins found. Run `qk80 market list` to browse and install.");
                return Ok(());
            }
            println!("Installed QK80 MK2 Live plugins:");
            for p in plugins {
                println!(
                    "  {:<14} v{:<7} {:>4.1} fps  [{:<9}]  {}",
                    p.id, p.manifest.version, p.manifest.default_fps, p.source, p.manifest.description
                );
            }
        }
        Commands::Ports => {
            let ports = list_serial_ports();
            if ports.is_empty() {
                println!("No serial ports detected.");
                return Ok(());
            }
            for p in ports {
                let tag = if p.is_qk80 { "  <-- QK80 MK2" } else { "" };
                println!("  {:<8}  {}{}", p.name, p.description, tag);
            }
        }
        Commands::Status => {
            if is_daemon_running(&paths) {
                match send_request(&paths, IpcRequest::Status)? {
                    IpcResponse::Status { status } => {
                        println!("Service:       running");
                        println!(
                            "Keyboard:      {}",
                            if status.connected {
                                format!("connected ({})", status.port_name.unwrap_or_default())
                            } else {
                                "disconnected".into()
                            }
                        );
                        println!(
                            "Active plugin: {}",
                            status.active_plugin.unwrap_or_else(|| "(none)".into())
                        );
                        println!("Paused:        {}", status.paused);
                        println!(
                            "Frames:        {} pushed, {} skipped, {} heartbeats, {} B wire",
                            status.stats.frames_pushed,
                            status.stats.frames_skipped,
                            status.stats.heartbeats,
                            status.stats.wire_bytes_total
                        );
                        if let Some(err) = status.last_error {
                            println!("Last error:    {err}");
                        }
                    }
                    IpcResponse::Error { message } => anyhow::bail!("{message}"),
                    _ => {}
                }
            } else {
                let qk = list_serial_ports().into_iter().find(|p| p.is_qk80);
                println!("Service:  not running (standalone CLI mode)");
                println!(
                    "Keyboard: {}",
                    qk.map(|p| format!("detected on {}", p.name))
                        .unwrap_or_else(|| "not detected".into())
                );
                println!("Data dir: {} (portable={})", paths.data_dir.display(), paths.is_portable);
            }
        }
        Commands::Preview {
            plugin,
            out,
            at,
            overrides,
        } => {
            let (id, dir, manifest) = resolve_plugin_ref(&paths, &plugin)?;
            let mut cfg = load_plugin_config(&paths, &id, &manifest.config_schema);
            let extra = parse_kv_overrides(&manifest, &overrides)?;
            for (k, v) in extra {
                cfg.insert(k, v);
            }
            let rgb = render_preview_rgb24(&paths, &dir, &manifest, &cfg, at)?;
            if let Some(parent) = out.parent() {
                if !parent.as_os_str().is_empty() {
                    std::fs::create_dir_all(parent)?;
                }
            }
            let img = image::RgbImage::from_raw(LCD_WIDTH as u32, LCD_HEIGHT as u32, rgb)
                .context("failed building RGB image")?;
            img.save(&out)?;
            println!("Saved preview: {}", out.display());
        }
        Commands::Push { image: img_path, port } => {
            let dyn_img = image::open(&img_path)
                .with_context(|| format!("Failed opening {}", img_path.display()))?;
            let resized = dyn_img
                .resize_exact(LCD_WIDTH as u32, LCD_HEIGHT as u32, FilterType::Lanczos3)
                .to_rgb8();
            let transport = CdcTransport::open(port.as_deref())?;
            println!("Connected on {}. Pushing {}...", transport.port_name, img_path.display());
            let mut canvas = LiveCanvas::new(transport);
            let info = canvas.push_rgb24(resized.as_raw(), true)?.unwrap();
            println!(
                "Pushed rect={:?} op=0x{:02X} wire={} B",
                info.rect, info.op, info.wire_bytes
            );
        }
        Commands::Standby {
            text,
            timeout,
            port,
        } => {
            if is_daemon_running(&paths) && port.is_none() {
                let _ = send_request(
                    &paths,
                    IpcRequest::Standby {
                        text: text.clone(),
                        timeout_s: timeout,
                    },
                )?;
                println!("Sent standby config to daemon: {text:?} ({timeout}s)");
            } else {
                let transport = CdcTransport::open(port.as_deref())?;
                let mut canvas = LiveCanvas::new(transport);
                canvas.set_standby(&text, timeout)?;
                canvas.disconnect()?;
                println!("Standby updated on {}: {text:?} ({timeout}s)", canvas.transport.port_name);
            }
        }
        Commands::Off { port } => {
            if is_daemon_running(&paths) && port.is_none() {
                let _ = send_request(&paths, IpcRequest::Pause { paused: true })?;
                println!("Paused daemon and returned keyboard to standby clock.");
            } else {
                let transport = CdcTransport::open(port.as_deref())?;
                let mut canvas = LiveCanvas::new(transport);
                canvas.disconnect()?;
                println!("Disconnected {} back to standby clock.", canvas.transport.port_name);
            }
        }
        Commands::Run {
            plugin,
            port,
            fps,
            seconds,
            overrides,
            verbose,
        } => {
            let (id, dir, manifest) = resolve_plugin_ref(&paths, &plugin)?;
            let mut cfg = load_plugin_config(&paths, &id, &manifest.config_schema);
            let extra = parse_kv_overrides(&manifest, &overrides)?;
            for (k, v) in extra {
                cfg.insert(k, v);
            }

            let transport = CdcTransport::open(port.as_deref())?;
            let port_name = transport.port_name.clone();
            let mut canvas = LiveCanvas::new(transport);

            let stop_flag = Arc::new(AtomicBool::new(false));
            let sf = stop_flag.clone();
            let _ = ctrlc::set_handler(move || {
                sf.store(true, Ordering::SeqCst);
            });

            let proc = PluginProcess::spawn(
                &paths,
                &dir,
                &manifest,
                &cfg,
                fps,
                false,
                0.0,
                |line| eprintln!("[plugin] {line}"),
            )?;
            println!(
                "Connected on {port_name}. Running '{}' (Ctrl+C to stop).",
                manifest.id
            );

            let t0 = Instant::now();
            let mut last_hb = Instant::now();
            let mut streaming_active = false;
            let mut standby_sent = false;

            while !stop_flag.load(Ordering::SeqCst) {
                let elapsed = t0.elapsed().as_secs_f32();
                if seconds > 0.0 && elapsed >= seconds {
                    break;
                }
                match proc.recv_timeout(Duration::from_millis(100)) {
                    Ok(PluginMessage::Ready(info)) => {
                        let _ = canvas.set_standby(&info.standby_text, info.standby_timeout_s);
                        if verbose {
                            println!(
                                "[{elapsed:6.1}s] ready fps={:.1} standby={:?}",
                                info.fps, info.standby_text
                            );
                        }
                    }
                    Ok(PluginMessage::FrameRgb24(rgb)) => {
                        standby_sent = false;
                        streaming_active = true;
                        match canvas.push_rgb24(&rgb, false)? {
                            Some(info) => {
                                last_hb = Instant::now();
                                if verbose {
                                    println!(
                                        "[{elapsed:6.1}s] rect={:?} op=0x{:02X} wire={:5} B",
                                        info.rect, info.op, info.wire_bytes
                                    );
                                }
                            }
                            None if last_hb.elapsed() >= Duration::from_secs(4) => {
                                canvas.heartbeat()?;
                                last_hb = Instant::now();
                            }
                            None => {}
                        }
                    }
                    Ok(PluginMessage::Idle {
                        standby_text,
                        standby_timeout_s,
                    }) => {
                        if streaming_active || !standby_sent {
                            canvas.set_standby(&standby_text, standby_timeout_s)?;
                            canvas.disconnect()?;
                            streaming_active = false;
                            standby_sent = true;
                            println!("[{elapsed:6.1}s] Plugin idle — standby.");
                        }
                    }
                    Ok(PluginMessage::Log { level, message }) => {
                        if verbose {
                            eprintln!("[{level}] {message}");
                        }
                    }
                    Ok(PluginMessage::Error(err)) => {
                        eprintln!("Plugin error: {err}");
                        break;
                    }
                    Ok(PluginMessage::Exited) => break,
                    Err(std::sync::mpsc::RecvTimeoutError::Timeout) => {
                        if streaming_active && last_hb.elapsed() >= Duration::from_secs(4) {
                            canvas.heartbeat()?;
                            last_hb = Instant::now();
                        }
                    }
                    Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => break,
                }
            }

            proc.stop();
            let _ = canvas.disconnect();
            println!("Done. Stats: {:?}", canvas.stats);
        }
        Commands::Config { plugin, action } => {
            let (id, _dir, manifest) = resolve_plugin_ref(&paths, &plugin)?;
            match action.unwrap_or(ConfigAction::Show) {
                ConfigAction::Show => {
                    let values = load_plugin_config(&paths, &id, &manifest.config_schema);
                    print_config_table(&manifest, &values);
                }
                ConfigAction::Set { pairs } => {
                    let updates = parse_kv_overrides(&manifest, &pairs)?;
                    let merged = if is_daemon_running(&paths) {
                        match send_request(
                            &paths,
                            IpcRequest::SetConfig {
                                id: id.clone(),
                                updates,
                            },
                        )? {
                            IpcResponse::Config { values, .. } => values,
                            IpcResponse::Error { message } => anyhow::bail!("{message}"),
                            _ => load_plugin_config(&paths, &id, &manifest.config_schema),
                        }
                    } else {
                        save_plugin_config(&paths, &id, &manifest.config_schema, &updates, true)?
                    };
                    print_config_table(&manifest, &merged);
                }
                ConfigAction::Reset => {
                    let merged = if is_daemon_running(&paths) {
                        match send_request(&paths, IpcRequest::ResetConfig { id: id.clone() })? {
                            IpcResponse::Config { values, .. } => values,
                            IpcResponse::Error { message } => anyhow::bail!("{message}"),
                            _ => reset_plugin_config(&paths, &id, &manifest.config_schema)?,
                        }
                    } else {
                        reset_plugin_config(&paths, &id, &manifest.config_schema)?
                    };
                    println!("Reset '{id}' to defaults:");
                    print_config_table(&manifest, &merged);
                }
            }
        }
        Commands::Market { action } => {
            let app_cfg = AppConfig::load(&paths);
            match action {
                MarketAction::List { refresh } => {
                    let reg = fetch_registry(&paths, &app_cfg.registry_url, refresh)?;
                    let installed = list_installed_plugins(&paths);
                    println!("Marketplace registry ({}):", reg.repo);
                    for entry in reg.plugins {
                        let status = installed
                            .iter()
                            .find(|p| p.id == entry.id)
                            .map(|p| {
                                if p.manifest.version == entry.version {
                                    format!("installed ({})", p.source)
                                } else {
                                    format!("update {} -> {}", p.manifest.version, entry.version)
                                }
                            })
                            .unwrap_or_else(|| "available".into());
                        println!(
                            "  {:<14} v{:<7} [{:<18}]  {}",
                            entry.id, entry.version, status, entry.description
                        );
                    }
                }
                MarketAction::Install { target } => {
                    let as_path = Path::new(&target);
                    let inst = if as_path.is_dir() && as_path.join("plugin.json").is_file() {
                        install_from_local_path(&paths, as_path)?
                    } else {
                        install_from_marketplace(&paths, &app_cfg.registry_url, &target)?
                    };
                    println!(
                        "Installed '{}' v{} into {}",
                        inst.id,
                        inst.manifest.version,
                        inst.dir.display()
                    );
                }
                MarketAction::Update { id } => {
                    let targets: Vec<String> = match id {
                        Some(one) => vec![one],
                        None => list_installed_plugins(&paths)
                            .into_iter()
                            .filter(|p| p.source == "installed")
                            .map(|p| p.id)
                            .collect(),
                    };
                    if targets.is_empty() {
                        println!("No marketplace-installed plugins to update.");
                    } else {
                        for tid in targets {
                            let inst = install_from_marketplace(&paths, &app_cfg.registry_url, &tid)?;
                            println!("Updated '{}' to v{}", inst.id, inst.manifest.version);
                        }
                    }
                }
                MarketAction::Uninstall { id } => {
                    if uninstall_plugin(&paths, &id)? {
                        println!("Uninstalled '{id}'.");
                    } else {
                        println!("Plugin '{id}' is not installed in {}.", paths.plugins_dir.display());
                    }
                }
            }
        }
        Commands::Service { action } => match action {
            ServiceAction::Start { window } => {
                let exe_name = if cfg!(windows) {
                    "qk80-app.exe"
                } else {
                    "qk80-app"
                };
                let app_exe = paths.exe_dir.join(exe_name);
                if !app_exe.is_file() {
                    anyhow::bail!("Could not find {} next to qk80 executable", app_exe.display());
                }
                let mut cmd = Command::new(&app_exe);
                if !window {
                    cmd.arg("--tray");
                }
                cmd.spawn()?;
                println!("Launched {}", app_exe.display());
            }
            ServiceAction::Stop => match send_request(&paths, IpcRequest::Shutdown)? {
                IpcResponse::Ok { message } => println!("{message}"),
                IpcResponse::Error { message } => anyhow::bail!("{message}"),
                _ => {}
            },
            ServiceAction::Status => match send_request(&paths, IpcRequest::Status)? {
                IpcResponse::Status { status } => {
                    println!("{}", serde_json::to_string_pretty(&status)?);
                }
                IpcResponse::Error { message } => anyhow::bail!("{message}"),
                _ => {}
            },
            ServiceAction::Switch { plugin } => {
                match send_request(&paths, IpcRequest::StartPlugin { id: plugin })? {
                    IpcResponse::Ok { message } => println!("{message}"),
                    IpcResponse::Error { message } => anyhow::bail!("{message}"),
                    _ => {}
                }
            }
            ServiceAction::Pause => match send_request(&paths, IpcRequest::Pause { paused: true })? {
                IpcResponse::Ok { message } => println!("{message}"),
                IpcResponse::Error { message } => anyhow::bail!("{message}"),
                _ => {}
            },
            ServiceAction::Resume => match send_request(&paths, IpcRequest::Pause { paused: false })? {
                IpcResponse::Ok { message } => println!("{message}"),
                IpcResponse::Error { message } => anyhow::bail!("{message}"),
                _ => {}
            },
        },
        Commands::Startup { action } => {
            let exe_name = if cfg!(windows) {
                "qk80-app.exe"
            } else {
                "qk80-app"
            };
            let app_exe = paths.exe_dir.join(exe_name);
            match action {
                StartupAction::Enable => {
                    set_autostart_enabled(true, &app_exe)?;
                    println!("Enabled Windows login startup for {}", app_exe.display());
                }
                StartupAction::Disable => {
                    set_autostart_enabled(false, &app_exe)?;
                    println!("Disabled Windows login startup.");
                }
                StartupAction::Status => {
                    println!(
                        "Startup autostart: {}",
                        if is_autostart_enabled() {
                            "enabled"
                        } else {
                            "disabled"
                        }
                    );
                }
            }
        }
    }

    Ok(())
}
