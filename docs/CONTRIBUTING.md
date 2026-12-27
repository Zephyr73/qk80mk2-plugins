# Contributing to QK80 MK2 Live Display

Everything you need to build, configure, preview, test, and submit a new plugin to the QK80 MK2 Marketplace — or contribute to the native app (`qk80` / `qk80-app`).

> **Prerequisite:** Flash **[`qk80mk2-custom-firmware`](https://github.com/Zephyr73/qk80mk2-custom-firmware)** onto your keyboard once and switch it to **Themes → Live**. **All plugins target the `"Live"` theme** (volatile SRAM streaming, zero QSPI flash wear). For stock USB protocol docs and `FIRMWARE.md`, see **[`qk80mk2`](https://github.com/Zephyr73/qk80mk2)**. This repo contains plugins, SDK, marketplace registry, and the portable PC host app only (no firmware C code or vendor binaries).

---

## 1. Repository Layout

```text
qk80mk2-plugins/
├── sdk/python/qk80_sdk/      Shared Python SDK (LivePlugin, FontChain, MarqueeRenderer, config, bridge)
├── plugins/
│   ├── __init__.py           Automatic folder discovery (no manual registration needed!)
│   ├── hello/                Minimal starter clock plugin (plugin.json, main.py, preview.png)
│   ├── music/                Now-playing plugin w/ 6 case-matched themes & Windows SMTC
│   ├── steam/                Active Steam game & cover art
│   ├── weather/              Open-Meteo weather card & 9-hour forecast
│   ├── volume/               Windows master/per-app mixer & VU meters
│   ├── ticker/               Stock & crypto sparkline ticker
│   ├── pet/                  Pixel-art Tamagotchi pet w/ persistent stats
│   └── telemetry/            Live CPU/GPU/RAM dashboard
├── templates/python-starter/ Copy-paste template for new plugins
├── live/                     Python IAMT / LZO1X / dirty-rect / USB CDC SDK
├── runner.py                 Lightweight Python dev runner (rapid iteration)
├── app/                      Portable native Rust host workspace
│   └── crates/
│       ├── qk80-core/        Shared library (IAMT, LZO1X, IPC, marketplace, Python host)
│       ├── qk80-cli/         qk80.exe — full-parity CLI
│       └── qk80-gui/         qk80-app.exe — native iced (tiny-skia) GUI + system tray
├── scripts/
│   ├── build_registry.py     Validates plugins, packages zips, builds registry.json
│   └── package_portable.ps1  Builds & zips portable Windows bundle
├── registry.json             Auto-generated Marketplace catalog (do not edit manually)
├── tests/                    Zero-hardware Python unit, bridge, and mock-serial tests
├── docs/                     Architecture, protocols, contributing, and debugging guides
└── .github/workflows/        CI, automatic registry publishing, and app releases
```

---

## 2. Add a New Plugin in 5 Minutes

Because `plugins/__init__.py` and `scripts/build_registry.py` discover folders automatically, **you never need to touch any shared registry file** (zero merge conflicts!).

### Step 1 — Copy the Starter Template
```powershell
Copy-Item -Recurse templates/python-starter plugins/weather
```
Pick a short lowercase `id` matching `^[a-z0-9][a-z0-9_-]{0,47}$`. **The folder name must match `id` in `plugin.json`.**

### Step 2 — Edit `plugins/<id>/plugin.json`
```json
{
  "id": "weather",
  "name": "Live Weather",
  "version": "1.0.0",
  "author": "YourGitHubName",
  "description": "Current temperature and conditions card",
  "runtime": "python",
  "entry": "main.py",
  "class": "WeatherPlugin",
  "default_fps": 0.2,
  "standby_text": "Weather offline",
  "standby_timeout_s": 10,
  "dependencies": ["pillow>=10.0.0"],
  "platforms": ["windows", "macos", "linux"],
  "permissions": ["network"],
  "tags": ["weather", "dashboard"],
  "config_schema": [
    {
      "key": "units",
      "type": "select",
      "label": "Units",
      "description": "Temperature unit",
      "group": "Display",
      "default": "C",
      "options": [
        { "value": "C", "label": "Celsius (°C)" },
        { "value": "F", "label": "Fahrenheit (°F)" }
      ]
    }
  ]
}
```
Full manifest and `config_schema` field reference: **[HOST_PROTOCOL.md](HOST_PROTOCOL.md)**.

### Step 3 — Implement `plugins/<id>/main.py`
Subclass `LivePlugin` from `qk80_sdk`:
- `on_config_change(self, config)` — called before `on_start()` and **live** whenever a user changes a setting in the GUI or CLI.
- `on_start()` — open resources (HTTP clients, sockets, OS media readers, background threads).
- `render(self, elapsed_s)` — return a **`320×172` `"RGB"` `PIL.Image.Image`**, or **`None`** when idle so the keyboard switches cleanly to its pure-black big-clock screensaver.
- `render_preview(self, elapsed_s)` — return a deterministic offline `320×172` RGB frame (used for `preview.png`, CLI previews, and CI checks without requiring live OS state or internet access).
- `standby_message()` — override to return dynamic ASCII status text (`<= 62` bytes).
- `on_stop()` — release external handles and stop threads cleanly.

**Important rules:**
- **Never print to `stdout` for protocol purposes** — `qk80_sdk.bridge` automatically redirects `sys.stdout` → `sys.stderr`, so `print()` is safe for logging, while keeping heavy debug spam quiet.
- **Do not block `render()` on slow network calls.** Fetch HTTP/API data on a background thread or rate-limit with `time.monotonic()`.
- **Keep dark backgrounds** (`#0A0B0D` or `#000000`) and pixel-identical static regions so dirty-rect diffing + LZO1X keep updates tiny and snappy (~15–35 ms for small updates).
- **Use `FontChain` + `MarqueeRenderer` from `qk80_sdk`** for any user-supplied text (titles, usernames, city names) so Japanese, Korean, Chinese, Cyrillic, Thai, Indic, Vietnamese, and symbols never render as `□` tofu boxes.

### Step 4 — Generate `preview.png` (`320×172`)
Every plugin **must** include `plugins/<id>/preview.png` at exact **`320×172`** pixels (RGB or RGBA):
```powershell
.venv\Scripts\python.exe runner.py weather --preview plugins/weather/preview.png --at 0.0
```
Open `plugins/weather/preview.png` and verify layout, contrast, margins, Unicode glyphs, and zero clipping.

### Step 5 — Validate, Test, and Preview Themes
```powershell
# Validate manifests, entry files, and exact 320x172 preview.png dimensions
.venv\Scripts\python.exe scripts/build_registry.py --check

# Run full zero-hardware Python test suite
.venv\Scripts\python.exe -m pytest -v

# Optional: test through the native Rust CLI (no reinstall needed in dev checkout!)
app\target\release\qk80.exe preview weather --out scratch/weather.png
app\target\release\qk80.exe run weather --seconds 10 --verbose
```

---

## 3. Declarative `config_schema` Reference

Adding a `config_schema` array in `plugin.json` **automatically creates both GUI controls and CLI commands** — zero app updates required!

| `type` | GUI Control | CLI Example | Extra Fields |
|---|---|---|---|
| `select` | Dropdown (`pick_list`) | `--set theme=blue` | `options`: `["a", "b"]` or `[{"value": "a", "label": "Alpha"}]` |
| `boolean` | Toggle switch | `--set show_art=true` | — |
| `integer` | Slider + value | `--set refresh=10` | `min`, `max`, `step` |
| `number` | Float slider + value | `--set speed=1.5` | `min`, `max`, `step` |
| `string` | Text input | `--set city=Tokyo` | — |
| `secret` | Masked input (redacted in CLI) | `--set api_key=...` | — |
| `color` | Color swatch + `#RRGGBB` input | `--set accent=#FF4B3E` | — |

Keep plugin configs minimal and intentional — e.g. `music` exposes only `theme` (`obsidian`, `blue`, `white`, `silver`, `pink`, `tea`) so users get clean customization without breaking layout.

---

## 4. `qk80_sdk` API Quick Reference

```python
from qk80_sdk import (
    LCD_WIDTH,                  # 320
    LCD_HEIGHT,                 # 172
    LivePlugin,                 # Abstract base class
    FontChain,                  # Multilingual TTF/TTC cmap fallback renderer
    MarqueeRenderer,            # Cached MP3-style dwell-and-loop text carousel
    DEFAULT_TITLE_FONT_SPECS,   # Bold multilingual font specs (Win/macOS/Linux)
    DEFAULT_ARTIST_FONT_SPECS,  # Regular multilingual font specs (Win/macOS/Linux)
    load_font,                  # Load monospace/fallback TrueType font
    parse_hex_color,            # "#RRGGBB" -> (r, g, b)
    read_ttf_cmap,              # Extract Unicode codepoints from TTF/TTC
)
```

---

## 5. How the Marketplace Works Automatically

When your Pull Request is merged into `main`:
1. `.github/workflows/ci.yml` already verified `pytest -v`, `scripts/build_registry.py --check`, and Rust `cargo test`.
2. `.github/workflows/publish-registry.yml` automatically:
   - Packages every `plugins/<id>/` folder into a deterministic `dist/<id>-<version>.zip`
   - Computes its `SHA-256` hash
   - Uploads the ZIPs to the `registry-latest` GitHub Release
   - Updates and commits `registry.json` on `main`
3. Every user's `qk80-app` and `qk80 market list` immediately discovers your new plugin with **no app update required**.

**Tip when updating an existing plugin:** bump `"version"` in `plugin.json` (semver, e.g. `"1.0.1"` → `"1.1.0"`) so users see the update available in the Marketplace.

---

## 6. Safe-Merge & Firmware Safety Rules

- **All plugins MUST target the `"Live"` theme** via `qk80_sdk` (never write to QSPI flash or bundle firmware C code / `.uf2` files).
- **Updating an existing plugin:** bump semver `"version"` in `plugin.json` (e.g. `1.0.0` → `1.1.0`), regenerate `preview.png` if visuals changed, update tests in `tests/test_plugins.py`, and **do not hand-edit `registry.json`** (CI regenerates it on merge to `main`).
- **Contributing to the portable Rust app (`app/`):** keep 100% CLI (`qk80`) and GUI (`qk80-app`) parity, use **pure-Rust dependencies only** (`x86_64-pc-windows-gnu` compatible), keep `iced` on `tiny-skia` (no `wgpu`), and follow the CI workflow path filters (`ci.yml`, `publish-registry.yml`, `release-app.yml`).
- **Respect `IAMT` wire invariants** in both `live/` and `app/crates/qk80-core/` (`outer=320×173`, isolated 20-byte first `0xE1` packet, strict LZO1X `0x11 0x00 0x00` EOF, partial rect staging check, `op=0x02` disconnect on exit).

---

## 7. Pull Request Checklist

- [ ] Folder is `plugins/<id>/` and `<id>` matches `plugin.json` `"id"`
- [ ] `plugin.json` passes `scripts/build_registry.py --check`
- [ ] `plugins/<id>/preview.png` is exact `320×172` and visually inspected
- [ ] `render()` returns `320×172` `"RGB"` or `None` when idle
- [ ] `render_preview()` works offline without internet or live OS state
- [ ] Targets `"Live"` theme only (no QSPI writes, firmware C code, or vendor binaries)
- [ ] No hardcoded personal paths, secrets, or API keys
- [ ] No heavy unnecessary dependencies added
- [ ] `pytest -v` passes (add unit tests in `tests/test_plugins.py` for new plugins)
- [ ] Compatible with the **[MIT License](../LICENSE)** (`Copyright (c) 2025-2026 Zephyr73`)
