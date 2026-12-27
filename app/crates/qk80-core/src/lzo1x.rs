//! Pure-Rust LZO1X compressor compatible with QK80 MK2 PLC `lzo1x_validate()`.
//!
//! Bit-equivalent port of `live/lzo1x.py`, emitting exact `0x11 0x00 0x00` EOF.

const HASH_BITS: u32 = 14;
const HASH_SIZE: usize = 1 << HASH_BITS;
const HASH_MASK: usize = HASH_SIZE - 1;
const MAX_M2_OFF: usize = 2048;
const MAX_M3_OFF: usize = 16384;
const MAX_M4_OFF: usize = 49151; // 0xBFFF

fn write_ext_len(out: &mut Vec<u8>, mut extra: usize) {
    while extra > 255 {
        out.push(0);
        extra -= 255;
    }
    out.push(extra as u8);
}

fn emit_first_literal_run(out: &mut Vec<u8>, data: &[u8], start: usize, length: usize) {
    if length <= 238 {
        out.push((17 + length) as u8);
    } else {
        out.push(0);
        write_ext_len(out, length - 18);
    }
    out.extend_from_slice(&data[start..start + length]);
}

fn emit_literal_run(out: &mut Vec<u8>, data: &[u8], start: usize, length: usize) {
    if length <= 18 {
        out.push((length - 3) as u8);
    } else {
        out.push(0);
        write_ext_len(out, length - 18);
    }
    out.extend_from_slice(&data[start..start + length]);
}

fn emit_match(out: &mut Vec<u8>, m_off: usize, m_len: usize, trailing_lit: u8) -> usize {
    if m_len <= 8 && m_off <= MAX_M2_OFF {
        let d = m_off - 1;
        let tok_idx = out.len();
        out.push((((m_len - 1) << 5) | ((d & 7) << 2)) as u8 | (trailing_lit & 3));
        out.push((d >> 3) as u8);
        return tok_idx;
    }

    if m_off <= MAX_M3_OFF {
        let d = m_off - 1;
        if m_len <= 33 {
            out.push((32 | (m_len - 2)) as u8);
        } else {
            out.push(32);
            write_ext_len(out, m_len - 33);
        }
        let tok_idx = out.len();
        out.push((((d & 0x3F) << 2) as u8) | (trailing_lit & 3));
        out.push((d >> 6) as u8);
        return tok_idx;
    }

    // M4: 16385 <= m_off <= 49151
    let d = m_off - 16384;
    let hi = (d >> 14) & 1;
    if m_len <= 9 {
        out.push((16 | (hi << 3) | (m_len - 2)) as u8);
    } else {
        out.push((16 | (hi << 3)) as u8);
        write_ext_len(out, m_len - 9);
    }
    let tok_idx = out.len();
    out.push((((d & 0x3F) << 2) as u8) | (trailing_lit & 3));
    out.push(((d >> 6) & 0xFF) as u8);
    tok_idx
}

