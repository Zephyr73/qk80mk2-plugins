# Debugging & Testing Plugins

This guide shows how to test, profile, and troubleshoot QK80 MK2 `"Live"` plugins — starting offline with **zero hardware**, then moving to live USB streaming.

---

## 1. Visual Preview (Zero Hardware)

Always render a preview PNG first and inspect layout, contrast, margins, clipping, and Unicode glyphs:

```powershell
# Render a single timestamp
.venv\Scripts\python.exe runner.py hello --preview scratch/hello.png --at 0.8
.venv\Scripts\python.exe runner.py music --preview scratch/music.png --at 0.0
```

**What to check on the 320×172 PNG:**
- **No clipped text or overlapping elements** (remember the actual LCD is tiny — prefer bold, high-contrast typography at `>= 12 px`).
- **No `□` tofu boxes** when rendering Japanese, Korean, Chinese, Cyrillic, Thai, Indic, accented Latin, or symbols.
- **Marquee animation:** render two timestamps (e.g. `--at 0.0` and `--at 3.5`) for long titles to verify full rotation and clean edge fades.
- **RGB565 banding:** very soft dark gradients may step slightly on hardware after `r>>3, g>>2, b>>3` truncation.

---

## 2. Automated Unit & Mock-Serial Protocol Tests

Run the full zero-hardware test suite:

```powershell
.venv\Scripts\python.exe -m pytest -v
```

`tests/test_plugins.py` uses an in-memory `FakeMasterSerial` to verify:
- Plugin registry and `320×172` RGB output shapes.
- Multilingual `FontChain` rendering & marquee rotation.
- Exact `IAMT` `0xE0` / `0xE1` / `0xE2` framing, including the critical header-only first `0xE1` packet and `outer_w=320, outer_h=173`.
- Dirty-rect diffing, identical-frame deduplication, `op=0x03` heartbeat, `op=0x04` standby config, and `op=0x02` disconnect.
- CRC-16/CCITT-FALSE check vector (`0x29B1`).

Copy the `FakeMasterSerial` pattern from [tests/test_plugins.py](../tests/test_plugins.py) when testing your own plugin or alternate-language framing implementation.

---

## 3. Profiling Wire Size, Dirty Rects & Latency

Pass `--verbose` to `runner.py` to log every pushed frame:

```powershell
.venv\Scripts\python.exe runner.py music --usb --smtc --verbose
```

Example output:
```text
[   0.0s] rect=(0, 0, 320, 172) op=0x01 wire=18432 B (312.4 ms)
[   0.5s] rect=(140, 38, 166, 28) op=0x01 wire= 1488 B ( 31.0 ms)
[   1.0s] rect=(140, 108, 166, 12) op=0x01 wire=  624 B ( 18.2 ms)
```

- **Full frame too slow (> 600 ms)?** Darken/simplify noisy background textures so LZO1X compresses harder.
- **Every tick pushes `(0, 0, 320, 172)`?** Something changes on the whole canvas every frame (timestamp jitter, random grain, or floating-point blur rounding). Freeze static layers and only redraw changed widgets.
- **Uncompressed (`op=0x00`) dominating small rects?** That's expected and optimal for tiny rects (`< 1 KB`) where raw is smaller than LZO1X overhead.

---

## 4. Debugging USB CDC Connections

List detected serial ports and verify VID/PID `0x514B / 0x4D02`:

```powershell
.venv\Scripts\python.exe -c "from serial.tools import list_ports; print([(p.device, hex(p.vid or 0), hex(p.pid or 0), p.description) for p in list_ports.comports()])"
```

If `list_ports` does not show `0x514b / 0x4d02`:
- Ensure the keyboard is in **wired USB mode** (not Bluetooth or 2.4 GHz).
- Use a direct USB port if a hub drops CDC packets.
- Close `cfg.qwertykeys.com` or any other serial monitor holding the COM port.
- Try specifying `--port COM4` (or `/dev/ttyACM0` on Linux, `/dev/cu.usbmodem*` on macOS).

---

## 5. Debugging Windows SMTC (`music --smtc`)

Make sure Windows WinRT packages are installed:
```powershell
uv sync --extra smtc
```

Quick diagnostic command to list all active Windows media sessions:
```powershell
.venv\Scripts\python.exe -c "import asyncio; from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as M; async def f(): m = await M.request_async(); print([(s.source_app_user_model_id, s.get_playback_info().playback_status) for s in m.get_sessions()]); asyncio.run(f())"
```

- `WindowsSmtcReader` prefers any session in `PLAYING` state over paused tabs.
- If a browser tab does not appear, confirm it is actively outputting media (some embedded players don't register with OS media controls).
- If album art is missing or `16:9`, `WindowsSmtcReader` center-crops thumbnails to square and falls back to generated horizon artwork when unavailable.

---

## 6. Optional: Testing in the Unicorn Emulator (Companion Firmware Repo)

If you want to verify how your plugin looks on the actual AT32F435 firmware **without touching hardware**, clone [`qk80mk2-custom-firmware`](https://github.com/Zephyr73/qk80mk2-custom-firmware), build `build/qk80mk2_plc_live.bin`, and stream your `LivePlugin.render()` output via `EmulatorTransport`:

```python
from emu import QK80PLCEmulator
from emu.machine import KEY_SCR_HOME
from live import EmulatorTransport, LiveCanvas
from plugins import create_plugin

emu = QK80PLCEmulator(fw_path="path/to/qk80mk2_plc_live.bin")
emu.boot()
emu.run_ms(1200, step_ms=100, insns_per_step=300_000)
for _ in range(4):
    emu.press_key(*KEY_SCR_HOME)
    emu.run_ms(400, step_ms=100, insns_per_step=300_000)

plugin = create_plugin("hello")
with plugin, LiveCanvas(EmulatorTransport(emu, pump_ms=120)) as canvas:
    canvas.push(plugin.render(0.8))
emu.save_screenshot("scratch/emu_lcd.png")
```

*(Note: `live/transport.py` includes `EmulatorTransport` only for this optional workflow; the plugins repo never imports `emu` or `unicorn` unless you explicitly construct `EmulatorTransport`.)*

---

## 7. Common Symptoms & Fixes

| Symptom | Cause & Fix |
|---|---|
| `PermissionError` / `could not open port` | `cfg.qwertykeys.com` or another app holds the COM port. Close it and retry. |
| `serial port not found` | Keyboard unplugged or in wireless mode. Switch to wired USB. |
| `IAMT header rejected (0xEE)` | Outer header `hdr[4:6] != 20` or magic is not `b"IAMT"`. |
| Keyboard hangs/resets on `0xE0`/`0xE1` | Custom client sent `outer_w=0` or `outer_h=0` (Master `udiv` by zero). Always send `320, 173`. |
| `op=0x02`/`0x03` silently ignored | Custom client merged `inner` into the first `0xE1` packet. First `0xE1` MUST be `off=0, len=20` (outer header only). |
| Screen reverts to clock every 10 s | Neither frames nor `op=0x03` heartbeats were sent within `standby_timeout_s`. |
| `op=0x01` frame silently dropped | CRC-16 mismatch, out-of-bounds rect, missing `0x11 0x00 0x00` EOF, or partial-rect staging budget exceeded. |
| Data streams OK, screen stays on `Default` | Switch keyboard to **Themes → Live** (or press the hardware theme button to reach theme 5). |
