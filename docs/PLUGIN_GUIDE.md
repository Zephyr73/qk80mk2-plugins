# Plugin Developer Guide (`LivePlugin` SDK & `IAMT` Protocol)

This guide covers everything you need to build, style, and optimize plugins for the **QK80 MK2 `"Live"` theme** — both in **Python** (using `plugins/base.py` and `live/`) and in **any other language** (Rust, C#, TypeScript/Electron/Tauri, Go, C++) via the raw `IAMT` USB CDC protocol.

> Companion firmware repository: **[qk80mk2-custom-firmware](https://github.com/Zephyr73/qk80mk2-custom-firmware)**

---

## 1. Architecture & Single-Active-Plugin Model

```
┌──────────────────────────────────┐       USB CDC (VID 0x514B, PID 0x4D02)
│  Host App (runner.py / your GUI) │       115200 8N1 nominal · 64 B packets
│  • Activates ONE plugin at a time│ ───────────────────────────────────────►
│  • Calls plugin.render(elapsed)  │          0xE0 / 0xE1 / 0xE2 ("IAMT")
│  • Dirty-rect diff + LZO1X       │
└──────────────────────────────────┘
                                            ┌──────────────────────────────┐
                                            │ Master nRF52840 (100% stock) │
                                            └──────────────┬───────────────┘
                                                           │ 921,600 baud UART
                                                           ▼
                                            ┌──────────────────────────────┐
                                            │ PLC AT32F435 ("Live" theme)  │
                                            │ • Validates CRC-16 + bounds  │
                                            │ • Strictly validates LZO1X   │
                                            │ • Blits straight to SRAM     │
                                            │ • 0 QSPI NAND wear           │
                                            └──────────────────────────────┘
```

- **Firmware role:** safe 320×172 RGB565 SRAM framebuffer receiver + pure-black big-clock screensaver when idle.
- **Plugin role:** compose a 320×172 RGB image representing live PC data (music, Steam, weather, volume mixer, stocks, Tamagotchi, telemetry).
- **Host role:** run **one active plugin** at a time, push changed pixels, send `op=0x03` heartbeats every ~4 s when unchanged, switch to screensaver clock when `render()` returns `None`, and always send `op=0x02` disconnect on exit.

---

## 2. Building Python Plugins (`plugins/base.py`)

### The `LivePlugin` Contract

Every plugin subclasses `LivePlugin` from [plugins/base.py](../plugins/base.py) and is registered in [plugins/__init__.py](../plugins/__init__.py):

| Attribute / Method | Default | Purpose |
|---|---|---|
| `name: str` | `""` | Short lowercase CLI/registry key (e.g. `"music"`, `"weather"`). |
| `description: str` | `""` | One-line summary printed by `runner.py --list`. |
| `default_fps: float` | `2.0` | Target polling/render cadence. |
| `standby_text: str` | `"Live paused"` | ASCII message (≤ 62 B) shown under the idle clock. |
| `standby_timeout_s: int` | `10` | Firmware idle timeout in seconds (`1..3600`). |
| `on_start() -> None` | no-op | Initialize sockets, HTTP sessions, audio/SMTC readers, caches. |
| `render(elapsed_s: float) -> Image \| None` | *(abstract)* | Return a **320×172 `RGB`** PIL `Image`, or `None` to show standby clock. |
| `standby_message() -> str` | `self.standby_text` | Override for dynamic idle text (e.g. `"Paused: Spotify"`). |
| `on_stop() -> None` | no-op | Close handles, event loops, background threads cleanly. |

### Streaming SDK Reference (`live/`)

Runtime dependencies: **`Pillow`** and **`pyserial`** only. You can also copy the `live/` folder directly into a standalone GUI app (PySide6, Qt, wxPython, Tkinter, etc.).

| Symbol | Purpose |
|---|---|
| `CDCTransport(port=None, *, ser=None, baud=115200, timeout=2.0)` | Auto-discovers `VID 0x514B / PID 0x4D02` (or pass `port="COM4"` / `"/dev/ttyACM0"`). |
| `LiveCanvas(transport, *, auto_disconnect=True, prefer_lzo=True)` | Context-managed 320×172 streamer with dirty-rect diffing, dedup, and raw/LZO1X selection. |
| `canvas.push(img, *, force_full=False) -> dict \| None` | Converts PIL `Image` to RGB565 LE and pushes only changed pixels. Returns `None` if identical. |
| `canvas.heartbeat() -> None` | Sends `op=0x03` to reset the firmware idle timeout without redrawing. |
| `canvas.set_standby(text, timeout_s=10) -> None` | Sends `op=0x04` to set the ASCII standby status text (≤ 62 B) and timeout (`1..3600` s). |
| `canvas.disconnect() -> None` | Sends `op=0x02` to immediately show the pure-black big-clock screensaver. |
| `canvas.stats` | `StreamStats` (`frames_pushed`, `frames_skipped`, `lzo_frames`, `raw_frames`, `heartbeats`, `standby_updates`, `disconnects`, `raw_rect_bytes_total`, `wire_bytes_total`). |
| `lzo1x_compress(data: bytes) -> bytes` | Pure-Python LZO1X encoder guaranteed accepted by PLC `lzo1x_validate()`. |
| `crc16_ccitt_false(data: bytes) -> int` | CRC-16/CCITT-FALSE (poly `0x1021`, init `0xFFFF`). |

### Recommended Plugin Loop (for custom hosts / GUIs)
```python
import time
from live import CDCTransport, LiveCanvas

with plugin:
    with CDCTransport() as transport:
        with LiveCanvas(transport) as canvas:
            canvas.set_standby(plugin.standby_message(), timeout_s=plugin.standby_timeout_s)
            t0 = time.monotonic()
            last_hb = 0.0
            while running:
                img = plugin.render(time.monotonic() - t0)
                if img is None:
                    canvas.disconnect()
                    time.sleep(0.5)
                    continue
                info = canvas.push(img)
                now = time.monotonic()
                if info is not None:
                    last_hb = now
                elif now - last_hb >= 4.0:
                    canvas.heartbeat()
                    last_hb = now
                time.sleep(1.0 / plugin.default_fps)
```

---

## 3. UI Design, Performance & Multilingual Best Practices

### Measured Hardware Latency (`COM4`, QK80 MK2)

| Update Type | Typical Wire Size | Latency |
|---|---:|---:|
| Full 320×172 frame w/ dark bg + album art (`op=0x01`) | ~9–24 KB | **~220–560 ms** |
| Marquee scrolling title strip (`166×28`, `op=0x01`) | ~1.5 KB | **~31 ms** |
| Progress bar / clock digit dirty rect (`op=0x00`/`0x01`) | ~60–700 B | **~15–32 ms** |

### Practical Rules for Great Plugins
1. **Use dark backgrounds (`#0A0B0D` or `#000000`)** — matches keyboard bezels and compresses to **~2–8%** with LZO1X.
2. **Keep unchanged regions pixel-identical** — avoid random noise or subtle per-frame background gradients so `LiveCanvas` diffs only the tiny changing strip (progress bar, text marquee, clock digits).
3. **Choose realistic FPS budgets:**
   - **0.5–1 FPS:** weather, stocks, Steam playtime, slow system stats.
   - **4–8 FPS:** marquee scrolling text, live song progress bars.
   - **10–15 FPS max:** small animated sprites (Tamagotchi, VU meters). Keep Master MCU typing latency snappy.
4. **Always handle multilingual text cleanly.** PIL draws with a single font file by default, turning Japanese/Korean/Chinese/Thai/Indic/symbol characters into `□` tofu boxes. Follow the `FontChain` + `_read_ttf_cmap()` pattern in [plugins/music_player.py](../plugins/music_player.py) to select the right glyph per codepoint automatically!
5. **Cache expensive renders.** For scrolling text (MP3-player carousel marquee), render the full-width text ribbon once per track/label change and slice/wrap-paste each frame with subtle left/right fades into `BG_COLOR`.
6. **Return `None` when idle** (no music playing, game closed, API offline) so the user sees the clean big-clock screensaver rather than a stale card.
7. **Always send heartbeats (~4 s) when static** and **`op=0x02` disconnect on exit**.
8. **Respect RGB565 quantization** — very subtle 1–2 unit dark gray gradients can band after RGB888 → RGB565 truncation (`r>>3, g>>2, b>>3`). Test your actual preview PNG!
9. **Never block the render thread on slow network I/O.** Fetch HTTP/API data on a background thread (or rate-limit polling inside `render()` with a monotonic timestamp) so frame pacing and heartbeats stay responsive.

---

## 4. Language-Agnostic `IAMT` Wire Protocol Specification

Use this specification to build a native client or plugin host in **Rust, C#, TypeScript/Electron/Tauri, Go, or C++**.

### 4.1 USB Device & Serial Envelope
- **VID:** `0x514B` (`QK`)
- **PID:** `0x4D02` (QK80 MK2)
- **Interface:** USB CDC-ACM serial port (wired USB only; close `cfg.qwertykeys.com` first)
- **Line settings:** `115200` baud, `8N1`
- **Packet size:** **64 bytes** fixed (always zero-padded to 64 bytes)
- **USB CDC commands:**
  - `0xE0`: `TAB_FILE_SET_INFO` — `[0xE0, outer_hdr[0..19], 0...]`
  - `0xE1`: `TAB_FILE_SET_BUFFER` — `[0xE1, offset_be32(4), len(1), chunk[0..len-1], 0...]` (`len <= 56`)
  - `0xE2`: `TAB_FILE_SET_CANCEL` — `[0xE2, 0...]` (send on any error or interruption)

### 4.2 Outer 20-Byte `IAMT` Header (Little-Endian)

All fields in this 20-byte header are **little-endian**. *(The `0xE1` USB envelope `offset` is **big-endian** `uint32`.)*

| Offset | Size | Field | Required Value | Notes |
|---:|---:|---|---|---|
| `0` | 4 | `magic` | `b"IAMT"` (`49 41 4D 54`) | Master maps `IAMT` → internal type `0x80` (bypasses QSPI). |
| `4` | 2 | `version_hdr` | `20` (`0x0014`) | **Master rejects (`0xEE`) if `!= 20`.** |
| `6` | 2 | `hdr_size` | `20` (`0x0014`) | Keep `20` so Master skips UART `0x51` and forwards via `0x52`. |
| `8` | 4 | `total_size` | `20 + len(inner)` | Total byte length of outer header + inner packet. |
| `12` | 2 | `outer_w` | `320` | **Must NEVER be `0`!** Master executes hardware `udiv` by `outer_w * outer_h * 2`. |
| `14` | 2 | `outer_h` | `173` | **Must NEVER be `0`!** `320 * 173 * 2 = 110,720 B` keeps `frame_idx == 0`. |
| `16` | 2 | `hdr_u16` | `comp_len` (`0x01`), `pay_len` (`0x04`), else `0` | Forwarded verbatim into UART `0x50` `pkt[4..5]`. |
| `18` | 2 | `reserved` | `0` | Must be `0` (`hdr_end = hdr[6:8] - 2*hdr[18:20] == 20`). |

### 4.3 Transfer Sequence & Critical Master `v1.1.1` Quirk

1. Send `0xE0` containing the 20-byte outer header.
2. Read the 64-byte response: abort if `resp[21] == 0xEE`; set `flow = (resp[22] != 0)`.
3. **CRITICAL:** Send the **first `0xE1` packet** with **only the 20-byte outer header** (`offset = 0`, `len = 20`, `chunk = outer_hdr`).
   - Master `v1.1.1` (`0x0002C9BE..0x0002C9DE`) strips the 20-byte header from the initial chunk. Isolating it ensures tiny 12-byte control packets (`op=0x02`/`0x03`) commit reliably.
4. If `flow` is true, read 64-byte response and verify echo: `resp[0] == 0xE1` and `resp[1..6+len] == sent[1..6+len]`.
5. Send `inner` bytes starting at `offset = 20` in chunks of **≤ 56 bytes** (`be32(offset) + u8(len) + chunk`). Verify each echo if `flow` is true.
6. On any error or interrupt, send `0xE2` (`cancel`).

### 4.4 Inner 12-Byte Header (Little-Endian)

```text
offset  size  type   field   description
0       2     u16    x       Left pixel coordinate (0..319)
2       2     u16    y       Top pixel coordinate (0..171)
4       2     u16    w       Rect width (1..320; x + w <= 320 for ops 0x00/0x01)
6       2     u16    h       Rect height (1..172; y + h <= 172 for ops 0x00/0x01)
8       1     u8     op      Opcode (0x00..0x04; 0x05..0xFF dropped)
9       1     u8     seq     Rolling sequence counter (0..255)
10      2     u16    crc16   CRC-16/CCITT-FALSE over bytes [0..9] + payload
12      ...   bytes  payload Opcode payload
```

**CRC-16/CCITT-FALSE:** poly `0x1021`, init `0xFFFF`, refin/refout `false`, xorout `0x0000`, check vector `crc16("123456789") == 0x29B1`.

### 4.5 Opcodes

| Opcode | Name | `hdr_u16` | Payload | Firmware Behavior |
|---|---|---|---|---|
| `0x00` | `RAW` | `0` | `w * h * 2` B RGB565 LE | Blits rect directly to SRAM canvas and redraws. |
| `0x01` | `LZO1X` | `len(comp)` | Strict LZO1X → exact `w * h * 2` B | Verified by `lzo1x_validate()` before decompression. |
| `0x02` | `DISCONNECT` | `0` | *(empty)* | Immediately returns screen to pure-black big-clock screensaver. |
| `0x03` | `HEARTBEAT` | `0` | *(empty)* | Resets idle timeout without redrawing. |
| `0x04` | `STANDBY_CFG` | `len(payload)` (`2..64`) | `u16_le timeout_s` (`1..3600`) + ASCII (≤ 62 B) | Updates idle timeout & bottom status label. |

### 4.6 RGB565 LE Format & Partial-Rect Staging Budget
- **RGB565 LE (truncation):** `pixel = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)` → `[pixel & 0xFF, pixel >> 8]`.
- **Staging buffer:** `114,688 B` (`112 KB`). Enforce `12 + len(payload) <= 114,688`.
- **Partial `op=0x01` rects (`w < 320`):** firmware decompresses into the 4-byte-aligned tail of staging, so you **must** ensure:
  ```text
  align4(12 + len(comp)) + (w * h * 2) <= 114,688
  ```
  *(Full-width rects `x == 0, w == 320` decompress straight into the canvas buffer and only need `12 + comp_len <= 114,688`.)*
- **Strict LZO1X EOF:** firmware requires the exact 3-byte EOF marker `0x11 0x00 0x00` with zero trailing input bytes. Port [live/lzo1x.py](../live/lzo1x.py) as the reference encoder.

---

## 5. Idea Blueprints for Community Plugins

| Plugin Idea | Suggested FPS | Data Source Hint | Standby Behavior |
|---|---:|---|---|
| **Steam Now Playing** | `0.5–1.0` | Local `HKCU\Software\Valve\Steam` + Steam Web/Store API for cover art | Return `None` when `RunningAppID == 0` |
| **Live Weather** | `0.1` (every 10 s) | Open-Meteo API (no key required) fetched on a background thread | Show `"Offline"` icon or stale time |
| **Volume Mixer** | `6–10` | `pycaw` (Windows Core Audio sessions) | Return `None` after 5 s with no volume change |
| **Stock / Crypto Ticker** | `0.2–0.5` | Background poller caching sparkline history | Keep heartbeat alive during market hours |
| **Tamagotchi** | `4–8` | Local JSON save state + sprite sheets (`RGBA` composited onto `#0A0B0D`) | Sleep animation during night hours |
| **PC Telemetry** | `1.0` | `psutil` / LibreHardwareMonitor | Return `None` when paused |
