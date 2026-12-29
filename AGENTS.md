# AGENTS.md — QK80 MK2 Live Display Platform

Machine-actionable specification for AI coding agents building, modifying, or debugging plugins or the portable native host app in this repository.

## 1. Repository Scope
- Contains **Python plugins (`plugins/<id>/`), shared Python SDK (`sdk/python/qk80_sdk/`), Python streaming SDK (`live/`), portable native Rust host (`app/`), marketplace registry builder (`scripts/build_registry.py`), and tests (`tests/`)**.
- **Do NOT add firmware C code, ARM linker scripts, vendor `.uf2`/`.bin` binaries, or Unicorn/Capstone dependencies here.**
- Companion repos:
  - `https://github.com/Zephyr73/qk80mk2-custom-firmware` — AT32F435 `"Live"` custom PLC firmware.
  - `https://github.com/Zephyr73/qk80mk2` — stock USB SDK, `PROTOCOL.md`, and complete dual-MCU `FIRMWARE.md`.
- **Plugin policy:** **All plugins MUST target the `"Live"` theme** (`IAMT` SRAM streaming, zero QSPI flash wear).
- License: **MIT License** (`Copyright (c) 2025-2026 Zephyr73`).
- Never commit personal absolute paths or secrets.

## 2. How to Add a New Python Plugin
1. Copy `templates/python-starter/` to `plugins/<id>/` (folder name must match `plugin.json` `"id"`, matching `^[a-z0-9][a-z0-9_-]{0,47}$`).
2. Edit `plugins/<id>/plugin.json` (`id`, `name`, `version`, `author`, `description`, `runtime: "python"`, `entry: "main.py"`, `class`, `default_fps`, `standby_text` ASCII `<= 62` B, `standby_timeout_s` `1..3600`, `dependencies`, `platforms`, `permissions`, `tags`, optional `config_schema`).
   - Supported `config_schema` types: `select`, `boolean`, `integer`, `number`, `string`, `secret`, `color`.
   - Keep plugin configs intentionally minimal (e.g. `music` exposes **only** `theme`: `obsidian`, `blue`, `white`, `silver`, `pink`, `tea`).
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
- USB CDC: `VID 0x514B`, `PID 0x4D02`, `115200 8N1`, fixed **64-byte zero-padded** packets.
- **Default non-blocking channel (`0xC0`/`0xC1`, requires firmware `v1.1.1-live.1.2.0+`):**
  - `0xC0` header: `[0xC0, frames(u8), 0x80, 49, cols(u8), 0...]` (`frames in 1..127`, `cols in 1..255`, `padded_len = frames * cols * 147`). Never sets Master `v1.1.1` upload-lock flag `0x2000D4A5`, so keys, `Fn+` shortcuts, theme switching, and the `7×7` dot matrix stay responsive during streaming.
  - Abort if `resp[5] == 0xEE`; read `flow = (resp[6] != 0)`. On stock Master `v1.1.1` USB CDC, `resp[6]` is **`0`** (Bulk OUT hardware NAK backpressure, no per-packet `0xC1` echo); virtual TCP/COM bridges may set `resp[6] = 1`. Only read/verify `0xC1` echoes when `flow` is true.
  - `0xC1` chunks: `[0xC1, offset_be32(4), len(1), chunk[0..len-1], 0...]` (`len <= 58`), streaming the exact `build_iamt_file()` bytes zero-padded to `padded_len`.
- **Legacy fallback channel (`0xE0`/`0xE1`/`0xE2`):** outer 20-byte header (`<4sHHIHHHH`, LE): `magic=b"IAMT"`, `version=20`, `hdr_size=20`, `total_size=20+len(inner)`, `outer_w=320`, `outer_h=173` (**NEVER `0`**), `hdr_u16`, `reserved=0`. **CRITICAL Master `v1.1.1` quirk:** first `0xE1` packet MUST contain **ONLY the 20-byte outer header** (`offset=0, len=20`), followed by `inner` starting at `offset=20` in `<= 56`-byte chunks (`offset` BE32). Verify echo when `resp[22] != 0`. Send `0xE2` on error.
- Inner 12-byte header (`<HHHHBBH`, LE): `x, y, w, h, op, seq, crc16` (CRC-16/CCITT-FALSE, poly `0x1021`, init `0xFFFF`, `"123456789" -> 0x29B1`).
- Opcodes: `0x00` raw RGB565 LE, `0x01` strict LZO1X (exact `0x11 0x00 0x00` EOF), `0x02` disconnect, `0x03` heartbeat, `0x04` standby config.
- Partial `op=0x01` rects (`w < 320`): enforce `align4(12 + len(comp)) + (w * h * 2) <= 114,688`.
- Host lifecycle: send periodic full keyframes every **`3.0 s`** (`keyframe_interval_s=3.0` / `Some(Duration::from_secs(3))`) so switching back to `Live` restores the full canvas automatically; send `op=0x03` heartbeat every `~4 s` when unchanged; **always** send `op=0x02` disconnect on exit.

## 5. Host ↔ Plugin Bridge (`qk80_sdk.bridge`)
- Capture `sys.stdout.buffer` (`O_BINARY` on Windows) and redirect `sys.stdout = sys.stderr` **before** importing plugin code.
- `stdin`: newline-delimited JSON (`init`, `config_update`, `stop`).
- `stdout`: 12-byte header `b"QK80" + msg_type(u8) + 3x0 + payload_len(u32 LE)` (`0x01` READY, `0x02` FRAME_RGB24 `165,120` B, `0x03` IDLE, `0x04` ERROR, `0x05` LOG).

