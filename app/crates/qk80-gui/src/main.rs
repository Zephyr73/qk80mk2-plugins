#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

//! Lightweight portable native GUI + system tray daemon for QK80 MK2 Live Display.
//!
//! Compact black/grey monochrome aesthetic with QK80 red (#FF4B3E) accent and
//! crisp square corners. Uses `iced::daemon` with pure-Rust `tiny-skia`.

use std::collections::BTreeMap;
use std::path::Path;
use std::sync::atomic::{AtomicU8, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use iced::widget::{
    button, column, container, image as iced_image, pick_list, row, scrollable, slider, text,
    text_input, toggler, Space,
};
use iced::{
    event, window, Alignment, Background, Border, Color, ContentFit, Element, Event, Font, Length,
    Padding, Pixels, Settings, Subscription, Task, Theme,
};
use qk80_core::config_store::load_plugin_config;
use qk80_core::daemon::DaemonHandle;
use qk80_core::ipc::{is_daemon_running, send_request, DaemonStatus, IpcRequest, IpcResponse};
use qk80_core::manifest::{ConfigField, ConfigFieldType, RegistryEntry, RegistryIndex};
use qk80_core::marketplace::{ensure_preview_bytes, list_installed_plugins, InstalledPlugin};
use qk80_core::paths::AppPaths;
use qk80_core::protocol::{rgb24_to_rgba32, LCD_HEIGHT, LCD_WIDTH};
use qk80_core::startup::{is_autostart_enabled, set_autostart_enabled};
use qk80_core::transport::{list_serial_ports, DetectedPort};
use serde_json::{Map, Value};
use tray_icon::menu::{Menu, MenuEvent, MenuId, MenuItem};
use tray_icon::{MouseButton, TrayIcon, TrayIconBuilder, TrayIconEvent};

// Monochrome black/grey palette + exact music-plugin red (#FF4B3E) accent
const BG_BLACK: Color = Color::from_rgb(10.0 / 255.0, 11.0 / 255.0, 13.0 / 255.0); // #0A0B0D
const BG_PANEL: Color = Color::from_rgb(16.0 / 255.0, 17.0 / 255.0, 20.0 / 255.0); // #101114
const BG_CARD: Color = Color::from_rgb(22.0 / 255.0, 24.0 / 255.0, 28.0 / 255.0);  // #16181C
const BG_ELEV: Color = Color::from_rgb(32.0 / 255.0, 35.0 / 255.0, 41.0 / 255.0);  // #202329
const BORDER_COLOR: Color = Color::from_rgb(46.0 / 255.0, 50.0 / 255.0, 58.0 / 255.0); // #2E323A
const ACCENT: Color = Color::from_rgb(1.0, 75.0 / 255.0, 62.0 / 255.0);            // #FF4B3E
const ACCENT_HOVER: Color = Color::from_rgb(1.0, 102.0 / 255.0, 90.0 / 255.0);     // #FF665A
const ACCENT_DIM: Color = Color::from_rgb(68.0 / 255.0, 34.0 / 255.0, 36.0 / 255.0); // #442224
const TEXT_MAIN: Color = Color::from_rgb(244.0 / 255.0, 246.0 / 255.0, 248.0 / 255.0); // #F4F6F8
const TEXT_DIM: Color = Color::from_rgb(140.0 / 255.0, 148.0 / 255.0, 164.0 / 255.0);  // #8C94A4

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Tab {
    Dashboard,
    Configure,
    Marketplace,
    Settings,
}

const UI_MODE_WIN_OPEN_BIT: u8 = 0b100;

fn encode_ui_mode(tab: Tab, win_open: bool) -> u8 {
    let tab_bits = match tab {
        Tab::Dashboard => 0,
        Tab::Configure => 1,
        Tab::Marketplace => 2,
        Tab::Settings => 3,
    };
    if win_open {
        tab_bits | UI_MODE_WIN_OPEN_BIT
    } else {
        tab_bits
    }
}

fn decode_ui_mode(mode: u8) -> (Tab, bool) {
    let tab = match mode & 0b11 {
        0 => Tab::Dashboard,
        1 => Tab::Configure,
        2 => Tab::Marketplace,
        _ => Tab::Settings,
    };
    (tab, (mode & UI_MODE_WIN_OPEN_BIT) != 0)
}

#[derive(Debug, Clone)]
enum BackgroundEvent {
    Sync,
    TrayOpen,
    TrayMenu(MenuId),
}

type BakedThumb = (u32, u32, Vec<u8>);
type MarketLoadPayload = (
    RegistryIndex,
    BTreeMap<String, Vec<u8>>,
    BTreeMap<String, BakedThumb>,
);

#[derive(Debug, Clone)]
enum Message {
    BackgroundEvent(BackgroundEvent),
    WindowOpened(window::Id),
    WindowCloseRequested(window::Id),
    WindowClosed(window::Id),
    ScaleFactorChanged(f32),
    ThumbnailsRebaked(BTreeMap<String, BakedThumb>),
    SelectTab(Tab),
    ActivatePlugin(String),
    TogglePause,
    StopPlugin,
    OpenConfigureFor(String),
    SelectConfigPlugin(String),
    ConfigStringChanged(String, String),
    ConfigBoolChanged(String, bool),
    ConfigIntChanged(String, i64),
    ConfigFloatChanged(String, f64),
    ConfigSelectChanged(String, String),
    ResetConfig,
    MarketSearchChanged(String),
    LoadMarket { force_refresh: bool },
    MarketLoaded(Result<MarketLoadPayload, String>),
    SideloadPathChanged(String),
    SideloadInstall,
    InstallMarketPlugin(String),
    UninstallPlugin(String),
    ActionFinished(Result<String, String>),
    SelectPort(String),
    RefreshPorts,
    ToggleAutostart(bool),
    RegistryUrlChanged(String),
    SaveRegistryUrl,
    QuitApp,
}

struct TrayBundle {
    _icon: TrayIcon,
    id_open: MenuId,
    id_pause: MenuId,
    id_quit: MenuId,
}

struct App {
    daemon: DaemonHandle,
    tray: Option<TrayBundle>,
    window_id: Option<window::Id>,
    tab: Tab,
    ui_mode: Arc<AtomicU8>,
    scale_factor: f32,
    status: DaemonStatus,
    registry_url: String,
    configured_port: Option<String>,
    status_rev: u64,
    stats_rev: u64,
    logs_rev: u64,
    cached_logs: Vec<String>,
    installed: Vec<InstalledPlugin>,
    ports: Vec<DetectedPort>,
    selected_config_plugin: Option<String>,
    config_values: Map<String, Value>,
    preview_rev: u64,
    preview_handle: Option<iced_image::Handle>,
    market_registry: Option<RegistryIndex>,
    market_preview_raw: BTreeMap<String, Vec<u8>>,
    market_previews: BTreeMap<String, iced_image::Handle>,
    market_search: String,
    market_busy: bool,
    sideload_path: String,
    registry_url_input: String,
    autostart: bool,
    toast: Option<String>,
}

fn main() -> iced::Result {
    let start_in_tray = std::env::args().any(|a| a == "--tray" || a == "--minimized");
    let paths = AppPaths::resolve();

    // Single-instance check: focus existing window instead of spawning duplicate daemon
    if is_daemon_running(&paths) {
        if !start_in_tray {
            let _ = send_request(&paths, IpcRequest::ShowWindow);
        }
        return Ok(());
    }

    let daemon = DaemonHandle::start(paths).expect("failed to start QK80 Live daemon");
    let daemon_for_boot = daemon.clone();
    let daemon_for_exit = daemon.clone();

    let default_font = if cfg!(windows) {
        Font::with_name("Segoe UI")
    } else {
        Font::DEFAULT
    };

    let res = iced::daemon(
        move || App::boot(daemon_for_boot.clone(), start_in_tray),
        App::update,
        App::view,
    )
    .settings(Settings {
        default_font,
        default_text_size: Pixels(13.0),
        ..Settings::default()
    })
    .title(App::title)
    .theme(app_theme)
    .subscription(App::subscription)
    .run();

    daemon_for_exit.shutdown();
    res
}

const APP_ICON_PNG: &[u8] = include_bytes!("../../../assets/icon.png");

fn bake_thumbnail_rgba(png_bytes: &[u8], scale_factor: f32) -> Option<BakedThumb> {
    let sf = if scale_factor.is_finite() && scale_factor > 0.0 {
        scale_factor
    } else {
        1.0
    };
    let tw = (140.0 * sf).round().clamp(140.0, 560.0) as u32;
    let th = (75.0 * sf).round().clamp(75.0, 300.0) as u32;
    let img = image::load_from_memory(png_bytes).ok()?;
    let resized = img.resize_exact(tw, th, image::imageops::FilterType::Lanczos3);
    Some((tw, th, resized.to_rgba8().into_raw()))
}

fn load_icon_rgba(size: u32) -> Option<Vec<u8>> {
    let img = image::load_from_memory(APP_ICON_PNG).ok()?;
    let resized = img.resize_exact(size, size, image::imageops::FilterType::Lanczos3);
    Some(resized.to_rgba8().into_raw())
}

fn load_window_icon() -> Option<window::Icon> {
    let rgba = load_icon_rgba(64)?;
    window::icon::from_rgba(rgba, 64, 64).ok()
}

fn build_tray_icon() -> Option<TrayBundle> {
    let menu = Menu::new();
    let open_item = MenuItem::new("Open QK80 Live", true, None);
    let pause_item = MenuItem::new("Pause / Resume", true, None);
    let quit_item = MenuItem::new("Quit", true, None);
    let _ = menu.append(&open_item);
    let _ = menu.append(&pause_item);
    let _ = menu.append(&quit_item);

    let rgba = load_icon_rgba(32)?;
    let icon = tray_icon::Icon::from_rgba(rgba, 32, 32).ok()?;
    let tray = TrayIconBuilder::new()
        .with_menu(Box::new(menu))
        .with_tooltip("QK80 MK2 Live Display")
        .with_icon(icon)
        .build()
        .ok()?;

    Some(TrayBundle {
        _icon: tray,
        id_open: open_item.id().clone(),
        id_pause: pause_item.id().clone(),
        id_quit: quit_item.id().clone(),
    })
}

fn open_main_window() -> (window::Id, Task<Message>) {
    let settings = window::Settings {
        size: iced::Size::new(820.0, 540.0),
        min_size: Some(iced::Size::new(680.0, 440.0)),
        position: window::Position::Centered,
        exit_on_close_request: false,
        icon: load_window_icon(),
        ..window::Settings::default()
    };
    let (id, task) = window::open(settings);
    (id, task.map(Message::WindowOpened))
}

impl App {
    fn boot(daemon: DaemonHandle, start_in_tray: bool) -> (Self, Task<Message>) {
        let tray = build_tray_icon();
        let initial = daemon.poll_ui(Some(u64::MAX), Some(u64::MAX));
        let preview_handle = initial.new_rgb24.as_deref().map(|rgb| {
            iced_image::Handle::from_rgba(
                LCD_WIDTH as u32,
                LCD_HEIGHT as u32,
                rgb24_to_rgba32(rgb),
            )
        });
        let cached_logs = initial.new_logs.unwrap_or_default();
        let installed = list_installed_plugins(&daemon.paths);
        let selected_config_plugin = initial
            .status
            .active_plugin
            .clone()
            .or_else(|| installed.first().map(|p| p.id.clone()));
        let config_values = selected_config_plugin
            .as_deref()
            .and_then(|id| installed.iter().find(|p| p.id == id))
            .map(|p| load_plugin_config(&daemon.paths, &p.id, &p.manifest.config_schema))
            .unwrap_or_default();

        let (window_id, win_task) = if start_in_tray {
            (None, Task::none())
        } else {
            let (id, t) = open_main_window();
            (Some(id), t)
        };

        let ui_mode = Arc::new(AtomicU8::new(encode_ui_mode(
            Tab::Dashboard,
            window_id.is_some(),
        )));

        let app = Self {
            registry_url_input: initial.registry_url.clone(),
            registry_url: initial.registry_url,
            configured_port: initial.configured_port,
            status_rev: initial.status_rev,
            stats_rev: initial.stats_rev,
            logs_rev: initial.log_rev,
            preview_rev: initial.frame_rev,
            status: initial.status,
            cached_logs,
            daemon,
            tray,
            window_id,
            tab: Tab::Dashboard,
            ui_mode,
            scale_factor: 1.0,
            installed,
            ports: list_serial_ports(),
            selected_config_plugin,
            config_values,
            preview_handle,
            market_registry: None,
            market_preview_raw: BTreeMap::new(),
            market_previews: BTreeMap::new(),
            market_search: String::new(),
            market_busy: false,
            sideload_path: String::new(),
            autostart: is_autostart_enabled(),
            toast: None,
        };

        let watch_task = app.spawn_watcher();
        (app, Task::batch([win_task, watch_task]))
    }

    fn update_ui_mode(&self) {
        self.ui_mode.store(
            encode_ui_mode(self.tab, self.window_id.is_some()),
            Ordering::Relaxed,
        );
    }

    fn spawn_watcher(&self) -> Task<Message> {
        let daemon = self.daemon.clone();
        let ui_mode = self.ui_mode.clone();
        let last_status_rev = self.status_rev;
        let last_stats_rev = self.stats_rev;
        let last_frame_rev = self.preview_rev;
        let last_log_rev = self.logs_rev;

        Task::perform(
            async move {
                let start = Instant::now();
                loop {
                    // Drain tray events immediately
                    while let Ok(ev) = TrayIconEvent::receiver().try_recv() {
                        if let TrayIconEvent::Click {
                            button: MouseButton::Left,
                            ..
                        } = ev
                        {
                            return BackgroundEvent::TrayOpen;
                        }
                    }
                    if let Ok(ev) = MenuEvent::receiver().try_recv() {
                        return BackgroundEvent::TrayMenu(ev.id);
                    }

                    let revs = daemon.revisions();
                    if revs.show_window_requested {
                        return BackgroundEvent::Sync;
                    }

                    let (tab, win_open) = decode_ui_mode(ui_mode.load(Ordering::Relaxed));
                    if win_open {
                        if revs.status_rev != last_status_rev {
                            return BackgroundEvent::Sync;
                        }
                        let elapsed = start.elapsed();
                        match tab {
                            Tab::Dashboard => {
                                if revs.frame_rev != last_frame_rev
                                    && elapsed >= Duration::from_millis(85)
                                {
                                    return BackgroundEvent::Sync;
                                }
                                if revs.stats_rev != last_stats_rev
                                    && elapsed >= Duration::from_millis(150)
                                {
                                    return BackgroundEvent::Sync;
                                }
                            }
                            Tab::Settings => {
                                if revs.log_rev != last_log_rev
                                    && elapsed >= Duration::from_millis(150)
                                {
                                    return BackgroundEvent::Sync;
                                }
                                if revs.stats_rev != last_stats_rev
                                    && elapsed >= Duration::from_millis(1000)
                                {
                                    return BackgroundEvent::Sync;
                                }
                            }
                            Tab::Marketplace | Tab::Configure => {
                                // Keep footer stats gently updated without interrupting scroll
                                if revs.stats_rev != last_stats_rev
                                    && elapsed >= Duration::from_millis(1000)
                                {
                                    return BackgroundEvent::Sync;
                                }
                            }
                        }
                    }

                    tokio::time::sleep(Duration::from_millis(50)).await;
                }
            },
            Message::BackgroundEvent,
        )
    }

    fn sync_from_daemon(&mut self) -> bool {
        let want_frame = (self.tab == Tab::Dashboard).then_some(self.preview_rev);
        let want_logs = (self.tab == Tab::Settings).then_some(self.logs_rev);
        let snap = self.daemon.poll_ui(want_frame, want_logs);

        self.status = snap.status;
        self.status_rev = snap.status_rev;
        self.stats_rev = snap.stats_rev;
        self.registry_url = snap.registry_url;
        self.configured_port = snap.configured_port;

        if want_frame.is_some() && snap.frame_rev != self.preview_rev {
            self.preview_handle = snap.new_rgb24.map(|rgb| {
                iced_image::Handle::from_rgba(
                    LCD_WIDTH as u32,
                    LCD_HEIGHT as u32,
                    rgb24_to_rgba32(&rgb),
                )
            });
            self.preview_rev = snap.frame_rev;
        }
        if let Some(logs) = snap.new_logs {
            self.cached_logs = logs;
            self.logs_rev = snap.log_rev;
        }
        snap.show_window_requested
    }

    fn title(&self, _id: window::Id) -> String {
        "QK80 MK2 Live".to_string()
    }

    fn subscription(&self) -> Subscription<Message> {
        Subscription::batch([
            event::listen_with(|ev, _status, _id| match ev {
                Event::Window(window::Event::Rescaled(sf)) => Some(Message::ScaleFactorChanged(sf)),
                _ => None,
            }),
            window::close_requests().map(Message::WindowCloseRequested),
            window::close_events().map(Message::WindowClosed),
        ])
    }

    fn ensure_window_open(&mut self) -> Task<Message> {
        if let Some(id) = self.window_id {
            window::gain_focus(id)
        } else {
            let (id, task) = open_main_window();
            self.window_id = Some(id);
            self.update_ui_mode();
            task
        }
    }

    fn rebake_thumbnails_task(&self) -> Task<Message> {
        if self.market_preview_raw.is_empty() {
            return Task::none();
        }
        let raw = self.market_preview_raw.clone();
        let sf = self.scale_factor;
        Task::perform(
            async move {
                tokio::task::spawn_blocking(move || {
                    let mut baked = BTreeMap::new();
                    for (id, bytes) in raw {
                        if let Some(thumb) = bake_thumbnail_rgba(&bytes, sf) {
                            baked.insert(id, thumb);
                        }
                    }
                    baked
                })
                .await
                .unwrap_or_default()
            },
            Message::ThumbnailsRebaked,
        )
    }

    fn update(&mut self, msg: Message) -> Task<Message> {
        match msg {
            Message::BackgroundEvent(ev) => {
                let mut open_win = false;
                let mut action_task = Task::none();

                match ev {
                    BackgroundEvent::TrayOpen => {
                        open_win = true;
                    }
                    BackgroundEvent::TrayMenu(id) => {
                        if let Some(tb) = &self.tray {
                            if id == tb.id_open {
                                open_win = true;
                            } else if id == tb.id_pause {
                                action_task = self.update(Message::TogglePause);
                            } else if id == tb.id_quit {
                                return self.update(Message::QuitApp);
                            }
                        }
                    }
                    BackgroundEvent::Sync => {
                        open_win = self.sync_from_daemon();
                    }
                }

                let win_task = if open_win {
                    self.ensure_window_open()
                } else {
                    Task::none()
                };
                Task::batch([action_task, win_task, self.spawn_watcher()])
            }
            Message::WindowOpened(id) => {
                self.window_id = Some(id);
                self.update_ui_mode();
                self.sync_from_daemon();
                window::scale_factor(id).map(Message::ScaleFactorChanged)
            }
            Message::WindowCloseRequested(id) => window::close(id),
            Message::WindowClosed(id) => {
                if self.window_id == Some(id) {
                    self.window_id = None;
                    self.update_ui_mode();
                }
                Task::none()
            }
            Message::ScaleFactorChanged(sf) => {
                if sf.is_finite() && sf > 0.0 && (sf - self.scale_factor).abs() > 0.01 {
                    self.scale_factor = sf;
                    return self.rebake_thumbnails_task();
                }
                Task::none()
            }
            Message::ThumbnailsRebaked(baked) => {
                self.market_previews.clear();
                for (id, (w, h, rgba)) in baked {
                    self.market_previews
                        .insert(id, iced_image::Handle::from_rgba(w, h, rgba));
                }
                Task::none()
            }
            Message::SelectTab(tab) => {
                self.tab = tab;
                self.update_ui_mode();
                self.sync_from_daemon();
                self.installed = list_installed_plugins(&self.daemon.paths);
                if tab == Tab::Marketplace && self.market_registry.is_none() && !self.market_busy {
                    return self.update(Message::LoadMarket {
                        force_refresh: false,
                    });
                }
                if tab == Tab::Settings {
                    self.ports = list_serial_ports();
                    self.autostart = is_autostart_enabled();
                }
                Task::none()
            }
            Message::ActivatePlugin(id) => {
                match self
                    .daemon
                    .handle_request(IpcRequest::StartPlugin { id: id.clone() })
                {
                    IpcResponse::Ok { message } => {
                        self.toast = Some(message);
                        self.selected_config_plugin = Some(id);
                        self.reload_selected_config();
                    }
                    IpcResponse::Error { message } => self.toast = Some(format!("Error: {message}")),
                    _ => {}
                }
                self.sync_from_daemon();
                Task::none()
            }
            Message::TogglePause => {
                let target = !self.status.paused;
                let _ = self.daemon.handle_request(IpcRequest::Pause { paused: target });
                self.toast = Some(if target {
                    "Paused — screensaver active".into()
                } else {
                    "Resumed live streaming".into()
                });
                self.sync_from_daemon();
                Task::none()
            }
            Message::StopPlugin => {
                let _ = self.daemon.handle_request(IpcRequest::StopPlugin);
                self.toast = Some("Stopped active plugin".into());
                self.sync_from_daemon();
                Task::none()
            }
            Message::OpenConfigureFor(id) => {
                self.selected_config_plugin = Some(id);
                self.reload_selected_config();
                self.tab = Tab::Configure;
                self.update_ui_mode();
                Task::none()
            }
            Message::SelectConfigPlugin(id) => {
                self.selected_config_plugin = Some(id);
                self.reload_selected_config();
                Task::none()
            }
            Message::ConfigStringChanged(key, val) => {
                self.apply_config_update(key, Value::String(val));
                Task::none()
            }
            Message::ConfigSelectChanged(key, val) => {
                self.apply_config_update(key, Value::String(val));
                Task::none()
            }
            Message::ConfigBoolChanged(key, val) => {
                self.apply_config_update(key, Value::Bool(val));
                Task::none()
            }
            Message::ConfigIntChanged(key, val) => {
                self.apply_config_update(key, Value::from(val));
                Task::none()
            }
            Message::ConfigFloatChanged(key, val) => {
                self.apply_config_update(key, Value::from(val));
                Task::none()
            }
            Message::ResetConfig => {
                if let Some(id) = self.selected_config_plugin.clone() {
                    if let IpcResponse::Config { values, .. } =
                        self.daemon.handle_request(IpcRequest::ResetConfig { id })
                    {
                        self.config_values = values;
                        self.toast = Some("Reset config to defaults".into());
                    }
                }
                Task::none()
            }
            Message::MarketSearchChanged(q) => {
                self.market_search = q;
                Task::none()
            }
            Message::LoadMarket { force_refresh } => {
                self.market_busy = true;
                self.installed = list_installed_plugins(&self.daemon.paths);
                self.toast = Some(if force_refresh {
                    "Refreshing marketplace...".into()
                } else {
                    "Loading marketplace...".into()
                });
                let paths = self.daemon.paths.clone();
                let url = self.registry_url.clone();
                let sf = self.scale_factor;
                Task::perform(
                    async move {
                        tokio::task::spawn_blocking(move || {
                            let reg =
                                qk80_core::marketplace::fetch_registry(&paths, &url, force_refresh)
                                    .map_err(|e| e.to_string())?;
                            let mut raw_previews = BTreeMap::new();
                            let mut baked_previews = BTreeMap::new();
                            for entry in &reg.plugins {
                                if let Some(bytes) = ensure_preview_bytes(&paths, entry) {
                                    if let Some(thumb) = bake_thumbnail_rgba(&bytes, sf) {
                                        baked_previews.insert(entry.id.clone(), thumb);
                                    }
                                    raw_previews.insert(entry.id.clone(), bytes);
                                }
                            }
                            Ok((reg, raw_previews, baked_previews))
                        })
                        .await
                        .map_err(|e| e.to_string())?
                    },
                    Message::MarketLoaded,
                )
            }
            Message::MarketLoaded(res) => {
                self.market_busy = false;
                self.installed = list_installed_plugins(&self.daemon.paths);
                match res {
                    Ok((reg, raw_previews, baked_previews)) => {
                        self.market_preview_raw = raw_previews;
                        self.market_previews.clear();
                        for (id, (w, h, rgba)) in baked_previews {
                            self.market_previews
                                .insert(id, iced_image::Handle::from_rgba(w, h, rgba));
                        }
                        self.toast = Some(format!("Loaded {} plugin(s)", reg.plugins.len()));
                        self.market_registry = Some(reg);
                    }
                    Err(e) => self.toast = Some(format!("Marketplace error: {e}")),
                }
                Task::none()
            }
            Message::SideloadPathChanged(s) => {
                self.sideload_path = s;
                Task::none()
            }
            Message::SideloadInstall => {
                let target = self.sideload_path.trim().to_string();
                if target.is_empty() {
                    return Task::none();
                }
                self.market_busy = true;
                let daemon = self.daemon.clone();
                Task::perform(
                    async move {
                        tokio::task::spawn_blocking(move || match daemon
                            .handle_request(IpcRequest::MarketInstall { target })
                        {
                            IpcResponse::Ok { message } => Ok(message),
                            IpcResponse::Error { message } => Err(message),
                            _ => Ok("Done".into()),
                        })
                        .await
                        .map_err(|e| e.to_string())?
                    },
                    Message::ActionFinished,
                )
            }
            Message::InstallMarketPlugin(id) => {
                self.market_busy = true;
                let daemon = self.daemon.clone();
                Task::perform(
                    async move {
                        tokio::task::spawn_blocking(move || match daemon
                            .handle_request(IpcRequest::MarketInstall { target: id })
                        {
                            IpcResponse::Ok { message } => Ok(message),
                            IpcResponse::Error { message } => Err(message),
                            _ => Ok("Installed".into()),
                        })
                        .await
                        .map_err(|e| e.to_string())?
                    },
                    Message::ActionFinished,
                )
            }
            Message::UninstallPlugin(id) => {
                self.market_busy = true;
                let daemon = self.daemon.clone();
                Task::perform(
                    async move {
                        tokio::task::spawn_blocking(move || match daemon
                            .handle_request(IpcRequest::MarketUninstall { id })
                        {
                            IpcResponse::Ok { message } => Ok(message),
                            IpcResponse::Error { message } => Err(message),
                            _ => Ok("Removed".into()),
                        })
                        .await
                        .map_err(|e| e.to_string())?
                    },
                    Message::ActionFinished,
                )
            }
            Message::ActionFinished(res) => {
                self.market_busy = false;
                self.installed = list_installed_plugins(&self.daemon.paths);
                match res {
                    Ok(msg) => self.toast = Some(msg),
                    Err(err) => self.toast = Some(format!("Error: {err}")),
                }
                Task::none()
            }
            Message::SelectPort(choice) => {
                let port = if choice == "Auto-detect" {
                    None
                } else {
                    Some(choice)
                };
                let _ = self.daemon.handle_request(IpcRequest::SetPort { port });
                self.sync_from_daemon();
                self.toast = Some("Updated serial port".into());
                Task::none()
            }
            Message::RefreshPorts => {
                self.ports = list_serial_ports();
                Task::none()
            }
            Message::ToggleAutostart(enable) => {
                if let Ok(exe) = std::env::current_exe() {
                    match set_autostart_enabled(enable, Path::new(&exe)) {
                        Ok(()) => {
                            self.autostart = enable;
                            self.toast = Some(if enable {
                                "Enabled launch at Windows login".into()
                            } else {
                                "Disabled launch at Windows login".into()
                            });
                        }
                        Err(e) => self.toast = Some(format!("Autostart error: {e}")),
                    }
                }
                Task::none()
            }
            Message::RegistryUrlChanged(u) => {
                self.registry_url_input = u;
                Task::none()
            }
            Message::SaveRegistryUrl => {
                match self
                    .daemon
                    .set_registry_url(self.registry_url_input.trim().to_string())
                {
                    Ok(()) => self.toast = Some("Saved marketplace URL".into()),
                    Err(e) => self.toast = Some(format!("Save error: {e}")),
                }
                Task::none()
            }
            Message::QuitApp => {
                self.tray.take();
                self.daemon.shutdown();
                iced::exit()
            }
        }
    }

    fn reload_selected_config(&mut self) {
        self.config_values = self
            .selected_config_plugin
            .as_deref()
            .and_then(|id| self.installed.iter().find(|p| p.id == id))
            .map(|p| load_plugin_config(&self.daemon.paths, &p.id, &p.manifest.config_schema))
            .unwrap_or_default();
    }

    fn apply_config_update(&mut self, key: String, value: Value) {
        let Some(id) = self.selected_config_plugin.clone() else {
            return;
        };
        self.config_values.insert(key.clone(), value.clone());

        let mut updates = Map::new();
        updates.insert(key, value);
        match self.daemon.handle_request(IpcRequest::SetConfig { id, updates }) {
            IpcResponse::Config { values, .. } => {
                self.config_values = values;
                self.toast = Some("Applied live".into());
            }
            IpcResponse::Error { message } => {
                self.toast = Some(message);
            }
            _ => {}
        }
    }

    fn view(&self, _id: window::Id) -> Element<'_, Message> {
        let sidebar = self.view_sidebar();
        let body = match self.tab {
            Tab::Dashboard => self.view_dashboard(),
            Tab::Configure => self.view_configure(),
            Tab::Marketplace => self.view_marketplace(),
            Tab::Settings => self.view_settings(),
        };

        let content = column![
            container(body).width(Length::Fill).height(Length::Fill).padding(12),
            self.view_footer(),
        ]
        .width(Length::Fill)
        .height(Length::Fill);

        container(row![sidebar, content].height(Length::Fill))
            .width(Length::Fill)
            .height(Length::Fill)
            .style(|_| container::Style {
                background: Some(Background::Color(BG_BLACK)),
                ..Default::default()
            })
            .into()
    }

    fn view_sidebar(&self) -> Element<'_, Message> {
        let nav_btn = |label: &'static str, tab: Tab| {
            let active = self.tab == tab;
            button(text(label).size(13).color(if active { TEXT_MAIN } else { TEXT_DIM }))
                .width(Length::Fill)
                .padding([7, 10])
                .on_press(Message::SelectTab(tab))
                .style(move |_, status| {
                    let hovered = matches!(status, button::Status::Hovered);
                    button::Style {
                        background: Some(Background::Color(if active {
                            BG_CARD
                        } else if hovered {
                            BG_ELEV
                        } else {
                            Color::TRANSPARENT
                        })),
                        border: Border {
                            radius: 0.0.into(),
                            width: if active { 1.0 } else { 0.0 },
                            color: if active { ACCENT } else { Color::TRANSPARENT },
                        },
                        text_color: if active { TEXT_MAIN } else { TEXT_DIM },
                        ..Default::default()
                    }
                })
        };

        let conn_color = if self.status.connected {
            ACCENT
        } else {
            TEXT_DIM
        };
        let conn_label = if self.status.connected {
            format!(
                "ONLINE ({})",
                self.status.port_name.as_deref().unwrap_or("USB")
            )
        } else {
            "OFFLINE".to_string()
        };

        container(
            column![
                column![
                    text("QK80 MK2").size(16).color(TEXT_MAIN),
                    text("LIVE DISPLAY").size(10).color(ACCENT),
                ]
                .spacing(1),
                Space::new().height(10),
                nav_btn("Dashboard", Tab::Dashboard),
                nav_btn("Configure", Tab::Configure),
                nav_btn("Marketplace", Tab::Marketplace),
                nav_btn("Settings", Tab::Settings),
                Space::new().height(Length::Fill),
                container(
                    column![
                        text(conn_label).size(11).color(conn_color),
                        text(if self.daemon.paths.is_portable {
                            "Portable mode"
                        } else {
                            "Standard mode"
                        })
                        .size(10)
                        .color(TEXT_DIM),
                    ]
                    .spacing(2)
                )
                .padding(8)
                .width(Length::Fill)
                .style(card_style),
                button(text("Quit Service").size(12).color(TEXT_DIM))
                    .width(Length::Fill)
                    .padding([6, 10])
                    .style(secondary_btn_style)
                    .on_press(Message::QuitApp),
            ]
            .spacing(5)
            .padding(10),
        )
        .width(164)
        .height(Length::Fill)
        .style(|_| container::Style {
            background: Some(Background::Color(BG_PANEL)),
            border: Border {
                radius: 0.0.into(),
                width: 1.0,
                color: BORDER_COLOR,
            },
            ..Default::default()
        })
        .into()
    }

    fn view_footer(&self) -> Element<'_, Message> {
        let status_txt = self
            .toast
            .as_deref()
            .unwrap_or("Close window to minimize to system tray");
        container(
            row![
                text(status_txt).size(11).color(TEXT_DIM),
                Space::new().width(Length::Fill),
                text(format!(
                    "pushed {}  |  skipped {}  |  hb {}",
                    self.status.stats.frames_pushed,
                    self.status.stats.frames_skipped,
                    self.status.stats.heartbeats
                ))
                .size(11)
                .color(TEXT_DIM),
            ]
            .align_y(Alignment::Center),
        )
        .padding([6, 12])
        .width(Length::Fill)
        .style(|_| container::Style {
            background: Some(Background::Color(BG_PANEL)),
            border: Border {
                radius: 0.0.into(),
                width: 1.0,
                color: BORDER_COLOR,
            },
            ..Default::default()
        })
        .into()
    }

    fn view_dashboard(&self) -> Element<'_, Message> {
        let preview_widget: Element<'_, Message> = if let Some(handle) = &self.preview_handle {
            iced_image::Image::new(handle.clone())
                .width(280)
                .height(150)
                .into()
        } else {
            let placeholder: String = if self.status.paused {
                "PAUSED".to_string()
            } else if self.status.active_plugin.is_some() {
                if let Some(st) = &self.status.standby_text {
                    format!("STANDBY: {}", st.to_ascii_uppercase())
                } else {
                    "STARTING PLUGIN...\n(First run sets up Python env)".to_string()
                }
            } else {
                "NO LIVE FRAME".to_string()
            };
            container(
                text(placeholder)
                    .size(11)
                    .color(TEXT_DIM)
                    .align_x(iced::alignment::Horizontal::Center),
            )
            .width(280)
            .height(150)
            .center_x(Length::Fixed(280.0))
            .center_y(Length::Fixed(150.0))
            .style(|_| container::Style {
                background: Some(Background::Color(BG_BLACK)),
                ..Default::default()
            })
            .into()
        };

        let active_label = self
            .status
            .active_plugin
            .as_deref()
            .unwrap_or("None");

        let hero_subtitle: String = if self.status.paused {
            "Paused — screensaver clock".to_string()
        } else if self.status.active_plugin.is_some() {
            if self.preview_handle.is_some() {
                "Streaming to SRAM (0 flash wear)".to_string()
            } else if let Some(st) = &self.status.standby_text {
                format!("Standby — {st}")
            } else {
                "Starting plugin (first run downloads Python & deps)...".to_string()
            }
        } else {
            "Idle — activate a plugin below".to_string()
        };

        let hero = container(
            row![
                container(preview_widget).padding(2).style(|_| container::Style {
                    background: Some(Background::Color(BG_BLACK)),
                    border: Border {
                        radius: 0.0.into(),
                        width: 1.0,
                        color: BORDER_COLOR,
                    },
                    ..Default::default()
                }),
                Space::new().width(14),
                column![
                    text(format!("ACTIVE: {}", active_label.to_ascii_uppercase()))
                        .size(15)
                        .color(TEXT_MAIN),
                    text(hero_subtitle)
                        .size(12)
                        .color(TEXT_DIM),
                    Space::new().height(8),
                    row![
                        button(
                            text(if self.status.paused { "Resume" } else { "Pause" })
                                .size(12)
                                .color(TEXT_MAIN)
                        )
                        .padding([6, 14])
                        .style(accent_btn_style)
                        .on_press(Message::TogglePause),
                        button(text("Stop").size(12).color(TEXT_MAIN))
                            .padding([6, 14])
                            .style(secondary_btn_style)
                            .on_press(Message::StopPlugin),
                    ]
                    .spacing(6),
                ]
                .spacing(4),
            ]
            .align_y(Alignment::Center),
        )
        .padding(10)
        .width(Length::Fill)
        .style(card_style);

        let mut list = column![].spacing(6);
        for p in &self.installed {
            let is_active = self.status.active_plugin.as_deref() == Some(p.id.as_str())
                && !self.status.paused;
            let pid = p.id.clone();
            let pid_cfg = p.id.clone();
            let has_cfg = !p.manifest.config_schema.is_empty();

            let mut actions = row![].spacing(6);
            if has_cfg {
                actions = actions.push(
                    button(text("Configure").size(12).color(TEXT_MAIN))
                        .padding([5, 10])
                        .style(secondary_btn_style)
                        .on_press(Message::OpenConfigureFor(pid_cfg)),
                );
            }
            actions = actions.push(
                button(text(if is_active { "Active" } else { "Activate" }).size(12).color(TEXT_MAIN))
                    .padding([5, 12])
                    .style(if is_active {
                        accent_btn_style
                    } else {
                        secondary_btn_style
                    })
                    .on_press(Message::ActivatePlugin(pid)),
            );

            let card = container(
                row![
                    column![
                        row![
                            text(&p.manifest.name).size(14).color(TEXT_MAIN),
                            Space::new().width(6),
                            text(format!("v{}", p.manifest.version))
                                .size(11)
                                .color(TEXT_DIM),
                        ]
                        .align_y(Alignment::Center),
                        text(&p.manifest.description).size(12).color(TEXT_DIM),
                    ]
                    .spacing(2)
                    .width(Length::Fill),
                    actions,
                ]
                .align_y(Alignment::Center),
            )
            .padding([8, 10])
            .width(Length::Fill)
            .style(card_style);
            list = list.push(card);
        }

        column![
            hero,
            Space::new().height(10),
            text("INSTALLED PLUGINS").size(11).color(TEXT_DIM),
            Space::new().height(6),
            padded_scrollable(list),
        ]
        .into()
    }

    fn view_configure(&self) -> Element<'_, Message> {
        let plugin_ids: Vec<String> = self.installed.iter().map(|p| p.id.clone()).collect();
        let selector = pick_list(
            plugin_ids,
            self.selected_config_plugin.clone(),
            Message::SelectConfigPlugin,
        )
        .style(sharp_pick_list_style)
        .menu_style(sharp_menu_style)
        .placeholder("Choose plugin...");

        let header = row![
            text("CONFIGURE").size(15).color(TEXT_MAIN),
            Space::new().width(Length::Fill),
            selector,
            button(text("Reset Defaults").size(12).color(TEXT_MAIN))
                .padding([6, 10])
                .style(secondary_btn_style)
                .on_press(Message::ResetConfig),
        ]
        .spacing(8)
        .align_y(Alignment::Center);

        let body: Element<'_, Message> = if let Some(pid) = &self.selected_config_plugin {
            if let Some(plugin) = self.installed.iter().find(|p| &p.id == pid) {
                if plugin.manifest.config_schema.is_empty() {
                    container(
                        text("This plugin exposes no configurable options.")
                            .size(13)
                            .color(TEXT_DIM),
                    )
                    .padding(12)
                    .width(Length::Fill)
                    .style(card_style)
                    .into()
                } else {
                    let mut col = column![].spacing(6);
                    for field in &plugin.manifest.config_schema {
                        col = col.push(self.render_config_field(field));
                    }
                    padded_scrollable(col).into()
                }
            } else {
                text("Plugin not found").color(TEXT_DIM).into()
            }
        } else {
            text("Select a plugin to configure.").color(TEXT_DIM).into()
        };

        column![header, Space::new().height(10), body].into()
    }

    fn render_config_field<'a>(&'a self, field: &'a ConfigField) -> Element<'a, Message> {
        let key = field.key.clone();
        let cur = self.config_values.get(&field.key).unwrap_or(&field.default);

        let control: Element<'a, Message> = match field.field_type {
            ConfigFieldType::Select => {
                let choices: Vec<String> = field
                    .options
                    .as_deref()
                    .unwrap_or(&[])
                    .iter()
                    .map(|o| o.value().to_string())
                    .collect();
                let selected = cur.as_str().map(|s| s.to_string());
                pick_list(choices, selected, move |v| {
                    Message::ConfigSelectChanged(key.clone(), v)
                })
                .style(sharp_pick_list_style)
                .menu_style(sharp_menu_style)
                .width(190)
                .into()
            }
            ConfigFieldType::Boolean => {
                let val = cur.as_bool().unwrap_or(false);
                toggler(val)
                    .style(sharp_toggler_style)
                    .on_toggle(move |b| Message::ConfigBoolChanged(key.clone(), b))
                    .into()
            }
            ConfigFieldType::Integer => {
                let lo = field.min.unwrap_or(0.0) as i32;
                let hi = field.max.unwrap_or(100.0) as i32;
                let val = cur.as_i64().unwrap_or(lo as i64) as i32;
                row![
                    slider(lo..=hi, val, move |n| {
                        Message::ConfigIntChanged(key.clone(), n as i64)
                    })
                    .style(sharp_slider_style)
                    .width(170),
                    text(val.to_string()).size(12).color(TEXT_MAIN),
                ]
                .spacing(8)
                .align_y(Alignment::Center)
                .into()
            }
            ConfigFieldType::Number => {
                let lo = field.min.unwrap_or(0.0);
                let hi = field.max.unwrap_or(100.0);
                let val = cur.as_f64().unwrap_or(lo);
                row![
                    slider(lo..=hi, val, move |n| {
                        Message::ConfigFloatChanged(key.clone(), n)
                    })
                    .style(sharp_slider_style)
                    .step(field.step.unwrap_or(0.1))
                    .width(170),
                    text(format!("{val:.1}")).size(12).color(TEXT_MAIN),
                ]
                .spacing(8)
                .align_y(Alignment::Center)
                .into()
            }
            ConfigFieldType::String | ConfigFieldType::Color => {
                let val = cur.as_str().unwrap_or("").to_string();
                if field.field_type == ConfigFieldType::Color {
                    let swatch_color = qk80_core::manifest::parse_hex_color_rgb(&val)
                        .map(|(r, g, b)| Color::from_rgb8(r, g, b))
                        .unwrap_or(BG_BLACK);
                    let input = text_input("#RRGGBB", &val)
                        .on_input({
                            let k = field.key.clone();
                            move |s| Message::ConfigStringChanged(k.clone(), s)
                        })
                        .style(sharp_input_style)
                        .width(110);
                    return container(
                        row![
                            column![
                                text(&field.label).size(13).color(TEXT_MAIN),
                                text(field.description.as_deref().unwrap_or(""))
                                    .size(11)
                                    .color(TEXT_DIM),
                            ]
                            .spacing(2)
                            .width(Length::Fill),
                            container(Space::new().width(20).height(20)).style(move |_| {
                                container::Style {
                                    background: Some(Background::Color(swatch_color)),
                                    border: Border {
                                        radius: 0.0.into(),
                                        width: 1.0,
                                        color: BORDER_COLOR,
                                    },
                                    ..Default::default()
                                }
                            }),
                            input,
                        ]
                        .spacing(8)
                        .align_y(Alignment::Center),
                    )
                    .padding([8, 10])
                    .width(Length::Fill)
                    .style(card_style)
                    .into();
                }
                text_input("", &val)
                    .on_input(move |s| Message::ConfigStringChanged(key.clone(), s))
                    .style(sharp_input_style)
                    .width(190)
                    .into()
            }
            ConfigFieldType::Secret => {
                let val = cur.as_str().unwrap_or("").to_string();
                text_input("••••••", &val)
                    .secure(true)
                    .on_input(move |s| Message::ConfigStringChanged(key.clone(), s))
                    .style(sharp_input_style)
                    .width(190)
                    .into()
            }
        };

        container(
            row![
                column![
                    text(&field.label).size(13).color(TEXT_MAIN),
                    text(field.description.as_deref().unwrap_or(""))
                        .size(11)
                        .color(TEXT_DIM),
                ]
                .spacing(2)
                .width(Length::Fill),
                control,
            ]
            .spacing(10)
            .align_y(Alignment::Center),
        )
        .padding([8, 10])
        .width(Length::Fill)
        .style(card_style)
        .into()
    }

    fn view_marketplace(&self) -> Element<'_, Message> {
        let top = row![
            text("MARKETPLACE").size(15).color(TEXT_MAIN),
            Space::new().width(Length::Fill),
            text_input("Search plugins...", &self.market_search)
                .on_input(Message::MarketSearchChanged)
                .style(sharp_input_style)
                .width(190),
            button(text(if self.market_busy { "Loading..." } else { "Refresh" }).size(12).color(TEXT_MAIN))
                .padding([6, 12])
                .style(secondary_btn_style)
                .on_press(Message::LoadMarket {
                    force_refresh: true,
                }),
        ]
        .spacing(8)
        .align_y(Alignment::Center);

        let sideload = row![
            text_input("Local plugin folder path to sideload...", &self.sideload_path)
                .on_input(Message::SideloadPathChanged)
                .style(sharp_input_style)
                .width(Length::Fill),
            button(text("Sideload").size(12).color(TEXT_MAIN))
                .padding([6, 12])
                .style(secondary_btn_style)
                .on_press(Message::SideloadInstall),
        ]
        .spacing(8);

        let mut list = column![].spacing(6);
        if let Some(reg) = &self.market_registry {
            let q = self.market_search.trim().to_ascii_lowercase();
            for entry in &reg.plugins {
                if !q.is_empty()
                    && !entry.id.to_ascii_lowercase().contains(&q)
                    && !entry.name.to_ascii_lowercase().contains(&q)
                    && !entry.description.to_ascii_lowercase().contains(&q)
                {
                    continue;
                }
                list = list.push(self.render_market_card(entry));
            }
        } else {
            list = list.push(
                text(if self.market_busy {
                    "Fetching registry.json..."
                } else {
                    "Click Refresh to load the marketplace registry."
                })
                .size(12)
                .color(TEXT_DIM),
            );
        }

        column![
            top,
            Space::new().height(6),
            sideload,
            Space::new().height(8),
            padded_scrollable(list),
        ]
        .into()
    }

    fn render_market_card<'a>(&'a self, entry: &'a RegistryEntry) -> Element<'a, Message> {
        let thumb: Element<'a, Message> = if let Some(h) = self.market_previews.get(&entry.id) {
            iced_image::Image::new(h.clone())
                .width(140)
                .height(75)
                .content_fit(ContentFit::Fill)
                .filter_method(iced_image::FilterMethod::Nearest)
                .into()
        } else {
            container(text("320x172").size(10).color(TEXT_DIM))
                .width(140)
                .height(75)
                .center_x(Length::Fixed(140.0))
                .center_y(Length::Fixed(75.0))
                .style(|_| container::Style {
                    background: Some(Background::Color(BG_BLACK)),
                    ..Default::default()
                })
                .into()
        };

        let installed = self
            .installed
            .iter()
            .find(|p| p.id.eq_ignore_ascii_case(&entry.id));
        let id_inst = entry.id.clone();
        let id_rem = entry.id.clone();

        let action_row: Element<'a, Message> = match installed {
            Some(p) if p.manifest.version == entry.version => {
                let badge_label = if p.source == "workspace" {
                    "INSTALLED (LOCAL)"
                } else {
                    "INSTALLED"
                };
                let badge = container(text(badge_label).size(11).color(TEXT_DIM))
                    .padding([4, 8])
                    .style(badge_style);
                if p.source == "installed" {
                    row![
                        badge,
                        button(text("Remove").size(12).color(TEXT_MAIN))
                            .padding([4, 10])
                            .style(secondary_btn_style)
                            .on_press(Message::UninstallPlugin(id_rem)),
                    ]
                    .spacing(6)
                    .align_y(Alignment::Center)
                    .into()
                } else {
                    row![badge].into()
                }
            }
            Some(p) => {
                let mut r = row![button(
                    text(format!("Update -> v{}", entry.version))
                        .size(12)
                        .color(TEXT_MAIN)
                )
                .padding([4, 10])
                .style(accent_btn_style)
                .on_press(Message::InstallMarketPlugin(id_inst))]
                .spacing(6);
                if p.source == "installed" {
                    r = r.push(
                        button(text("Remove").size(12).color(TEXT_MAIN))
                            .padding([4, 10])
                            .style(secondary_btn_style)
                            .on_press(Message::UninstallPlugin(id_rem)),
                    );
                }
                r.align_y(Alignment::Center).into()
            }
            None => button(text("Install").size(12).color(TEXT_MAIN))
                .padding([4, 14])
                .style(accent_btn_style)
                .on_press(Message::InstallMarketPlugin(id_inst))
                .into(),
        };

        container(
            row![
                container(thumb).padding(1).style(|_| container::Style {
                    background: Some(Background::Color(BG_BLACK)),
                    border: Border {
                        radius: 0.0.into(),
                        width: 1.0,
                        color: BORDER_COLOR,
                    },
                    ..Default::default()
                }),
                Space::new().width(10),
                column![
                    row![
                        text(&entry.name).size(14).color(TEXT_MAIN),
                        Space::new().width(6),
                        text(format!("v{}  ·  {}", entry.version, entry.author))
                            .size(11)
                            .color(TEXT_DIM),
                    ]
                    .align_y(Alignment::Center),
                    text(&entry.description).size(12).color(TEXT_DIM),
                    Space::new().height(2),
                    action_row,
                ]
                .spacing(3)
                .width(Length::Fill),
            ]
            .align_y(Alignment::Center),
        )
        .padding(8)
        .width(Length::Fill)
        .style(card_style)
        .into()
    }

    fn view_settings(&self) -> Element<'_, Message> {
        let mut port_choices = vec!["Auto-detect".to_string()];
        for p in &self.ports {
            port_choices.push(p.name.clone());
        }
        let selected_port = self
            .configured_port
            .clone()
            .unwrap_or_else(|| "Auto-detect".to_string());

        let settings_card = container(
            column![
                row![
                    text("Serial Port").size(13).color(TEXT_MAIN).width(140),
                    pick_list(port_choices, Some(selected_port), Message::SelectPort)
                        .style(sharp_pick_list_style)
                        .menu_style(sharp_menu_style)
                        .width(190),
                    button(text("Scan").size(12).color(TEXT_MAIN))
                        .padding([5, 10])
                        .style(secondary_btn_style)
                        .on_press(Message::RefreshPorts),
                ]
                .spacing(8)
                .align_y(Alignment::Center),
                row![
                    text("Start with Windows").size(13).color(TEXT_MAIN).width(140),
                    toggler(self.autostart)
                        .style(sharp_toggler_style)
                        .on_toggle(Message::ToggleAutostart),
                ]
                .spacing(8)
                .align_y(Alignment::Center),
                row![
                    text("Marketplace URL").size(13).color(TEXT_MAIN).width(140),
                    text_input("https://...", &self.registry_url_input)
                        .on_input(Message::RegistryUrlChanged)
                        .style(sharp_input_style)
                        .width(Length::Fill),
                    button(text("Save").size(12).color(TEXT_MAIN))
                        .padding([5, 10])
                        .style(secondary_btn_style)
                        .on_press(Message::SaveRegistryUrl),
                ]
                .spacing(8)
                .align_y(Alignment::Center),
                row![
                    text("Data Directory").size(13).color(TEXT_MAIN).width(140),
                    text(self.daemon.paths.data_dir.display().to_string())
                        .size(11)
                        .color(TEXT_DIM),
                ]
                .spacing(8)
                .align_y(Alignment::Center),
            ]
            .spacing(10),
        )
        .padding(10)
        .width(Length::Fill)
        .style(card_style);

        let mut logs_col = column![].spacing(2);
        for line in self.cached_logs.iter().rev().take(60) {
            logs_col = logs_col.push(text(line).size(11).color(TEXT_DIM));
        }

        column![
            text("SETTINGS").size(15).color(TEXT_MAIN),
            Space::new().height(8),
            settings_card,
            Space::new().height(10),
            text("SERVICE LOGS").size(11).color(TEXT_DIM),
            Space::new().height(4),
            container(padded_scrollable(logs_col))
                .padding(8)
                .width(Length::Fill)
                .height(Length::Fill)
                .style(card_style),
        ]
        .into()
    }
}

