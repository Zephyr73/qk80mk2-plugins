# Portable Native App Architecture (`app/`)

The QK80 MK2 Live host app is a lightweight, portable **Rust workspace** producing two small native binaries with **100% feature parity** between CLI and GUI.

```text
app/crates/
├── qk80-core   Shared library (USB/IAMT, LZO1X, dirty-rect, IPC, marketplace, Python host)
├── qk80-cli    qk80.exe      (console CLI — standalone OR daemon remote control)
└── qk80-gui    qk80-app.exe  (native iced 0.14 tiny-skia GUI + system tray daemon)
```

---

## 1. Why Two Tiny Binaries?
On Windows, a single executable must choose either `SUBSYSTEM:CONSOLE` (flashes a black terminal window when double-clicked) or `SUBSYSTEM:WINDOWS` (silent output when invoked from PowerShell). Shipping `qk80.exe` and `qk80-app.exe` side by side gives clean terminal UX **and** clean tray/GUI UX while sharing 100% of logic through `qk80-core`.

---

## 2. Core Components (`qk80-core`)

| Module | Responsibility |
|---|---|
| `protocol.rs` | `IAMT` constants (`320×172`, `outer=320×173`), CRC-16/CCITT-FALSE, outer/inner packet builders, RGB24→RGB565 LE |
| `lzo1x.rs` | Pure-Rust LZO1X compressor matching PLC `lzo1x_validate()` (exact `0x11 0x00 0x00` EOF) |
| `canvas.rs` | Tight dirty-rect bounding box diffing, dedup, staging-buffer budget enforcement, heartbeats, standby, disconnect |
| `transport.rs` | `serialport` USB CDC (`0x514B:0x4D02`) with Master `v1.1.1` header-only first `0xE1` packet and `0xE2` cancel |
| `manifest.rs` | `plugin.json` / `registry.json` serde models + `config_schema` validation and CLI value parsing |
| `paths.rs` | Portable data directory resolution + optional local dev-repo detection |
| `config_store.rs` | Atomic JSON persistence for `data/config/app.json` and `data/config/plugins/<id>.json` |
| `marketplace.rs` | `registry.json` fetch (`ETag` cached), preview caching, SHA-256 verification, Zip Slip-safe extraction, sideloading |
| `plugin_host.rs` | Embeds `qk80_sdk` via `include_str!`, resolves `.venv` / `uv` / `python`, spawns subprocesses with `CREATE_NO_WINDOW` |
| `ipc.rs` | Authenticated localhost JSON-lines IPC (`127.0.0.1:0` + random 128-bit token in `data/daemon.lock`) |
| `daemon.rs` | Single background worker thread owning USB reconnect, active plugin lifecycle, live frame buffer, and IPC server |
| `startup.rs` | Optional Windows login startup via `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` (`--tray`) |

---

## 3. Portable Mode & Data Directory Resolution

`AppPaths::resolve()` chooses the data root in order:
1. `QK80_DATA_DIR` environment variable (if set)
2. `<exe_dir>/data` if `portable.txt` exists beside the executable (or `<exe_dir>` is writable and not inside `Program Files`)
3. OS standard user config directory (`%APPDATA%\qk80-live`, `~/Library/Application Support/qk80-live`, `~/.config/qk80-live`)

Inside `data/`:
- `config/app.json` — active plugin, serial port, marketplace URL, pause state
- `config/plugins/<id>.json` — user settings per plugin
- `plugins/<id>/` — installed marketplace/sideloaded plugins
- `cache/registry.json`, `cache/registry.etag`, `cache/previews/`
- `runtime/sdk/qk80_sdk/` — auto-extracted embedded Python SDK
- `daemon.lock` — ephemeral `{pid, port, token}` for single-instance & CLI↔GUI IPC

---

## 4. Building & Packaging

```powershell
# Run Rust unit tests (CRC-16, LZO1X strict roundtrip, IAMT framing, dirty-rect, zip-slip, config validation)
cargo test --manifest-path app/Cargo.toml --workspace

# Build optimized release binaries (opt-level = "z", LTO, stripped)
cargo build --release --manifest-path app/Cargo.toml

# Create portable Windows ZIP in dist/qk80-live-portable-windows-x64.zip
powershell -ExecutionPolicy Bypass -File scripts/package_portable.ps1
```

All dependencies are **pure Rust** (no C/C++ build scripts or WebView required), so the workspace builds cleanly on `x86_64-pc-windows-gnu` (as well as MSVC, macOS, and Linux).