## 6. Rust Portable App (`app/`)
- Pure-Rust dependencies only (must build cleanly on `x86_64-pc-windows-gnu` without MSVC Build Tools).
- Do not enable `wgpu` on `iced` (keep `tiny-skia` for minimal binary size and RAM).
- Windows: keep `#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]` on `qk80-gui` and `CREATE_NO_WINDOW` (`0x08000000`) when spawning Python/`uv` subprocesses.

## 7. Lessons Learned: What Works & What Doesn't
- **Windows CDC `DTR`/`RTS`:** Rust `serialport` defaults `DTR` and `RTS` to `false` (unlike `pyserial`), causing `os error 121` semaphore timeouts on nRF52840 CDC unless explicitly set `write_data_terminal_ready(true)` & `write_request_to_send(true)`.
- **SMTC track-switch flicker & COM errors:** Windows SMTC briefly yields empty metadata or throws transient WinRT COM errors during skips. Use a `10.0 s` grace buffer (`idle_grace_s = 10.0`), switch immediately when a new track arrives, and reset `_manager = None` on exception.
- **`scripts/package_portable.ps1` quoting & locking:** Use single-quoted `@' ... '@` here-strings (in PowerShell 7 `pwsh`, `` `uv` `` inside `@" ... "@` fails as a Unicode escape `ParserError`). Stop any running `qk80-app.exe` before packaging to avoid file-lock errors.
- **GitHub Actions pitfalls:** Ubuntu 24.04 (`ubuntu-latest`) rejects `uv pip install --system` (PEP 668) → use `uv run --no-project --with ...`. Windows (`windows-latest`) defaults to `pwsh` (not bash); do not hardcode `C:\msys64\ucrt64\bin` in CI `PATH`.
- **`iced` 0.14 styling & lifetimes:** `Theme::Dark` leaks purple/blue (`#5865F2`) and rounded corners on `toggler`/`slider`/`pick_list`/`scrollable`. Use `Theme::custom(...)` + explicit `0px`-radius style overrides + `padded_scrollable` right gutter (12 px) so scrollbars never overlap buttons. Give `.theme()` closures explicit types or a named fn.
- **Pure-Rust `zip` feature:** `zip = "2.2"` uses `features = ["deflate"]` (NOT `"deflate-flate2"`).
- **PowerShell 5.1:** Never use `&&` or `||` — use `;` and check `$LASTEXITCODE`.
- **High `pushed X` counter:** Totally harmless — frames go to volatile SRAM with zero QSPI flash wear.

## 8. Required Verification Commands
*(Shell note on Windows: PowerShell 5.1 does not support `&&` — use `;`.)*
```powershell
.venv\Scripts\python.exe -m pytest -v
.venv\Scripts\python.exe scripts/build_registry.py --check
.venv\Scripts\python.exe scripts/bump_version.py --version
cargo test --manifest-path app/Cargo.toml --workspace
```

## 9. Automated Versioning & Release Policy (AI Harness Contract)
The AI agent manages both independent release tracks automatically — **do NOT ask the user to manually create or push git tags.**

- **Always check current versions first:** `.venv\Scripts\python.exe scripts/bump_version.py --version`.
- **Track 1 — Marketplace Plugins (`plugins/<id>/`):**
  - Each plugin has its own SemVer in `plugins/<id>/plugin.json` — completely decoupled from the GUI app version so users receive new/updated plugins without updating the app.
  - When modifying an existing plugin, bump it via `.venv\Scripts\python.exe scripts/bump_version.py --plugin <id> <patch|minor|major>` (do **NOT** bump `app/Cargo.toml`).
  - For a brand-new plugin, start at `"version": "1.0.0"` with a `320x172` `preview.png`.
  - Verify with `scripts/build_registry.py --check` and `pytest -v`, then commit & push to `origin main`. `.github/workflows/publish-registry.yml` automatically packages `<id>-<version>.zip`, uploads to `registry-latest` (`--latest=false`), and updates `registry.json`.
- **Track 2 — Portable Native App & SDK (`app/`, `sdk/python/qk80_sdk/`, `live/`, `scripts/package_portable.ps1`):**
  - Source of truth: `app/Cargo.toml` (`[workspace.package] version`), mirrored in `pyproject.toml`.
  - When committing/pushing changes that ship a new GUI/CLI/SDK release:
    1. Run `.venv\Scripts\python.exe scripts/bump_version.py --app <patch|minor|major>`.
    2. Add a matching `## [v<version>] - YYYY-MM-DD` section at the top of `CHANGELOG.md` and verify with `scripts/bump_version.py --release-notes`.
    3. Verify with `pytest -v`, `scripts/build_registry.py --check`, and `cargo test --manifest-path app/Cargo.toml --workspace`.
    4. Commit and push to `origin main`. Pushing the bumped `app/Cargo.toml` automatically triggers `.github/workflows/release-app.yml`, which builds `qk80-live-v<version>-windows-x64.zip` + `SHA256SUMS.txt`, creates tag `v<version>`, and publishes the **Latest** GitHub Release with `CHANGELOG.md` notes.
- **Docs-only / CI-only / test-only commits:** do **NOT** bump `app/Cargo.toml` or plugin versions (only `ci.yml` runs).