fn card_style(_theme: &Theme) -> container::Style {
    container::Style {
        background: Some(Background::Color(BG_CARD)),
        border: Border {
            radius: 0.0.into(),
            width: 1.0,
            color: BORDER_COLOR,
        },
        ..Default::default()
    }
}

fn badge_style(_theme: &Theme) -> container::Style {
    container::Style {
        background: Some(Background::Color(BG_PANEL)),
        border: Border {
            radius: 0.0.into(),
            width: 1.0,
            color: BORDER_COLOR,
        },
        ..Default::default()
    }
}

fn accent_btn_style(_theme: &Theme, status: button::Status) -> button::Style {
    let bg = match status {
        button::Status::Hovered => ACCENT_HOVER,
        button::Status::Pressed => ACCENT_DIM,
        _ => ACCENT,
    };
    button::Style {
        background: Some(Background::Color(bg)),
        border: Border {
            radius: 0.0.into(),
            width: 1.0,
            color: ACCENT,
        },
        text_color: TEXT_MAIN,
        ..Default::default()
    }
}

fn secondary_btn_style(_theme: &Theme, status: button::Status) -> button::Style {
    let bg = match status {
        button::Status::Hovered => BG_ELEV,
        button::Status::Pressed => BG_PANEL,
        _ => BG_CARD,
    };
    button::Style {
        background: Some(Background::Color(bg)),
        border: Border {
            radius: 0.0.into(),
            width: 1.0,
            color: BORDER_COLOR,
        },
        text_color: TEXT_MAIN,
        ..Default::default()
    }
}

