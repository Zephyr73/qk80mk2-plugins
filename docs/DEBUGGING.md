# Debugging & Testing

How to test, profile, and troubleshoot QK80 MK2 `"Live"` plugins and the portable native app (`qk80` / `qk80-app`).

---

## 1. Visual Previews (Zero Hardware)

```powershell
# Using the Python dev runner
.venv\Scripts\python.exe runner.py hello --preview scratch/hello.png --at 0.8
.venv\Scripts\python.exe runner.py music --demo --preview scratch/music_obsidian.png --at 0.0
.venv\Scripts\python.exe runner.py music --demo --preview scratch/music_blue.png --set theme=blue --at 0.0

# Using the native Rust CLI (identical output via qk80_sdk.bridge)
app\target\release\qk80.exe preview music --set theme=white --out scratch/cli_music.png
```

Check the `320×172` PNG for:
- No clipped text or overlapping elements.
- No `□` tofu boxes on Japanese, Korean, Chinese, Cyrillic, Thai, Indic, accented Latin, or symbols.
- Clean marquee rotation across two timestamps (e.g. `--at 0.0` and `--at 3.5`).
- Minimal RGB565 banding on dark gradients.

---

## 2. Automated Tests

```powershell
# Python unit, config_schema, theme, bridge subprocess, and mock-serial tests
.venv\Scripts\python.exe -m pytest -v

# Validate all plugin folders, manifests, and 320x172 preview.png files
.venv\Scripts\python.exe scripts/build_registry.py --check

# Rust core unit tests (CRC-16, strict LZO1X roundtrip, IAMT framing, dirty-rect, zip-slip, config)
cargo test --manifest-path app/Cargo.toml --workspace
```

---

## 3. Profiling Wire Size & Latency

```powershell
# Python runner
.venv\Scripts\python.exe runner.py music --usb --smtc --verbose

# Native Rust CLI
app\target\release\qk80.exe run music --verbose
```

- **Full frame too slow (> 600 ms)?** Darken/simplify noisy textures so LZO1X compresses harder.
- **Every tick pushes `(0, 0, 320, 172)`?** Freeze static layers so only changing widgets diff.
- **Uncompressed (`op=0x00`) on tiny rects (< 1 KB)?** Expected and optimal.

---

## 4. Debugging USB CDC Connections

```powershell
# Using qk80 CLI
app\target\release\qk80.exe ports

# Or Python
.venv\Scripts\python.exe -c "from serial.tools import list_ports; print([(p.device, hex(p.vid or 0), hex(p.pid or 0), p.description) for p in list_ports.comports()])"
```

If `0x514B / 0x4D02` is missing:
- Switch the keyboard to **wired USB mode** (not Bluetooth / 2.4 GHz).
- Close `cfg.qwertykeys.com` or any serial monitor holding the COM port.
- Use a direct USB port instead of an unpowered hub.
- Pass `--port COM4` (Windows), `/dev/ttyACM0` (Linux), or `/dev/cu.usbmodem*` (macOS).

---

## 5. Debugging Windows SMTC (`music`)

Ensure WinRT dependencies are installed:
```powershell
uv sync --extra smtc
```
Inspect active Windows media sessions:
```powershell
.venv\Scripts\python.exe -c "import asyncio; from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as M; async def f(): m = await M.request_async(); print([(s.source_app_user_model_id, s.get_playback_info().playback_status) for s in m.get_sessions()]); asyncio.run(f())"
```
- `MusicPlayerPlugin` prefers any session in `PLAYING` state over paused tabs.
- Uses a **10-second idle grace buffer** (`idle_grace_s = 10.0`) so transient empty metadata during track skips does not flash the firmware screensaver; new tracks render immediately, and true stops switch cleanly to the big-clock screensaver after 10 s.
- Transient WinRT/COM exceptions reset `self._smtc_reader._manager = None` so recovery happens automatically on the next poll.

---

## 6. Debugging the `qk80_sdk.bridge` Subprocess

- Any `print()` output inside a plugin is automatically redirected to `stderr` so it shows up in `qk80-app` → **Settings → Service Logs** (or `[plugin] ...` in `qk80 run`) without corrupting binary frames.
- Test a plugin through the exact same bridge used by the native app:
  ```powershell
  app\target\release\qk80.exe preview ./plugins/my-plugin --out scratch/test.png
  ```

---

## 7. Optional: Testing in the Unicorn Emulator

Clone [`qk80mk2-custom-firmware`](https://github.com/Zephyr73/qk80mk2-custom-firmware), build `build/qk80mk2_plc_live.bin`, and pass `EmulatorTransport(emu)` to `LiveCanvas` from `live/`. The plugins repo never imports `emu` or `unicorn` directly.

---

## 8. Common Symptoms & Fixes

| Symptom | Cause & Fix |
|---|---|
| `PermissionError` / port busy | `cfg.qwertykeys.com` or another instance holds the COM port. Close it. |
| `serial port not found` | Switch keyboard to wired USB mode. |
| Windows `os error 121` (semaphore timeout) | Custom Rust/native serial clients must explicitly assert `DTR = true` and `RTS = true` (the Rust `serialport` crate defaults both to `false`). Handled in `qk80-core/src/transport.rs`. |
| `package_portable.ps1` fails copying `qk80-app.exe` | Stop any running tray daemon (`qk80.exe service stop` or `Stop-Process -Name qk80-app -Force`) before repackaging. |
| High `pushed X` counter in status bar | Normal and **100% safe for hardware** — frames stream strictly to volatile AT32F435 SRAM with zero QSPI NAND flash wear. |
| `IAMT header rejected (0xEE)` | Outer header `version != 20` or magic is not `b"IAMT"`. |
| Keyboard resets on `0xE0`/`0xE1` | Custom client sent `outer_w=0` or `outer_h=0`. Always send `320, 173`. |
| `op=0x02`/`0x03` ignored | Custom client merged `inner` into first `0xE1`. First `0xE1` MUST be `off=0, len=20`. |
| Screen reverts to clock every 10 s | Neither frames nor `op=0x03` heartbeats sent within `standby_timeout_s`. |
| Data streams OK, screen stays on `Default` | Switch keyboard to **Themes → Live**. |
