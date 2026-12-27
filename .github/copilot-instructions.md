# GitHub Copilot Instructions — QK80 MK2 Live Display Plugins

Follow **[AGENTS.md](../AGENTS.md)** as the primary specification.

## Essential Rules
- This repo is **plugins, streaming SDK (`live/`), and CLI host (`runner.py`) only** — do not add firmware code, vendor binaries, or Unicorn/Capstone dependencies.
- Subclass `LivePlugin` ([`plugins/base.py`](../plugins/base.py)), return `320x172` `"RGB"` `PIL.Image` (or `None` for standby clock), and register in [`plugins/__init__.py`](../plugins/__init__.py).
- For any user-supplied text, use a multilingual TTF/TTC `cmap` fallback chain (see `FontChain` in [`plugins/music_player.py`](../plugins/music_player.py)) to avoid `□` tofu boxes.
- `IAMT` wire invariants (full spec in [`docs/PLUGIN_GUIDE.md`](../docs/PLUGIN_GUIDE.md)):
  - USB CDC `VID 0x514B / PID 0x4D02` (`115200 8N1`, 64-byte zero-padded packets: `0xE0`/`0xE1`/`0xE2`).
  - Outer 20-byte header: `magic=b"IAMT"`, `version=20`, `hdr_size=20`, `outer_w=320`, `outer_h=173` (**never 0**), `hdr_u16`, `reserved=0`.
  - Send the first `0xE1` packet as **header-only** (`off=0, len=20`), then `inner` from `off=20` in `<= 56`-byte chunks (`BE32` offset).
  - Inner 12-byte header: `<HHHHBBH` (`x, y, w, h, op, seq, crc16`), CRC-16/CCITT-FALSE over `[0..9] + payload`.
  - Opcodes: `0x00` raw RGB565 LE, `0x01` strict LZO1X (exact `0x11 0x00 0x00` EOF), `0x02` disconnect, `0x03` heartbeat, `0x04` standby config.
  - Partial `op=0x01` rects (`w < 320`): enforce `align4(12 + comp_len) + w*h*2 <= 114,688`.
- Verify changes with `.venv\Scripts\python.exe -m pytest -v` and `.venv\Scripts\python.exe runner.py <plugin> --preview scratch/<plugin>.png`.