fn sharp_input_style(_theme: &Theme, status: text_input::Status) -> text_input::Style {
    let border_color = match status {
        text_input::Status::Focused { .. } => ACCENT,
        _ => BORDER_COLOR,
    };
    text_input::Style {
        background: Background::Color(BG_BLACK),
        border: Border {
            radius: 0.0.into(),
            width: 1.0,
            color: border_color,
        },
        icon: TEXT_DIM,
        placeholder: TEXT_DIM,
        value: TEXT_MAIN,
        selection: ACCENT_DIM,
    }
}

fn sharp_pick_list_style(_theme: &Theme, status: pick_list::Status) -> pick_list::Style {
    let border_color = match status {
        pick_list::Status::Hovered | pick_list::Status::Opened { .. } => ACCENT,
        _ => BORDER_COLOR,
    };
    pick_list::Style {
        text_color: TEXT_MAIN,
        placeholder_color: TEXT_DIM,
        handle_color: TEXT_DIM,
        background: Background::Color(BG_BLACK),
        border: Border {
            radius: 0.0.into(),
            width: 1.0,
            color: border_color,
        },
    }
}

fn app_theme(_state: &App, _win: window::Id) -> Theme {
    Theme::custom(
        "QK80 Monochrome".to_string(),
        iced::theme::Palette {
            background: BG_BLACK,
            text: TEXT_MAIN,
            primary: ACCENT,
            success: ACCENT,
            warning: ACCENT,
            danger: ACCENT,
        },
    )
}

