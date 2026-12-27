"""GUI-ready LiveCanvas with dirty-rect diffing and automatic raw/LZO1X selection."""

from __future__ import annotations

import struct
import time
from dataclasses import dataclass

from PIL import Image

from .lzo1x import lzo1x_compress
from .protocol import (
    LCD_HEIGHT,
    LCD_WIDTH,
    LIVE_HDR_BYTES,
    LIVE_STAGING_SIZE,
    OP_DISCONNECT,
    OP_HEARTBEAT,
    OP_LZO1X,
    OP_RAW,
    OP_STANDBY_CFG,
    build_inner_packet,
    image_to_rgb565_le,
)
from .transport import LiveTransport

_ROW_BYTES = LCD_WIDTH * 2


@dataclass
class StreamStats:
    frames_pushed: int = 0
    frames_skipped: int = 0
    keyframes: int = 0
    lzo_frames: int = 0
    raw_frames: int = 0
    heartbeats: int = 0
    standby_updates: int = 0
    disconnects: int = 0
    raw_rect_bytes_total: int = 0
    wire_bytes_total: int = 0


def _compute_dirty_rect(prev: bytes, curr: bytes) -> tuple[int, int, int, int] | None:
    """Return tightest (x, y, w, h) pixel bounding box where prev != curr, or None."""
    if prev == curr:
        return None

    y_min = LCD_HEIGHT
    y_max = -1
    dirty_rows: list[int] = []
    for y in range(LCD_HEIGHT):
        s = y * _ROW_BYTES
        e = s + _ROW_BYTES
        if prev[s:e] != curr[s:e]:
            if y < y_min:
                y_min = y
            y_max = y
            dirty_rows.append(y)

    if not dirty_rows:
        return None

    # Find exact changed pixel column range across dirty rows
    x_min = LCD_WIDTH
    x_max = -1
    for y in dirty_rows:
        base = y * _ROW_BYTES
        row_p = prev[base : base + _ROW_BYTES]
        row_c = curr[base : base + _ROW_BYTES]
        # Scan from left for first differing pixel
        if x_min > 0:
            for x in range(x_min):
                o = x * 2
                if row_p[o] != row_c[o] or row_p[o + 1] != row_c[o + 1]:
                    x_min = x
                    break
        # Scan from right for last differing pixel
        if x_max < LCD_WIDTH - 1:
            for x in range(LCD_WIDTH - 1, x_max, -1):
                o = x * 2
                if row_p[o] != row_c[o] or row_p[o + 1] != row_c[o + 1]:
                    x_max = x
                    break
        if x_min == 0 and x_max == LCD_WIDTH - 1:
            break

    return (x_min, y_min, x_max - x_min + 1, y_max - y_min + 1)


def _extract_rect(fb: bytes, x: int, y: int, w: int, h: int) -> bytes:
    if x == 0 and w == LCD_WIDTH:
        return fb[y * _ROW_BYTES : (y + h) * _ROW_BYTES]
    row_len = w * 2
    out = bytearray(row_len * h)
    o = 0
    for r in range(h):
        src = ((y + r) * LCD_WIDTH + x) * 2
        out[o : o + row_len] = fb[src : src + row_len]
        o += row_len
    return bytes(out)


