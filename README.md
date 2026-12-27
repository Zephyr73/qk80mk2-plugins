# QK80 MK2 — Live Display Plugins

PC-side plugins, standalone streaming SDK (`live/`), and single-active-plugin CLI host (`runner.py`) for the **QK80 MK2 `"Live"` custom firmware**.

> **Prerequisite:** This repository contains **plugins only** (no firmware binaries, no C compiler, no Unicorn emulator). Flash the companion custom firmware once onto your keyboard first:
>
> **[QK80 MK2 Live Display Custom Firmware (`qk80mk2-custom-firmware`)](https://github.com/Zephyr73/qk80mk2-custom-firmware)**

Once the firmware is installed, switch the keyboard to **Themes → Live** (or cycle with the hardware theme button), close `cfg.qwertykeys.com`, and stream any plugin over USB CDC with **zero flash wear** — just like an AIO cooler screen.

---

## Included Plugins

| Plugin | Default FPS | Description |
|---|---:|---|
| `hello` | `4.0` | Minimal starter clock with animated pulse bar ([plugins/hello_live.py](plugins/hello_live.py)) |
| `music` | `4.0` | Now-playing card with 108×108 album art, glowing dotted progress bar, multilingual TTF/TTC `FontChain`, MP3-style carousel marquee, and live Windows SMTC support (`--smtc`) ([plugins/music_player.py](plugins/music_player.py)) |

### Planned / Community Plugin Ideas
The host model displays **one live feed at a time** — ideal for wrapping with a desktop GUI app (PySide6, Qt, Electron, Tauri, etc.):
- Steam now-playing game & playtime
- Live weather card
- Windows per-app volume mixer / VU meter
- Stock / crypto ticker
- Tamagotchi virtual pet
- PC CPU/GPU/RAM telemetry

---

## Quick Start

### 1. Prerequisites
- Python **3.11+** and [uv](https://docs.astral.sh/uv/) (recommended) or `pip`
- QK80 MK2 flashed with [`qk80mk2-custom-firmware`](https://github.com/Zephyr73/qk80mk2-custom-firmware) and set to **Themes → Live**
- Wired USB connection (`VID 0x514B / PID 0x4D02`) with `cfg.qwertykeys.com` closed

### 2. Install
```powershell
git clone https://github.com/Zephyr73/qk80mk2-plugins.git
cd qk80mk2-plugins
uv sync --extra all
```
*(Or with plain `pip`: `python -m venv .venv` and `.venv\Scripts\pip install -e ".[all]"`. On macOS/Linux, omit Windows SMTC deps with `uv sync --extra dev`.)*

### 3. Run a Plugin
```powershell
# List registered plugins
.venv\Scripts\python.exe runner.py --list

# Render an offline preview PNG (no keyboard required)
.venv\Scripts\python.exe runner.py hello --preview scratch/hello.png
.venv\Scripts\python.exe runner.py music --preview scratch/music.png --at 0.0

# Stream live to the keyboard over USB CDC
.venv\Scripts\python.exe runner.py hello --usb --seconds 15
.venv\Scripts\python.exe runner.py music --usb --smtc --verbose
```

---

## Build a Plugin in 3 Steps

1. **Create `plugins/my_plugin.py`** subclassing `LivePlugin` from [plugins/base.py](plugins/base.py):
   ```python
   from PIL import Image, ImageDraw
   from live import LCD_HEIGHT, LCD_WIDTH
   from plugins.base import LivePlugin


   class MyPlugin(LivePlugin):
       name = "my_plugin"
       description = "Short one-line description"
       default_fps = 2.0
       standby_text = "MyPlugin paused"

       def render(self, elapsed_s: float) -> Image.Image | None:
           img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), (10, 11, 13))
           ImageDraw.Draw(img).text((24, 72), f"t = {elapsed_s:.1f}s", fill=(255, 255, 255))
           return img
   ```
   Return `None` whenever there is no active data — `runner.py` automatically sends `op=0x04` standby text + `op=0x02` disconnect so the keyboard shows its pure-black big-clock screensaver.

2. **Register it** in [plugins/__init__.py](plugins/__init__.py) (`PLUGINS["my_plugin"] = MyPlugin`).

3. **Preview & test** with zero hardware risk:
   ```powershell
   .venv\Scripts\python.exe runner.py my_plugin --preview scratch/my_plugin.png
   .venv\Scripts\python.exe -m pytest -v
   ```

---

## Documentation & AI Agent Guides

- **[docs/PLUGIN_GUIDE.md](docs/PLUGIN_GUIDE.md)** — Full Python `LivePlugin` + `LiveCanvas` SDK reference, 320×172 UI/font/marquee best practices, and the complete **language-agnostic `IAMT` wire protocol spec** (Rust, C#, TypeScript, Go, C++).
- **[docs/DEBUGGING.md](docs/DEBUGGING.md)** — Offline previews, wire-size profiling, mock-serial testing, USB CDC & Windows SMTC troubleshooting, and optional Unicorn emulator testing.
- **AI coding agent instructions** (for vibe-coding new plugins cleanly in any harness):
  - [AGENTS.md](AGENTS.md) — Universal spec (Antigravity, Codex, Cursor, Windsurf, Amp, Jules, etc.)
  - [CLAUDE.md](CLAUDE.md) — Claude Code entrypoint
  - [.github/copilot-instructions.md](.github/copilot-instructions.md) — GitHub Copilot entrypoint

---

## Repository Layout

```text
live/              Standalone streaming SDK (LiveCanvas, LZO1X, IAMT framing, CDCTransport)
plugins/
  base.py          LivePlugin abstract base class & lifecycle contract
  hello_live.py    Minimal starter clock plugin
  music_player.py  Now-playing card w/ album art, FontChain, marquee & Windows SMTC
  __init__.py      Plugin registry (PLUGINS dict + create_plugin)
runner.py          Single-active-plugin CLI host (foundation for a future desktop GUI)
tests/             Zero-hardware unit & mock-serial protocol tests
docs/              PLUGIN_GUIDE.md and DEBUGGING.md
```

---

## License & Attribution

Licensed under the **[PolyForm Noncommercial License 1.0.0](LICENSE)**.

- Free to use, fork, modify, and redistribute for **noncommercial purposes** (personal projects, hobby use, research, education, open-source tools).
- Keep attribution (`Required Notice: Copyright (c) 2025-2026 Zephyr73`) and a copy/link of the license with any distributed copy or derivative.
- Commercial / for-profit use requires separate permission from the author.

Official QK80 MK2 stock firmware binaries are not included in this repository and remain the property of Qwertykeys.
