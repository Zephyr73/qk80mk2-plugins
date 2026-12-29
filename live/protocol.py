"""IAMT wire protocol constants, CRC-16/CCITT-FALSE, and RGB565 helpers."""

from __future__ import annotations

import struct

from PIL import Image

LCD_WIDTH = 320
LCD_HEIGHT = 172
LIVE_CANVAS_BYTES = LCD_WIDTH * LCD_HEIGHT * 2  # 110,080 B
LIVE_HDR_BYTES = 12
LIVE_STAGING_SIZE = 112 * 1024  # 114,688 B

# Outer IAMT dimensions forwarded to Master v1.1.1:
#   - Both MUST be non-zero (Master udiv @ 0x0002CFA2 divides by w*h*2).
#   - 320 * 173 * 2 = 110,720 B > largest valid inner frame, keeping frame_idx == 0.
OUTER_W = 320
OUTER_H = 173

# Inner IAMT opcodes (verified against firmware_src/live_proto.c)
OP_RAW = 0x00
OP_LZO1X = 0x01
OP_DISCONNECT = 0x02
OP_HEARTBEAT = 0x03
OP_STANDBY_CFG = 0x04

# USB CDC framing constants (from PROTOCOL.md & Master v1.1.1)
VENDOR_ID = 0x514B
PRODUCT_ID = 0x4D02
CDC_BAUD = 115200
CDC_PACKET_SIZE = 64
CDC_CHUNK = 56
CDC_FILE_INFO = 0xE0
CDC_FILE_BUFFER = 0xE1
CDC_FILE_CANCEL = 0xE2
CDC_MATRIX_INFO = 0xC0
CDC_MATRIX_BUFFER = 0xC1
CDC_MATRIX_CHUNK = 58
CDC_ERR_FLAG = 0xEE

# Non-blocking 0xC0/0xC1 (UART 0x57/0x58/0x59) framing constants for IAMT.
# Master v1.1.1 computes smulbb(frames, rows) * u8(cols) * 3, flushing in 147-byte blocks.
C0_LIVE_ROWS = 49
C0_LIVE_FPS = 0x80
C0_BLOCK_BYTES = 147


def compute_c0_dims(total_len: int) -> tuple[int, int, int, int, int]:
    """Return (frames, fps, rows, cols, padded_len) for non-blocking 0xC0/0xC1 IAMT transfer."""
    if total_len <= 0:
        raise ValueError(f"Invalid IAMT payload length: {total_len}")
    blocks = (total_len + C0_BLOCK_BYTES - 1) // C0_BLOCK_BYTES
    if blocks <= 255:
        frames, cols = 1, blocks
    else:
        frames = (blocks + 254) // 255
        cols = (blocks + frames - 1) // frames
    if not (1 <= frames <= 127) or not (1 <= cols <= 255):
        raise ValueError(f"IAMT size {total_len} B exceeds 0xC0 dimensions (frames={frames}, cols={cols})")
    padded_len = frames * cols * C0_BLOCK_BYTES
    return frames, C0_LIVE_FPS, C0_LIVE_ROWS, cols, padded_len


def _build_crc16_table() -> tuple[int, ...]:
    tbl: list[int] = []
    for i in range(256):
        c = i << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x1021) & 0xFFFF if (c & 0x8000) else ((c << 1) & 0xFFFF)
        tbl.append(c)
    return tuple(tbl)


_CRC16_TABLE = _build_crc16_table()


def crc16_ccitt_false(data: bytes) -> int:
    """CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, MSB-first)."""
    crc = 0xFFFF
    tbl = _CRC16_TABLE
    for b in data:
        crc = ((crc << 8) ^ tbl[((crc >> 8) ^ b) & 0xFF]) & 0xFFFF
    return crc


def build_inner_packet(
    x: int,
    y: int,
    w: int,
    h: int,
    op: int,
    seq: int,
    payload: bytes = b"",
) -> bytes:
    """Build 12-byte inner IAMT header + payload protected by CRC-16/CCITT-FALSE."""
    hdr10 = struct.pack(
        "<HHHHBB",
        x & 0xFFFF,
        y & 0xFFFF,
        w & 0xFFFF,
        h & 0xFFFF,
        op & 0xFF,
        seq & 0xFF,
    )
    crc = crc16_ccitt_false(hdr10 + payload)
    return hdr10 + struct.pack("<H", crc) + payload


def build_iamt_file(
    inner: bytes,
    *,
    hdr_u16: int = 0,
    outer_w: int = OUTER_W,
    outer_h: int = OUTER_H,
) -> bytes:
    """Wrap an inner IAMT packet inside the 20-byte outer header Master v1.1.1 expects."""
    if outer_w <= 0 or outer_h <= 0:
        raise ValueError("outer_w and outer_h must be non-zero for Master v1.1.1 udiv safety")
    total_size = 20 + len(inner)
    hdr = struct.pack(
        "<4sHHIHHHH",
        b"IAMT",
        20,
        20,
        total_size,
        outer_w & 0xFFFF,
        outer_h & 0xFFFF,
        hdr_u16 & 0xFFFF,
        0,
    )
    return hdr + inner


def image_to_rgb565_le(img: Image.Image) -> bytes:
    """Convert a PIL Image (320x172 RGB) to little-endian RGB565 using truncation."""
    rgb = img.convert("RGB")
    if rgb.size != (LCD_WIDTH, LCD_HEIGHT):
        rgb = rgb.resize((LCD_WIDTH, LCD_HEIGHT), Image.Resampling.LANCZOS)
    raw = rgb.tobytes()
    out = bytearray(LIVE_CANVAS_BYTES)
    o = 0
    for i in range(0, len(raw), 3):
        pix = ((raw[i] >> 3) << 11) | ((raw[i + 1] >> 2) << 5) | (raw[i + 2] >> 3)
        out[o] = pix & 0xFF
        out[o + 1] = (pix >> 8) & 0xFF
        o += 2
    return bytes(out)
