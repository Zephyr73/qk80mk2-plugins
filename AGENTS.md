# AGENTS.md — QK80 MK2 Live Display Plugins

Machine-actionable specification for AI coding agents building, modifying, or debugging plugins in this repository.

## 1. Repository Scope
- **This repository is plugins & PC host only** (`live/`, `plugins/`, `runner.py`, `tests/`).
- **Do NOT add firmware C code, ARM linker scripts, vendor `.uf2`/`.bin` binaries, or Unicorn/Capstone dependencies here.**
- Companion firmware repo: `https://github.com/Zephyr73/qk80mk2-custom-firmware`.
- Runtime dependencies are strictly minimal: `pillow` + `pyserial` (optional Windows `winrt-*` for SMTC, `pytest` for dev).
- License: **PolyForm Noncommercial License 1.0.0** (`Required Notice: Copyright (c) 2025-2026 Zephyr73`).
- Never commit personal absolute paths or secrets.

## 2. How to Add a New Python Plugin
1. Create `plugins/<name>.py` defining a subclass of `LivePlugin` from `plugins/base.py`:
   - Set class attributes:
     - `name: str` (unique lowercase key)
     - `description: str` (one-line summary)
     - `default_fps: float` (`0.5–1.0` dashboards, `4.0–8.0` marquee/bars, `<= 15.0` sprites)
     - `standby_text: str` (ASCII, `<= 62` bytes)
     - `standby_timeout_s: int = 10` (`1..3600`)
   - Implement `render(self, elapsed_s: float) -> Image.Image | None`:
     - Must return a `320x172` `"RGB"` `PIL.Image.Image`, **or `None`** when idle so the host shows the screensaver clock.
     - Keep static background regions pixel-identical between frames so `LiveCanvas` sends tiny dirty rects.
     - Do **not** block on slow network calls on every frame — poll on a background thread or rate-limit with `time.monotonic()`.
   - Override `on_start()` / `on_stop()` for external resources (sockets, audio/SMTC readers, threads).
   - Override `standby_message()` if the idle text changes dynamically.
2. Register the class in `plugins/__init__.py` inside `PLUGINS`.
3. Add a unit test in `tests/test_plugins.py` asserting:
   - Registry lookup and instantiation via `create_plugin("<name>")`.
   - `render()` output is `(320, 172)` `"RGB"` (or `None` when idle).
   - Dynamic/text edge cases (long strings, non-Latin characters, zero/missing data) do not crash.

## 3. UI & Multilingual Conventions
- Target display: **`320x172` RGB565 LE** (dark backgrounds like `#0A0B0D` or `#000000` compress best with LZO1X).
- **Any user-supplied text** (song titles, game names, headlines, usernames) MUST use a font fallback chain with TTF/TTC `cmap` lookup (reuse the `FontChain` + `_read_ttf_cmap` pattern in `plugins/music_player.py`) so Japanese, Korean, Chinese, Cyrillic, Thai, Indic, Vietnamese, and symbols never render as `□` tofu boxes.
- **Long single-line text** should use a cached MP3-player carousel marquee with dwell-and-loop and soft edge fades (see `MusicPlayerPlugin._draw_marquee_text`).
- **Keep `live/` clean:** reuse `LiveCanvas`, `CDCTransport`, `LCD_WIDTH`, `LCD_HEIGHT`.

## 4. Non-Negotiable `IAMT` Wire Protocol Invariants
*(Follow these verbatim if writing a non-Python client in Rust, C#, TypeScript, Go, or C++ — full spec in `docs/PLUGIN_GUIDE.md`.)*
- USB CDC: `VID 0x514B`, `PID 0x4D02`, `115200 8N1`, fixed **64-byte zero-padded** packets (`0xE0` info, `0xE1` buffer, `0xE2` cancel).
- Outer 20-byte header (`<4sHHIHHHH`, little-endian):
  - `magic = b"IAMT"`
  - `version_hdr = 20` (Master rejects with `0xEE` if `!= 20`)
  - `hdr_size = 20`
  - `total_size = 20 + len(inner)`
  - `outer_w = 320`, `outer_h = 173` (**NEVER `0`** — Master `v1.1.1` divides by `outer_w * outer_h * 2`)
  - `hdr_u16 = len(compressed)` for `op=0x01`, `len(payload)` for `op=0x04`, else `0`
  - `reserved = 0`
- **CRITICAL Master `v1.1.1` quirk:** the **first `0xE1` packet MUST contain ONLY the 20-byte outer header** (`offset = 0`, `len = 20`), followed by `inner` bytes starting at `offset = 20` in `<= 56`-byte chunks (`offset` encoded as **big-endian** `uint32`). Verify echo when `resp[22] != 0`. Send `0xE2` on abort/error.
- Inner 12-byte header (`<HHHHBBH`, little-endian): `x, y, w, h, op, seq, crc16` where `crc16` is CRC-16/CCITT-FALSE (poly `0x1021`, init `0xFFFF`, `"123456789" -> 0x29B1`) over bytes `[0..9] + payload`.
- Opcodes: `0x00` raw RGB565 LE (`w*h*2` B), `0x01` strict LZO1X (exact `0x11 0x00 0x00` EOF, exact `w*h*2` output), `0x02` disconnect, `0x03` heartbeat, `0x04` standby config (`u16_le timeout_s` `1..3600` + ASCII `<= 62` B).
- Staging buffer is `114,688 B`: always enforce `12 + len(payload) <= 114,688`, and for partial `op=0x01` rects (`w < 320`) enforce `align4(12 + len(comp)) + (w * h * 2) <= 114,688`.
- Host lifecycle: send `op=0x03` heartbeat every `~4 s` when nothing changed; **always** send `op=0x02` disconnect on exit.

## 5. Required Verification Commands
*(Shell note on Windows: PowerShell 5.1 does not support `&&` — use `;`.)*
```powershell
.venv\Scripts\python.exe -m pytest -v
.venv\Scripts\python.exe runner.py --list
.venv\Scripts\python.exe runner.py <plugin_name> --preview scratch/<plugin_name>.png
```
Before finishing a new plugin:
1. Run `pytest -v` and confirm all tests pass.
2. Render a `--preview` PNG into `scratch/` and visually inspect it (layout, clipping, contrast, Unicode glyphs).
3. If USB hardware is connected, test with `runner.py <plugin_name> --usb --seconds 10 --verbose`.