/// Compress non-empty `data` into a strict LZO1X stream ending with `0x11 0x00 0x00`.
pub fn lzo1x_compress(data: &[u8]) -> Vec<u8> {
    let n = data.len();
    assert!(n > 0, "lzo1x_compress requires non-empty input");

    let mut out = Vec::with_capacity(n / 2 + 16);
    if n < 4 {
        emit_first_literal_run(&mut out, data, 0, n);
        out.extend_from_slice(&[0x11, 0x00, 0x00]);
        return out;
    }

    let mut ht = vec![-1isize; HASH_SIZE];
    let mut ip: usize = 0;
    let mut lit_start: usize = 0;
    let mut first_run = true;
    let mut prev_lit_tok_idx: usize = 0;
    let limit = n - 3;

    while ip < limit {
        let k = (data[ip] as u32)
            | ((data[ip + 1] as u32) << 8)
            | ((data[ip + 2] as u32) << 16)
            | ((data[ip + 3] as u32) << 24);
        let h = ((k.wrapping_mul(0x9E37_79B1)) >> (32 - HASH_BITS)) as usize & HASH_MASK;
        let ref_signed = ht[h];
        ht[h] = ip as isize;

        let (mut m_ref, mut m_off) = if ref_signed >= 0 {
            let r = ref_signed as usize;
            (r, ip.saturating_sub(r))
        } else {
            (0usize, 0usize)
        };

        let matched = ref_signed >= 0
            && m_off > 0
            && m_off <= MAX_M4_OFF
            && data[m_ref] == data[ip]
            && data[m_ref + 1] == data[ip + 1]
            && data[m_ref + 2] == data[ip + 2];

        if !matched {
            if ip >= 2
                && data[ip] == data[ip - 2]
                && data[ip + 1] == data[ip - 1]
                && data[ip + 2] == data[ip]
            {
                m_ref = ip - 2;
                m_off = 2;
            } else {
                ip += 1;
                continue;
            }
        }

        let mut m_len = 3usize;
        let max_len = n - ip;
        if m_off >= 16 {
            while m_len + 16 <= max_len
                && data[m_ref + m_len..m_ref + m_len + 16] == data[ip + m_len..ip + m_len + 16]
            {
                m_len += 16;
            }
        }
        while m_len < max_len && data[m_ref + m_len] == data[ip + m_len] {
            m_len += 1;
        }

        let lit_len = ip - lit_start;
        if first_run {
            emit_first_literal_run(&mut out, data, lit_start, lit_len);
            first_run = false;
        } else if lit_len == 0 {
            // nothing
        } else if lit_len <= 3 {
            out[prev_lit_tok_idx] = (out[prev_lit_tok_idx] & !3) | (lit_len as u8);
            out.extend_from_slice(&data[lit_start..lit_start + lit_len]);
        } else {
            emit_literal_run(&mut out, data, lit_start, lit_len);
        }

        prev_lit_tok_idx = emit_match(&mut out, m_off, m_len, 0);

        ip += m_len;
        lit_start = ip;
        if ip >= 1 && ip - 1 < limit {
            let p = ip - 1;
            let pk = (data[p] as u32)
                | ((data[p + 1] as u32) << 8)
                | ((data[p + 2] as u32) << 16)
                | ((data[p + 3] as u32) << 24);
            let ph = ((pk.wrapping_mul(0x9E37_79B1)) >> (32 - HASH_BITS)) as usize & HASH_MASK;
            ht[ph] = p as isize;
        }
    }

    let lit_len = n - lit_start;
    if first_run {
        emit_first_literal_run(&mut out, data, lit_start, lit_len);
    } else if lit_len == 0 {
        // nothing
    } else if lit_len <= 3 {
        out[prev_lit_tok_idx] = (out[prev_lit_tok_idx] & !3) | (lit_len as u8);
        out.extend_from_slice(&data[lit_start..lit_start + lit_len]);
    } else {
        emit_literal_run(&mut out, data, lit_start, lit_len);
    }

    out.extend_from_slice(&[0x11, 0x00, 0x00]);
    out
}