fn sharp_toggler_style(_theme: &Theme, status: toggler::Status) -> toggler::Style {
    let (bg, bg_border, fg) = match status {
        toggler::Status::Active { is_toggled } | toggler::Status::Hovered { is_toggled } => {
            if is_toggled {
                (ACCENT, ACCENT, TEXT_MAIN)
            } else {
                (BG_ELEV, BORDER_COLOR, TEXT_DIM)
            }
        }
        toggler::Status::Disabled { .. } => (BG_PANEL, BORDER_COLOR, TEXT_DIM),
    };
    toggler::Style {
        background: Background::Color(bg),
        background_border_width: 1.0,
        background_border_color: bg_border,
        foreground: Background::Color(fg),
        foreground_border_width: 0.0,
        foreground_border_color: Color::TRANSPARENT,
        text_color: None,
        border_radius: Some(0.0.into()),
        padding_ratio: 0.15,
    }
}

fn sharp_slider_style(_theme: &Theme, status: slider::Status) -> slider::Style {
    let fill = match status {
        slider::Status::Hovered => ACCENT_HOVER,
        slider::Status::Dragged => ACCENT_DIM,
        slider::Status::Active => ACCENT,
    };
    slider::Style {
        rail: slider::Rail {
            backgrounds: (Background::Color(fill), Background::Color(BG_ELEV)),
            width: 4.0,
            border: Border {
                radius: 0.0.into(),
                width: 0.0,
                color: Color::TRANSPARENT,
            },
        },
        handle: slider::Handle {
            shape: slider::HandleShape::Rectangle {
                width: 10,
                border_radius: 0.0.into(),
            },
            background: Background::Color(TEXT_MAIN),
            border_width: 1.0,
            border_color: ACCENT,
        },
    }
}

