# QK80 MK2 — Live Display Platform, Plugins & Portable App

A lightweight, portable native host app (`qk80-app` + `qk80` CLI), Python plugin SDK (`qk80_sdk`), and GitHub-powered plugin Marketplace for the **QK80 MK2 `"Live"` custom firmware**.

> **Ecosystem & Prerequisite:** **All plugins in this repository target the `"Live"` theme** (volatile SRAM streaming, **zero QSPI flash wear**, zero bricking risk).
> - **[`qk80mk2-custom-firmware`](https://github.com/Zephyr73/qk80mk2-custom-firmware)** — Flash once onto your keyboard's AT32F435 display MCU and switch to **Themes → Live**.
> - **[`qk80mk2`](https://github.com/Zephyr73/qk80mk2)** — Companion stock USB SDK & CLI, `PROTOCOL.md`, and complete dual-MCU `FIRMWARE.md` reference.
>
> Close `cfg.qwertykeys.com`, plug in via wired USB (`VID 0x514B / PID 0x4D02`), and stream live.

---

## Key Features

- **Tiny Portable Native App (Rust + `iced` `tiny-skia`)** — No Electron, no Chromium, no WebView bloat. Closing the window leaves only a minimal system tray icon running the USB service.
- **100% CLI & GUI Parity (`qk80.exe` + `qk80-app.exe`)** — Use the GUI tray app (with optional Windows login startup) **or** run standalone commands straight from PowerShell without any background service.
- **Live GitHub Marketplace** — Fetches `registry.json` from this repo, caches `320×172` previews, verifies `SHA-256` digests, and installs/updates plugins with **no app update required**.
- **Schema-Driven Plugin Configs** — Plugin developers declare `config_schema` in `plugin.json`; both the GUI and CLI auto-generate controls with live hot-reload (e.g. `music` theme switching).
- **Isolated Python Plugins (`qk80_sdk`)** — Crashes never take down the keyboard host, stray `print()` calls never corrupt frames, and multilingual TTF/TTC `FontChain` + carousel marquee utilities are built right in.

---

## Included Plugins

| Plugin | Default FPS | Config | Description |
|---|---:|---|---|
| `hello` | `4.0` | — | Minimal starter clock with animated pulse bar ([plugins/hello](plugins/hello)) |
| `music` | `4.0` | `theme` | Now-playing card with 108×108 album art, glowing dotted progress bar, multilingual `FontChain`, carousel marquee, 10s skip grace buffer & Windows SMTC ([plugins/music](plugins/music)) |
| `steam` | `1.0` | `theme` | Active Steam game, cover art, AppID & live session playtime ([plugins/steam](plugins/steam)) |
| `weather` | `0.5` | `city`, `units`, `theme` | Current temp, vector weather icon & 9-hour forecast via keyless Open-Meteo ([plugins/weather](plugins/weather)) |
| `volume` | `8.0` | `theme`, `auto_hide` | Windows master volume, per-app sessions & live segmented VU meters ([plugins/volume](plugins/volume)) |
| `ticker` | `1.0` | `symbols`, `cycle_seconds` | Rotating stock & crypto ticker with intraday sparklines ([plugins/ticker](plugins/ticker)) |
| `pet` | `6.0` | `pet_name`, `theme`, `sleep_at_night` | Pixel-art Tamagotchi pet with bounce/blink animations, night sleep cycle & persistent age ([plugins/pet](plugins/pet)) |
| `telemetry` | `1.0` | `theme`, `temp_unit` | Live CPU sparkline, NVIDIA GPU temp/VRAM (or Disk) & RAM usage ([plugins/telemetry](plugins/telemetry)) |

---

## Quick Start

### Option A — Portable Native App (`qk80-app.exe` & `qk80.exe`)
Users have two choices (no pre-built `.exe` binaries are committed to git):
1. **Download the portable ZIP** (`qk80-live-v<version>-windows-x64.zip`) from **GitHub Releases** — unzip anywhere and double-click `qk80-app.exe`. **No Python installation required:** `uv.exe` is bundled inside `data/runtime/` and automatically fetches a portable Python 3.11+ runtime (latest stable, e.g. 3.14) and each plugin's dependencies into `./data/runtime/` on first plugin launch (internet required once; cached locally afterward).
2. **Or build from source yourself** (requires Rust `cargo` and `uv` on `PATH` so `package_portable.ps1` can bundle `uv.exe`):
```powershell
# Build & package portable Windows bundle (dist/qk80-live-v<version>-windows-x64.zip)
powershell -ExecutionPolicy Bypass -File scripts/package_portable.ps1

# Launch native GUI + system tray (or pass --tray to start minimized)
dist\portable\qk80-app.exe

# Or use the standalone CLI (no GUI or background service required)
dist\portable\qk80.exe list
dist\portable\qk80.exe ports
dist\portable\qk80.exe market list
dist\portable\qk80.exe run hello --seconds 15
dist\portable\qk80.exe config music set theme=blue
dist\portable\qk80.exe preview music --set theme=white --out scratch/music_white.png
dist\portable\qk80.exe run music --verbose
```

### Option B — Python Developer Setup (Rapid Plugin Iteration)
```powershell
git clone https://github.com/Zephyr73/qk80mk2-plugins.git
cd qk80mk2-plugins
uv sync --extra all

.venv\Scripts\python.exe runner.py --list
.venv\Scripts\python.exe runner.py music --config
.venv\Scripts\python.exe runner.py music --demo --preview scratch/music.png --set theme=tea
.venv\Scripts\python.exe runner.py music --usb --smtc --set theme=blue --verbose
```

---

## Contribute a Plugin in 3 Steps

No manual registry editing required — just add a folder and open a PR!

1. **Copy the starter template:** `templates/python-starter/` → `plugins/<your-id>/`
2. **Edit `plugin.json` and `main.py`**, and render your **`320×172` `preview.png`**:
   ```powershell
   .venv\Scripts\python.exe runner.py <your-id> --preview plugins/<your-id>/preview.png
   ```
3. **Validate & test:**
   ```powershell
   .venv\Scripts\python.exe scripts/build_registry.py --check
   .venv\Scripts\python.exe -m pytest -v
   ```

When merged to `main`, GitHub Actions automatically zips your plugin, computes its `SHA-256`, and updates `registry.json` so every user sees it in the Marketplace immediately.

---

## Documentation

| Guide | Contents |
|---|---|
| **[docs/CONTRIBUTING.md](docs/CONTRIBUTING.md)** | Complete step-by-step developer guide for contributing plugins & PR checklist |
| **[docs/HOST_PROTOCOL.md](docs/HOST_PROTOCOL.md)** | `plugin.json` manifest, `config_schema`, `stdin`/`stdout` bridge, and `registry.json` specs |
| **[docs/APP_ARCHITECTURE.md](docs/APP_ARCHITECTURE.md)** | Portable Rust app (`qk80-core`, `qk80-cli`, `qk80-gui`), IPC, portable mode & build |
| **[docs/PLUGIN_GUIDE.md](docs/PLUGIN_GUIDE.md)** | `qk80_sdk` API, 320×172 UI/multilingual best practices, and `IAMT` wire protocol spec |
| **[docs/DEBUGGING.md](docs/DEBUGGING.md)** | Previews, tests, wire-size profiling, USB CDC, Windows SMTC, and troubleshooting |

AI coding agent entrypoints: [AGENTS.md](AGENTS.md), [CLAUDE.md](CLAUDE.md), [.github/copilot-instructions.md](.github/copilot-instructions.md).

---

## License & Attribution

Licensed under the **[MIT License](LICENSE)** (`Copyright (c) 2025-2026 Zephyr73`).

- You are free to use, fork, modify, distribute, and build on this project for any purpose (personal or commercial), provided you keep the copyright and license notice for attribution.
- **Third-Party Notice:** Official QK80 MK2 stock firmware binaries are not included in this repository and remain the property of their respective copyright holders (Qwertykeys).