/// Strict bounds-checked LZO1X decompressor mirroring firmware `lzo1x_validate()`.
#[cfg(test)]
pub fn lzo1x_decompress_strict(src: &[u8], expected_len: usize) -> Result<Vec<u8>, String> {
    let mut out = Vec::with_capacity(expected_len);
    let mut ip = 0usize;

    let read_u8 = |ip: &mut usize| -> Result<u8, String> {
        if *ip >= src.len() {
            return Err("unexpected EOF".into());
        }
        let b = src[*ip];
        *ip += 1;
        Ok(b)
    };

    let mut t = read_u8(&mut ip)? as usize;
    let mut state_skip_lit_check = false;
    if t > 17 {
        t -= 17;
        for _ in 0..t {
            out.push(read_u8(&mut ip)?);
        }
        if t >= 4 {
            state_skip_lit_check = true;
        }
    }

    loop {
        if !state_skip_lit_check {
            t = read_u8(&mut ip)? as usize;
            if t < 16 {
                let mut count = t;
                if count == 0 {
                    while src.get(ip).copied() == Some(0) {
                        count += 255;
                        ip += 1;
                    }
                    count += 15 + read_u8(&mut ip)? as usize;
                }
                count += 3;
                for _ in 0..count {
                    out.push(read_u8(&mut ip)?);
                }
                t = read_u8(&mut ip)? as usize;
            }
        } else {
            t = read_u8(&mut ip)? as usize;
            state_skip_lit_check = false;
        }

        loop {
            let (m_off, m_len, state_next) = if t >= 64 {
                let lo = read_u8(&mut ip)? as usize;
                let off = 1 + ((t >> 2) & 7) + (lo << 3);
                let len = (t >> 5) + 1;
                (off, len, t & 3)
            } else if t >= 32 {
                let mut len = t & 31;
                if len == 0 {
                    while src.get(ip).copied() == Some(0) {
                        len += 255;
                        ip += 1;
                    }
                    len += 31 + read_u8(&mut ip)? as usize;
                }
                let b0 = read_u8(&mut ip)? as usize;
                let b1 = read_u8(&mut ip)? as usize;
                let off = 1 + (b0 >> 2) + (b1 << 6);
                (off, len + 2, b0 & 3)
            } else if t >= 16 {
                let hi = (t & 8) << 11;
                let mut len = t & 7;
                if len == 0 {
                    while src.get(ip).copied() == Some(0) {
                        len += 255;
                        ip += 1;
                    }
                    len += 7 + read_u8(&mut ip)? as usize;
                }
                let b0 = read_u8(&mut ip)? as usize;
                let b1 = read_u8(&mut ip)? as usize;
                let off = hi + (b0 >> 2) + (b1 << 6);
                if off == 0 {
                    // Exact EOF marker check: t==17, b0==0, b1==0, no trailing bytes
                    if len != 1 || t != 17 || ip != src.len() {
                        return Err(format!(
                            "invalid EOF marker (t={t}, len={len}, ip={ip}, src_len={})",
                            src.len()
                        ));
                    }
                    if out.len() != expected_len {
                        return Err(format!(
                            "decompressed len mismatch: got {}, expected {expected_len}",
                            out.len()
                        ));
                    }
                    return Ok(out);
                }
                (off + 16384, len + 2, b0 & 3)
            } else {
                return Err(format!("unexpected M1 token {t} at ip={ip}"));
            };

            if m_off == 0 || m_off > out.len() {
                return Err(format!("invalid match offset {m_off} at out_len={}", out.len()));
            }
            for _ in 0..m_len {
                let b = out[out.len() - m_off];
                out.push(b);
            }
            if state_next == 0 {
                break;
            }
            for _ in 0..state_next {
                out.push(read_u8(&mut ip)?);
            }
            t = read_u8(&mut ip)? as usize;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn roundtrip_solid_frame() {
        let data = vec![0x00u8; 320 * 172 * 2];
        let comp = lzo1x_compress(&data);
        assert!(comp.len() < 1500, "solid frame should compress tightly, got {}", comp.len());
        assert!(comp.ends_with(&[0x11, 0x00, 0x00]));
        let dec = lzo1x_decompress_strict(&comp, data.len()).expect("strict decode failed");
        assert_eq!(dec, data);
    }

    #[test]
    fn roundtrip_patterned_and_small_buffers() {
        for &len in &[1usize, 2, 3, 4, 5, 17, 255, 2048, 32768] {
            let data: Vec<u8> = (0..len).map(|i| ((i * 7 + (i >> 4)) & 0xFF) as u8).collect();
            let comp = lzo1x_compress(&data);
            assert!(comp.ends_with(&[0x11, 0x00, 0x00]));
            let dec = lzo1x_decompress_strict(&comp, data.len())
                .unwrap_or_else(|e| panic!("failed len={len}: {e}"));
            assert_eq!(dec, data, "mismatch len={len}");
        }
    }
}
