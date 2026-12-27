"""Pure-Python LZO1X compressor compatible with QK80 MK2 stock 0x0803FE2C."""

from __future__ import annotations

_HASH_BITS = 14
_HASH_SIZE = 1 << _HASH_BITS
_HASH_MASK = _HASH_SIZE - 1
_MAX_M2_OFF = 2048
_MAX_M3_OFF = 16384
_MAX_M4_OFF = 49151  # 0xBFFF


def _write_ext_len(out: bytearray, extra: int) -> None:
    """Encode LZO1X base-255 extended length field."""
    while extra > 255:
        out.append(0)
        extra -= 255
    out.append(extra)


def _emit_first_literal_run(out: bytearray, data: bytes, start: int, length: int) -> None:
    """Emit the initial literal run before the first match (or EOF)."""
    if length <= 238:
        out.append(17 + length)
    else:
        out.append(0)
        _write_ext_len(out, length - 18)
    out.extend(data[start : start + length])


def _emit_literal_run(out: bytearray, data: bytes, start: int, length: int) -> None:
    """Emit a subsequent literal run of length >= 4 (after a match with trailing_lit=0)."""
    if length <= 18:
        out.append(length - 3)
    else:
        out.append(0)
        _write_ext_len(out, length - 18)
    out.extend(data[start : start + length])


def _emit_match(out: bytearray, m_off: int, m_len: int, trailing_lit: int) -> int:
    """Emit an M2/M3/M4 match token and return the byte index of the trailing_lit field."""
    if m_len <= 8 and m_off <= _MAX_M2_OFF:
        d = m_off - 1
        tok_idx = len(out)
        out.append(((m_len - 1) << 5) | ((d & 7) << 2) | (trailing_lit & 3))
        out.append(d >> 3)
        return tok_idx

    if m_off <= _MAX_M3_OFF:
        d = m_off - 1
        if m_len <= 33:
            out.append(32 | (m_len - 2))
        else:
            out.append(32)
            _write_ext_len(out, m_len - 33)
        tok_idx = len(out)
        out.append(((d & 0x3F) << 2) | (trailing_lit & 3))
        out.append(d >> 6)
        return tok_idx

    # M4: 16385 <= m_off <= 49151
    d = m_off - 16384
    hi = (d >> 14) & 1
    if m_len <= 9:
        out.append(16 | (hi << 3) | (m_len - 2))
    else:
        out.append(16 | (hi << 3))
        _write_ext_len(out, m_len - 9)
    tok_idx = len(out)
    out.append(((d & 0x3F) << 2) | (trailing_lit & 3))
    out.append((d >> 6) & 0xFF)
    return tok_idx


def lzo1x_compress(data: bytes) -> bytes:
    """Compress non-empty ``data`` into a strict LZO1X stream.

    Every emitted stream is accepted by both stock PLC ``lzo1x_decompress``
    (``0x0803FE2C``) and the bounds-checked ``lzo1x_validate()`` guard in
    ``firmware_src/live_proto.c``.
    """
    n = len(data)
    if n == 0:
        raise ValueError("lzo1x_compress requires non-empty input")

    out = bytearray()
    if n < 4:
        _emit_first_literal_run(out, data, 0, n)
        out.extend(b"\x11\x00\x00")
        return bytes(out)

    # Flat 16,384-entry hash table storing most recent position for a 4-byte prefix
    ht = [-1] * _HASH_SIZE
    ip = 0
    lit_start = 0
    first_run = True
    prev_lit_tok_idx = -1
    limit = n - 3  # need at least 4 bytes remaining for hashing

    while ip < limit:
        # Fast 4-byte hash (Knuth multiplicative)
        k = (
            data[ip]
            | (data[ip + 1] << 8)
            | (data[ip + 2] << 16)
            | (data[ip + 3] << 24)
        )
        h = ((k * 0x9E3779B1) >> (32 - _HASH_BITS)) & _HASH_MASK
        ref = ht[h]
        ht[h] = ip

        # Check for a valid match within 49,151 bytes
        m_off = ip - ref if ref >= 0 else 0
        if (
            ref < 0
            or m_off == 0
            or m_off > _MAX_M4_OFF
            or data[ref] != data[ip]
            or data[ref + 1] != data[ip + 1]
            or data[ref + 2] != data[ip + 2]
        ):
            # Also check immediate 2-byte RLE (great for solid RGB565 fills)
            if ip >= 2 and data[ip] == data[ip - 2] and data[ip + 1] == data[ip - 1] and data[ip + 2] == data[ip]:
                ref = ip - 2
                m_off = 2
            else:
                ip += 1
                continue

        # Extend match forward (supports overlapping RLE copies)
        m_len = 3
        max_len = n - ip
        if m_off >= 16:
            while m_len + 16 <= max_len and data[ref + m_len : ref + m_len + 16] == data[ip + m_len : ip + m_len + 16]:
                m_len += 16
        while m_len < max_len and data[ref + m_len] == data[ip + m_len]:
            m_len += 1

        lit_len = ip - lit_start
        if first_run:
            # First literal run must exist (even if 0? No: if ip==0 we can't emit a match
            # directly unless we seed a literal first; skip ip==0 via ref<0 above).
            _emit_first_literal_run(out, data, lit_start, lit_len)
            first_run = False
        elif lit_len == 0:
            pass
        elif lit_len <= 3:
            out[prev_lit_tok_idx] = (out[prev_lit_tok_idx] & ~3) | lit_len
            out.extend(data[lit_start : lit_start + lit_len])
        else:
            _emit_literal_run(out, data, lit_start, lit_len)

        prev_lit_tok_idx = _emit_match(out, m_off, m_len, 0)

        ip += m_len
        lit_start = ip
        # Update hash entry at match end for better chaining on subsequent matches
        if ip >= 1 and ip - 1 < limit:
            pk = (
                data[ip - 1]
                | (data[ip] << 8)
                | (data[ip + 1] << 16)
                | (data[ip + 2] << 24)
            )
            ph = ((pk * 0x9E3779B1) >> (32 - _HASH_BITS)) & _HASH_MASK
            ht[ph] = ip - 1

    # Emit trailing literals before EOF
    lit_len = n - lit_start
    if first_run:
        _emit_first_literal_run(out, data, lit_start, lit_len)
    elif lit_len == 0:
        pass
    elif lit_len <= 3:
        out[prev_lit_tok_idx] = (out[prev_lit_tok_idx] & ~3) | lit_len
        out.extend(data[lit_start : lit_start + lit_len])
    else:
        _emit_literal_run(out, data, lit_start, lit_len)

    out.extend(b"\x11\x00\x00")
    return bytes(out)