fn sharp_menu_style(_theme: &Theme) -> iced::widget::overlay::menu::Style {
    iced::widget::overlay::menu::Style {
        background: Background::Color(BG_PANEL),
        border: Border {
            width: 1.0,
            radius: 0.0.into(),
            color: BORDER_COLOR,
        },
        text_color: TEXT_MAIN,
        selected_text_color: TEXT_MAIN,
        selected_background: Background::Color(ACCENT),
        shadow: iced::Shadow::default(),
    }
}

fn padded_scrollable<'a>(
    content: impl Into<Element<'a, Message>>,
) -> scrollable::Scrollable<'a, Message> {
    let gutter = Padding {
        top: 0.0,
        right: 12.0,
        bottom: 0.0,
        left: 0.0,
    };
    scrollable(container(content).width(Length::Fill).padding(gutter))
        .direction(scrollable::Direction::Vertical(
            scrollable::Scrollbar::new()
                .width(6)
                .scroller_width(6)
                .spacing(2),
        ))
        .style(sharp_scrollable_style)
        .height(Length::Fill)
}

fn sharp_scrollable_style(theme: &Theme, status: scrollable::Status) -> scrollable::Style {
    let mut style = scrollable::default(theme, status);
    style.vertical_rail.border.radius = 0.0.into();
    style.vertical_rail.scroller.border.radius = 0.0.into();
    style.horizontal_rail.border.radius = 0.0.into();
    style.horizontal_rail.scroller.border.radius = 0.0.into();
    style
}
