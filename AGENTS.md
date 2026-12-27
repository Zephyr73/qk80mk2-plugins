# AGENTS.md — QK80 MK2 Live Display Platform

Machine-actionable specification for AI coding agents building, modifying, or debugging plugins or the portable native host app in this repository.

## 1. Repository Scope
- Contains **Python plugins (`plugins/<id>/`), shared Python SDK (`sdk/python/qk80_sdk/`), Python streaming SDK (`live/`), portable native Rust host (`app/`), marketplace registry builder (`scripts/build_registry.py`), and tests (`tests/`)**.
- **Do NOT add firmware C code, ARM linker scripts, vendor `.uf2`/`.bin` binaries, or Unicorn/Capstone dependencies here.**
- Companion firmware repo: `https://github.com/Zephyr73/qk80mk2-custom-firmware`.
- License: **PolyForm Noncommercial License 1.0.0** (`Required Notice: Copyright (c) 2025-2026 Zephyr73`).
- Never commit personal absolute paths or secrets.

## 2. How to Add a New Python Plugin
1. Copy `templates/python-starter/` to `plugins/<id>/` (folder name must match `plugin.json` `"id"`, matching `^[a-z0-9][a-z0-9_-]{0,47}$`).
2. Edit `plugins/<id>/plugin.json` (`id`, `name`, `version`, `author`, `description`, `runtime: "python"`, `entry: "main.py"`, `class`, `default_fps`, `standby_text` ASCII `<= 62` B, `standby_timeout_s` `1..3600`, `dependencies`, `platforms`, `permissions`, `tags`, optional `config_schema`).
   - Supported `config_schema` types: `select`, `boolean`, `integer`, `number`, `string`, `secret`, `color`.
   - Keep plugin configs intentionally minimal (e.g. `music` exposes **only** `theme`).
3. Edit `plugins/<id>/main.py` subclassing `LivePlugin` from `qk80_sdk`:
   - `on_config_change(config)` — applied before `on_start()` and live when updated via GUI/CLI.
   - `render(elapsed_s)` — return `320x172` `"RGB"` `PIL.Image` or `None` when idle.
   - `render_preview(elapsed_s)` — return a deterministic offline `320x172` frame (no internet/OS state required).
   - Never block `render()` on slow network I/O.
4. Generate `plugins/<id>/preview.png` (exact `320x172` RGB/RGBA).
5. `plugins/__init__.py` and `scripts/build_registry.py` discover folders automatically — **do NOT hand-edit `registry.json`**.
6. Add unit tests in `tests/test_plugins.py`.

## 3. UI & Multilingual Conventions
- Target display: **`320x172` RGB565 LE** (dark backgrounds like `#0A0B0D` compress best with LZO1X).
- Use `FontChain` + `MarqueeRenderer` from `qk80_sdk` for any user-supplied text so CJK, Cyrillic, Thai, Indic, Vietnamese, and symbols never render as `□` tofu boxes.
- Keep static background regions pixel-identical between frames for tiny dirty-rect updates.

## 4. Non-Negotiable `IAMT` Wire Protocol Invariants (Python `live/` & Rust `qk80-core`)
- USB CDC: `VID 0x514B`, `PID 0x4D02`, `115200 8N1`, fixed **64-byte zero-padded** packets (`0xE0` info, `0xE1` buffer, `0xE2` cancel).
- Outer 20-byte header (`<4sHHIHHHH`, LE): `magic=b"IAMT"`, `version=20`, `hdr_size=20`, `total_size=20+len(inner)`, `outer_w=320`, `outer_h=173` (**NEVER `0`**), `hdr_u16`, `reserved=0`.
- **CRITICAL Master `v1.1.1` quirk:** first `0xE1` packet MUST contain **ONLY the 20-byte outer header** (`offset=0, len=20`), followed by `inner` starting at `offset=20` in `<= 56`-byte chunks (`offset` encoded BE32). Verify echo when `resp[22] != 0`. Send `0xE2` on error.
- Inner 12-byte header (`<HHHHBBH`, LE): `x, y, w, h, op, seq, crc16` (CRC-16/CCITT-FALSE, poly `0x1021`, init `0xFFFF`, `"123456789" -> 0x29B1`).
- Opcodes: `0x00` raw RGB565 LE, `0x01` strict LZO1X (exact `0x11 0x00 0x00` EOF), `0x02` disconnect, `0x03` heartbeat, `0x04` standby config.
- Partial `op=0x01` rects (`w < 320`): enforce `align4(12 + len(comp)) + (w * h * 2) <= 114,688`.
- Host lifecycle: send `op=0x03` heartbeat every `~4 s` when unchanged; **always** send `op=0x02` disconnect on exit.

## 5. Host ↔ Plugin Bridge (`qk80_sdk.bridge`)
- Capture `sys.stdout.buffer` (`O_BINARY` on Windows) and redirect `sys.stdout = sys.stderr` **before** importing plugin code.
- `stdin`: newline-delimited JSON (`init`, `config_update`, `stop`).
- `stdout`: 12-byte header `b"QK80" + msg_type(u8) + 3x0 + payload_len(u32 LE)` (`0x01` READY, `0x02` FRAME_RGB24 `165,120` B, `0x03` IDLE, `0x04` ERROR, `0x05` LOG).

## 6. Rust Portable App (`app/`)
- Pure-Rust dependencies only (must build cleanly on `x86_64-pc-windows-gnu` without MSVC Build Tools).
- Do not enable `wgpu` on `iced` (keep `tiny-skia` for minimal binary size and RAM).
- Windows: keep `#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]` on `qk80-gui` and `CREATE_NO_WINDOW` (`0x08000000`) when spawning Python/`uv` subprocesses.

## 7. Required Verification Commands
*(Shell note on Windows: PowerShell 5.1 does not support `&&` — use `;`.)*
```powershell
.venv\Scripts\python.exe -m pytest -v
.venv\Scripts\python.exe scripts/build_registry.py --check
cargo test --manifest-path app/Cargo.toml --workspace
```
