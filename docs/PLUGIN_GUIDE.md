# Plugin Developer Guide (`qk80_sdk` & `IAMT` Wire Protocol)

This guide covers building plugins in **Python** (with `qk80_sdk`) and implementing the **language-agnostic `IAMT` USB CDC wire protocol** (Rust, C#, TypeScript, Go, C++).

- **New contributor step-by-step:** [CONTRIBUTING.md](CONTRIBUTING.md)
- **Host ↔ Plugin bridge & `plugin.json` spec:** [HOST_PROTOCOL.md](HOST_PROTOCOL.md)
- **Portable native Rust app architecture:** [APP_ARCHITECTURE.md](APP_ARCHITECTURE.md)
- **Companion firmware repo:** **[qk80mk2-custom-firmware](https://github.com/Zephyr73/qk80mk2-custom-firmware)**

---

## 1. Architecture & Single-Active-Plugin Model

```text
[ qk80-app.exe (GUI + Tray) ]   [ qk80.exe (CLI) ]
              \                     /
         local IPC  (or standalone direct USB)
                     ▼
   ┌──────────────────────────────────────────┐       USB CDC (VID 0x514B, PID 0x4D02)
   │  Host Core (qk80-core / live/)           │       115200 8N1 nominal · 64 B packets
   │  • Activates ONE plugin at a time        │ ───────────────────────────────────────►
   │  • Dirty-rect diff + strict LZO1X        │          0xC0 / 0xC1 ("IAMT", default)
   │  • 3 s keyframes + 4 s heartbeats        │          0xE0 / 0xE1 / 0xE2 (legacy)
   └────────────────────▲─────────────────────┘
                        │ stdin JSON / stdout QK80 RGB24 frames
              ┌─────────┴──────────┐
              │  Active Plugin     │  (isolated Python subprocess)
              └────────────────────┘
```

- **Firmware role:** safe `320×172` RGB565 SRAM framebuffer receiver + pure-black big-clock screensaver when idle (`0` QSPI NAND wear).
- **Host role:** owns USB CDC, converts RGB24 → RGB565 LE, diffs dirty rects, compresses with strict LZO1X, manages heartbeats & standby, serves live previews, and manages the Marketplace.
- **Plugin role:** compose a `320×172` RGB `PIL.Image` (or return `None` when idle).

---

## 2. Building Python Plugins (`sdk/python/qk80_sdk/`)

### The `LivePlugin` Contract

| Attribute / Method | Default | Purpose |
|---|---|---|
| `name: str` | `""` | Lowercase plugin ID matching folder name and `plugin.json`. |
| `description: str` | `""` | One-line summary for Marketplace and CLI. |
| `default_fps: float` | `2.0` | Target polling/render cadence. |
| `standby_text: str` | `"Live paused"` | ASCII message (`<= 62` B) shown under the idle clock. |
| `standby_timeout_s: int` | `10` | Firmware idle timeout in seconds (`1..3600`). |
| `config: dict` | `{}` | Validated config dict merged from `plugin.json` defaults + user values. |
| `on_config_change(config)` | stores dict | Called before `on_start()` and whenever a user edits config live. |
| `on_start()` | no-op | Open sockets, HTTP sessions, SMTC readers, caches. |
| `render(elapsed_s)` | *(abstract)* | Return `320×172` `"RGB"` `PIL.Image`, or `None` for standby clock. |
| `render_preview(elapsed_s)` | calls `render()` | Deterministic offline preview frame (for `preview.png` and CI). |
| `standby_message()` | `self.standby_text` | Override for dynamic idle text (e.g. `"Paused: Spotify"`). |
| `on_stop()` | no-op | Close handles, event loops, and background threads cleanly. |

### Python Streaming SDK (`live/`)
Runtime dependencies: **`Pillow`** and **`pyserial`** only. Used by `runner.py` and available if you want to embed streaming inside a standalone Python tool:
- `CDCTransport(port=None, *, ser=None, baud=115200, timeout=2.0, channel="c0")` — defaults to non-blocking `0xC0`/`0xC1` (firmware `v1.1.1-live.1.2.0+`); pass `channel="e0"` for legacy `0xE0`/`0xE1`
- `LiveCanvas(transport, *, auto_disconnect=True, prefer_lzo=True, keyframe_interval_s=3.0, full_rect_threshold=0.35)` — dirty-rect diffing + large-rect full promotion + `3.0 s` periodic keyframes (automatically restores the full canvas when returning to `Live`)
- `canvas.invalidate()` — clears cached frame state so the next `push()` sends a full `320×172` frame
- `lzo1x_compress(data: bytes) -> bytes`
- `crc16_ccitt_false(data: bytes) -> int`

---

## 3. UI Design, Performance & Multilingual Best Practices

### Measured Hardware Latency (`COM4`, QK80 MK2)

| Update Type | Typical Wire Size | Latency |
|---|---:|---:|
| Full `320×172` frame w/ dark bg + album art (`op=0x01`) | ~9–24 KB | **~220–560 ms** |
| Marquee scrolling title strip (`166×28`, `op=0x01`) | ~1.5 KB | **~31 ms** |
| Progress bar / clock digit dirty rect (`op=0x00`/`0x01`) | ~60–700 B | **~15–32 ms** |

### Practical Rules
1. **Use dark backgrounds (`#0A0B0D`, `#080C12`, `#000000`)** — matches keyboard bezels and compresses heavily with LZO1X.
2. **Keep unchanged regions pixel-identical** — avoid random noise or subtle per-frame background gradients.
3. **Choose realistic FPS budgets:** `0.2–1 FPS` for dashboards/weather/stats, `4–8 FPS` for marquees/progress bars, `<= 15 FPS` for small sprites.
4. **Always use `FontChain` + `MarqueeRenderer`** from `qk80_sdk` for any user-supplied text so Japanese, Korean, Chinese, Cyrillic, Thai, Indic, Vietnamese, and symbols never render as `□` tofu boxes.
5. **Return `None` when idle** so users see the clean big-clock screensaver.
6. **Respect RGB565 quantization** (`r>>3, g>>2, b>>3` truncation). Inspect your actual `320×172` preview PNG.
7. **Never block the render loop on slow network I/O.** Fetch APIs on a background thread or rate-limit with `time.monotonic()`.

---

## 4. Language-Agnostic `IAMT` Wire Protocol Specification

*(Implemented in both `live/` (Python) and `app/crates/qk80-core/` (Rust).)*

### 4.1 USB Device & Serial Envelope
- **VID:** `0x514B` (`QK`)
- **PID:** `0x4D02` (QK80 MK2)
- **Interface:** USB CDC-ACM serial port (wired USB only; close `cfg.qwertykeys.com` first)
- **Line settings:** `115200` baud, `8N1`
- **Packet size:** **64 bytes** fixed (zero-padded)
- **Commands (default non-blocking `0xC0`/`0xC1`, requires firmware `v1.1.1-live.1.2.0+`):**
  - `0xC0`: `MATRIX_INFO` — `[0xC0, frames(u8), 0x80, 49, cols(u8), 0...]` (`frames in 1..127`, `cols in 1..255`, `padded_len = frames * cols * 147`). Never sets Master `v1.1.1` upload-lock `0x2000D4A5`, keeping keys, `Fn+`, theme switching, and the `7×7` matrix responsive. Read `resp`: abort if `resp[5] == 0xEE`, record `flow = (resp[6] != 0)` (`0` on stock Master `v1.1.1` USB CDC, which uses Bulk OUT backpressure with no per-packet `0xC1` echo).
  - `0xC1`: `MATRIX_BUFFER` — `[0xC1, offset_be32(4), len(1), chunk[0..len-1], 0...]` (`len <= 58`), streaming `build_iamt_file()` zero-padded to `padded_len`. Verify echo only when `flow` is true.
- **Commands (legacy fallback `0xE0`/`0xE1`/`0xE2`):**
  - `0xE0`: `TAB_FILE_SET_INFO` — `[0xE0, outer_hdr[0..19], 0...]`
  - `0xE1`: `TAB_FILE_SET_BUFFER` — `[0xE1, offset_be32(4), len(1), chunk[0..len-1], 0...]` (`len <= 56`)
  - `0xE2`: `TAB_FILE_SET_CANCEL` — `[0xE2, 0...]` (send on any error or abort)

### 4.2 Outer 20-Byte `IAMT` Header (Little-Endian)

*(Note: `0xE1` USB envelope `offset` is **big-endian** `uint32`; the `IAMT` header itself is **little-endian**.)*

| Offset | Size | Field | Required Value | Notes |
|---:|---:|---|---|---|
| `0` | 4 | `magic` | `b"IAMT"` | Master maps `IAMT` → type `0x80` (bypasses QSPI). |
| `4` | 2 | `version_hdr` | `20` (`0x0014`) | Master rejects (`0xEE`) if `!= 20`. |
| `6` | 2 | `hdr_size` | `20` (`0x0014`) | Forwards via UART `0x52`. |
| `8` | 4 | `total_size` | `20 + len(inner)` | Total byte length of outer header + inner packet. |
| `12` | 2 | `outer_w` | `320` | **Must NEVER be `0`!** (Master `udiv` by `outer_w * outer_h * 2`). |
| `14` | 2 | `outer_h` | `173` | **Must NEVER be `0`!** Keeps `frame_idx == 0`. |
| `16` | 2 | `hdr_u16` | `comp_len` (`0x01`), `pay_len` (`0x04`), else `0` | Forwarded into UART `0x50` `pkt[4..5]`. |
| `18` | 2 | `reserved` | `0` | Must be `0`. |

### 4.3 Legacy `0xE0`/`0xE1` Transfer Sequence (Master `v1.1.1`)
1. Send `0xE0` containing the 20-byte outer header.
2. Read 64-byte response: abort if `resp[21] == 0xEE`; set `flow = (resp[22] != 0)`.
3. **CRITICAL:** Send the **first `0xE1` packet** with **only the 20-byte outer header** (`offset = 0`, `len = 20`, `chunk = outer_hdr`). This ensures tiny 12-byte control packets (`op=0x02`/`0x03`) commit reliably.
4. If `flow` is true, read 64-byte response and verify echo (`resp[0] == 0xE1` and `resp[1..6+len] == sent[1..6+len]`).
5. Send `inner` bytes starting at `offset = 20` in `<= 56`-byte chunks (`be32(offset) + u8(len) + chunk`). Verify each echo if `flow` is true.
6. On any error or interrupt, send `0xE2` (`cancel`).

### 4.4 Inner 12-Byte Header (Little-Endian)
```text
offset  size  type   field   description
0       2     u16    x       Left pixel coordinate (0..319)
2       2     u16    y       Top pixel coordinate (0..171)
4       2     u16    w       Rect width (1..320; x + w <= 320 for ops 0x00/0x01)
6       2     u16    h       Rect height (1..172; y + h <= 172 for ops 0x00/0x01)
8       1     u8     op      Opcode (0x00..0x04)
9       1     u8     seq     Rolling sequence counter (0..255)
10      2     u16    crc16   CRC-16/CCITT-FALSE over bytes [0..9] + payload
12      ...   bytes  payload Opcode payload
```
**CRC-16/CCITT-FALSE:** poly `0x1021`, init `0xFFFF`, `"123456789" -> 0x29B1`.

### 4.5 Opcodes & Staging Budget
| Opcode | Name | `hdr_u16` | Payload |
|---|---|---|---|
| `0x00` | `RAW` | `0` | `w * h * 2` B RGB565 LE |
| `0x01` | `LZO1X` | `len(comp)` | Strict LZO1X (exact `0x11 0x00 0x00` EOF) → exact `w * h * 2` B |
| `0x02` | `DISCONNECT` | `0` | *(empty)* — immediately returns to big-clock screensaver |
| `0x03` | `HEARTBEAT` | `0` | *(empty)* — resets idle timeout without redrawing |
| `0x04` | `STANDBY_CFG` | `len(payload)` | `u16_le timeout_s` (`1..3600`) + ASCII (`<= 62` B) |

- **RGB565 LE (truncation):** `pixel = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)` → `[pixel & 0xFF, pixel >> 8]`.
- **Staging buffer:** `114,688 B` (`112 KB`). Enforce `12 + len(payload) <= 114,688`.
- **Partial `op=0x01` rects (`w < 320`):** enforce `align4(12 + len(comp)) + (w * h * 2) <= 114,688`.