class LiveCanvas:
    """High-level 320x172 live display stream targeting the QK80 MK2 'Live' theme."""

    def __init__(
        self,
        transport: LiveTransport,
        *,
        auto_disconnect: bool = True,
        prefer_lzo: bool = True,
        keyframe_interval_s: float = 5.0,
        full_rect_threshold: float = 0.35,
    ) -> None:
        self.transport = transport
        self.auto_disconnect = auto_disconnect
        self.prefer_lzo = prefer_lzo
        self.keyframe_interval_s = keyframe_interval_s
        self.full_rect_threshold = full_rect_threshold
        self.prev_fb: bytes | None = None
        self._last_full_t: float = 0.0
        self.seq = 0
        self.stats = StreamStats()

    def invalidate(self) -> None:
        """Force the next ``push()`` to send a full 320x172 frame."""
        self.prev_fb = None
        self._last_full_t = 0.0

    def _next_seq(self) -> int:
        s = self.seq & 0xFF
        self.seq = (self.seq + 1) & 0xFF
        return s

    def __enter__(self) -> LiveCanvas:
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> bool:
        if self.auto_disconnect:
            try:
                self.disconnect()
            except BaseException:
                pass
        return False

    def push(self, img: Image.Image, *, force_full: bool = False) -> dict | None:
        """Send only changed pixels of ``img`` to the keyboard's SRAM canvas.

        Returns a summary dict (rect, op, raw_bytes, wire_bytes, seq), or ``None``
        when the frame is identical to the previous frame.
        """
        curr_fb = image_to_rgb565_le(img)
        now = time.monotonic()
        keyframe_due = (
            self.keyframe_interval_s > 0.0
            and (now - self._last_full_t) >= self.keyframe_interval_s
        )

        if self.prev_fb is None or force_full or keyframe_due:
            rect = (0, 0, LCD_WIDTH, LCD_HEIGHT)
        else:
            rect = _compute_dirty_rect(self.prev_fb, curr_fb)
            if rect is None:
                self.stats.frames_skipped += 1
                return None
            if (
                self.full_rect_threshold > 0.0
                and (rect[2] * rect[3]) >= int(LCD_WIDTH * LCD_HEIGHT * self.full_rect_threshold)
            ):
                rect = (0, 0, LCD_WIDTH, LCD_HEIGHT)

        x, y, w, h = rect
        raw_rect = _extract_rect(curr_fb, x, y, w, h)
        raw_len = len(raw_rect)

        op = OP_RAW
        payload = raw_rect
        hdr_u16 = 0

        if self.prefer_lzo and raw_len > 0:
            comp = lzo1x_compress(raw_rect)
            comp_len = len(comp)
            if comp_len < raw_len and (LIVE_HDR_BYTES + comp_len <= LIVE_STAGING_SIZE):
                if w == LCD_WIDTH:
                    # Full-width decompresses directly into g_live_canvas (no tmp tail needed)
                    op = OP_LZO1X
                    payload = comp
                    hdr_u16 = comp_len
                else:
                    # Partial rect decompresses into aligned tail of staging buffer
                    tmp_off = (LIVE_HDR_BYTES + comp_len + 3) & ~3
                    if tmp_off + raw_len <= LIVE_STAGING_SIZE:
                        op = OP_LZO1X
                        payload = comp
                        hdr_u16 = comp_len
                    else:
                        # Widen to full-width span to avoid staging tail overflow
                        full_raw = _extract_rect(curr_fb, 0, y, LCD_WIDTH, h)
                        full_comp = lzo1x_compress(full_raw)
                        if len(full_comp) < raw_len and (LIVE_HDR_BYTES + len(full_comp) <= LIVE_STAGING_SIZE):
                            x, w = 0, LCD_WIDTH
                            raw_rect = full_raw
                            raw_len = len(full_raw)
                            op = OP_LZO1X
                            payload = full_comp
                            hdr_u16 = len(full_comp)

        seq = self._next_seq()
        inner = build_inner_packet(x, y, w, h, op, seq, payload)
        self.transport.send_iamt(inner, hdr_u16=hdr_u16)

        self.prev_fb = curr_fb
        if (x, y, w, h) == (0, 0, LCD_WIDTH, LCD_HEIGHT):
            self._last_full_t = time.monotonic()
            self.stats.keyframes += 1
        self.stats.frames_pushed += 1
        self.stats.raw_rect_bytes_total += raw_len
        self.stats.wire_bytes_total += len(inner)
        if op == OP_LZO1X:
            self.stats.lzo_frames += 1
        else:
            self.stats.raw_frames += 1

        return {
            "rect": (x, y, w, h),
            "op": op,
            "raw_bytes": raw_len,
            "wire_bytes": len(inner),
            "seq": seq,
        }

    def heartbeat(self) -> None:
        """Reset the firmware's idle timeout without redrawing the screen."""
        inner = build_inner_packet(0, 0, 0, 0, OP_HEARTBEAT, self._next_seq())
        self.transport.send_iamt(inner, hdr_u16=0)
        self.stats.heartbeats += 1
        self.stats.wire_bytes_total += len(inner)

    def set_standby(self, text: str, timeout_s: int = 10) -> None:
        """Configure custom standby status message (ASCII, <=62 B) and idle timeout (1..3600 s)."""
        if not 1 <= timeout_s <= 3600:
            raise ValueError(f"timeout_s must be in 1..3600, got {timeout_s}")
        sanitized = text.encode("ascii", errors="replace")[:62]
        payload = struct.pack("<H", timeout_s) + sanitized
        inner = build_inner_packet(0, 0, 0, 0, OP_STANDBY_CFG, self._next_seq(), payload)
        self.transport.send_iamt(inner, hdr_u16=len(payload))
        self.stats.standby_updates += 1
        self.stats.wire_bytes_total += len(inner)

    def disconnect(self) -> None:
        """Release the screen cleanly back to standby mode (op=0x02)."""
        inner = build_inner_packet(0, 0, 0, 0, OP_DISCONNECT, self._next_seq())
        self.transport.send_iamt(inner, hdr_u16=0)
        self.prev_fb = None
        self._last_full_t = 0.0
        self.stats.disconnects += 1
        self.stats.wire_bytes_total += len(inner)
