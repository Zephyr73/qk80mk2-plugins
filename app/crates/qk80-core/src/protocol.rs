//! IAMT wire protocol constants, CRC-16/CCITT-FALSE, and RGB565 helpers.

pub const LCD_WIDTH: u16 = 320;
pub const LCD_HEIGHT: u16 = 172;
pub const LCD_WIDTH_USIZE: usize = 320;
pub const LCD_HEIGHT_USIZE: usize = 172;
pub const LIVE_CANVAS_BYTES: usize = LCD_WIDTH_USIZE * LCD_HEIGHT_USIZE * 2; // 110,080 B
pub const FRAME_RGB24_BYTES: usize = LCD_WIDTH_USIZE * LCD_HEIGHT_USIZE * 3; // 165,120 B
pub const LIVE_HDR_BYTES: usize = 12;
pub const LIVE_STAGING_SIZE: usize = 112 * 1024; // 114,688 B

/// Outer IAMT dimensions forwarded to Master v1.1.1:
/// - Both MUST be non-zero (Master executes hardware udiv by w*h*2).
/// - 320 * 173 * 2 = 110,720 B keeps frame_idx == 0.
pub const OUTER_W: u16 = 320;
pub const OUTER_H: u16 = 173;

pub const OP_RAW: u8 = 0x00;
pub const OP_LZO1X: u8 = 0x01;
pub const OP_DISCONNECT: u8 = 0x02;
pub const OP_HEARTBEAT: u8 = 0x03;
pub const OP_STANDBY_CFG: u8 = 0x04;

pub const VENDOR_ID: u16 = 0x514B;
pub const PRODUCT_ID: u16 = 0x4D02;
pub const CDC_BAUD: u32 = 115_200;
pub const CDC_PACKET_SIZE: usize = 64;
pub const CDC_CHUNK: usize = 56;
pub const CDC_FILE_INFO: u8 = 0xE0;
pub const CDC_FILE_BUFFER: u8 = 0xE1;
pub const CDC_FILE_CANCEL: u8 = 0xE2;
pub const CDC_MATRIX_INFO: u8 = 0xC0;
pub const CDC_MATRIX_BUFFER: u8 = 0xC1;
pub const CDC_MATRIX_CHUNK: usize = 58;
pub const CDC_ERR_FLAG: u8 = 0xEE;

/// Non-blocking 0xC0/0xC1 (UART 0x57/0x58/0x59) framing constants for IAMT.
/// Master v1.1.1 computes smulbb(frames, rows) * u8(cols) * 3, flushing in 147-byte blocks.
pub const C0_LIVE_ROWS: u8 = 49;
pub const C0_LIVE_FPS: u8 = 0x80;
pub const C0_BLOCK_BYTES: usize = 147;

/// Return `(frames, fps, rows, cols, padded_len)` for non-blocking `0xC0`/`0xC1` IAMT transfer.
pub fn compute_c0_dims(total_len: usize) -> Result<(u8, u8, u8, u8, usize), &'static str> {
    if total_len == 0 {
        return Err("Invalid IAMT payload length: 0");
    }
    let blocks = total_len.div_ceil(C0_BLOCK_BYTES);
    let (frames, cols) = if blocks <= 255 {
        (1usize, blocks)
    } else {
        let f = blocks.div_ceil(255);
        let c = blocks.div_ceil(f);
        (f, c)
    };
    if !(1..=127).contains(&frames) || !(1..=255).contains(&cols) {
        return Err("IAMT size exceeds 0xC0 dimensions");
    }
    let padded_len = frames * cols * C0_BLOCK_BYTES;
    Ok((frames as u8, C0_LIVE_FPS, C0_LIVE_ROWS, cols as u8, padded_len))
}

const CRC16_TABLE: [u16; 256] = {
    let mut table = [0u16; 256];
    let mut i = 0usize;
    while i < 256 {
        let mut c = (i as u16) << 8;
        let mut j = 0;
        while j < 8 {
            if (c & 0x8000) != 0 {
                c = (c << 1) ^ 0x1021;
            } else {
                c <<= 1;
            }
            j += 1;
        }
        table[i] = c;
        i += 1;
    }
    table
};

/// CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, "123456789" -> 0x29B1).
pub fn crc16_ccitt_false(data: &[u8]) -> u16 {
    let mut crc = 0xFFFFu16;
    for &b in data {
        let idx = (((crc >> 8) as u8) ^ b) as usize;
        crc = (crc << 8) ^ CRC16_TABLE[idx];
    }
    crc
}

/// Build the 12-byte little-endian inner IAMT header + payload protected by CRC-16.
pub fn build_inner_packet(
    x: u16,
    y: u16,
    w: u16,
    h: u16,
    op: u8,
    seq: u8,
    payload: &[u8],
) -> Vec<u8> {
    let mut hdr10 = [0u8; 10];
    hdr10[0..2].copy_from_slice(&x.to_le_bytes());
    hdr10[2..4].copy_from_slice(&y.to_le_bytes());
    hdr10[4..6].copy_from_slice(&w.to_le_bytes());
    hdr10[6..8].copy_from_slice(&h.to_le_bytes());
    hdr10[8] = op;
    hdr10[9] = seq;

    let mut crc_input = Vec::with_capacity(10 + payload.len());
    crc_input.extend_from_slice(&hdr10);
    crc_input.extend_from_slice(payload);
    let crc = crc16_ccitt_false(&crc_input);

    let mut out = Vec::with_capacity(LIVE_HDR_BYTES + payload.len());
    out.extend_from_slice(&hdr10);
    out.extend_from_slice(&crc.to_le_bytes());
    out.extend_from_slice(payload);
    out
}

/// Wrap an inner IAMT packet inside the 20-byte outer header expected by Master v1.1.1.
pub fn build_iamt_file(inner: &[u8], hdr_u16: u16, outer_w: u16, outer_h: u16) -> Vec<u8> {
    assert!(outer_w > 0 && outer_h > 0, "outer_w and outer_h must be non-zero");
    let total_size = (20 + inner.len()) as u32;
    let mut out = Vec::with_capacity(20 + inner.len());
    out.extend_from_slice(b"IAMT");
    out.extend_from_slice(&20u16.to_le_bytes());
    out.extend_from_slice(&20u16.to_le_bytes());
    out.extend_from_slice(&total_size.to_le_bytes());
    out.extend_from_slice(&outer_w.to_le_bytes());
    out.extend_from_slice(&outer_h.to_le_bytes());
    out.extend_from_slice(&hdr_u16.to_le_bytes());
    out.extend_from_slice(&0u16.to_le_bytes());
    out.extend_from_slice(inner);
    out
}

/// Convert packed 320x172 RGB24 bytes into little-endian RGB565 using truncation.
pub fn rgb24_to_rgb565_le(rgb: &[u8]) -> Vec<u8> {
    assert_eq!(rgb.len(), FRAME_RGB24_BYTES, "expected 320x172 RGB24 buffer");
    let mut out = vec![0u8; LIVE_CANVAS_BYTES];
    for i in 0..(LCD_WIDTH_USIZE * LCD_HEIGHT_USIZE) {
        let r = rgb[i * 3] as u16;
        let g = rgb[i * 3 + 1] as u16;
        let b = rgb[i * 3 + 2] as u16;
        let pix = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3);
        out[i * 2] = (pix & 0xFF) as u8;
        out[i * 2 + 1] = (pix >> 8) as u8;
    }
    out
}

/// Convert packed 320x172 RGB24 bytes into RGBA32 for GUI display.
pub fn rgb24_to_rgba32(rgb: &[u8]) -> Vec<u8> {
    let pixels = rgb.len() / 3;
    let mut out = Vec::with_capacity(pixels * 4);
    for chunk in rgb.chunks_exact(3) {
        out.push(chunk[0]);
        out.push(chunk[1]);
        out.push(chunk[2]);
        out.push(255);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn crc16_check_vector() {
        assert_eq!(crc16_ccitt_false(b"123456789"), 0x29B1);
    }

    #[test]
    fn iamt_outer_header_invariants() {
        let inner = build_inner_packet(0, 0, 0, 0, OP_HEARTBEAT, 7, &[]);
        assert_eq!(inner.len(), 12);
        let file = build_iamt_file(&inner, 0, OUTER_W, OUTER_H);
        assert_eq!(&file[0..4], b"IAMT");
        assert_eq!(u16::from_le_bytes([file[4], file[5]]), 20);
        assert_eq!(u16::from_le_bytes([file[6], file[7]]), 20);
        assert_eq!(u32::from_le_bytes([file[8], file[9], file[10], file[11]]), 32);
        assert_eq!(u16::from_le_bytes([file[12], file[13]]), 320);
        assert_eq!(u16::from_le_bytes([file[14], file[15]]), 173);
        assert_eq!(u16::from_le_bytes([file[16], file[17]]), 0);
        assert_eq!(u16::from_le_bytes([file[18], file[19]]), 0);
    }

    #[test]
    fn rgb565_truncation_matches_spec() {
        let mut rgb = vec![0u8; FRAME_RGB24_BYTES];
        // Pure red pixel (255,0,0) -> 0xF800 LE = [0x00, 0xF8]
        rgb[0] = 255;
        // Pure green pixel (0,255,0) -> 0x07E0 LE = [0xE0, 0x07]
        rgb[4] = 255;
        // Pure blue pixel (0,0,255) -> 0x001F LE = [0x1F, 0x00]
        rgb[8] = 255;
        let out = rgb24_to_rgb565_le(&rgb);
        assert_eq!(&out[0..2], &[0x00, 0xF8]);
        assert_eq!(&out[2..4], &[0xE0, 0x07]);
        assert_eq!(&out[4..6], &[0x1F, 0x00]);
    }

    #[test]
    fn c0_dims_bounds_and_alignment() {
        let (f1, fps1, rows1, cols1, pad1) = compute_c0_dims(32).unwrap();
        assert_eq!((f1, fps1, rows1, cols1, pad1), (1, 0x80, 49, 1, 147));

        let (f2, fps2, rows2, cols2, pad2) = compute_c0_dims(5000).unwrap();
        assert_eq!((f2, fps2, rows2), (1, 0x80, 49));
        assert!(pad2 >= 5000 && pad2 % C0_BLOCK_BYTES == 0);
        assert_eq!(pad2, (f2 as usize) * (cols2 as usize) * C0_BLOCK_BYTES);

        let max_valid = 20 + LIVE_STAGING_SIZE;
        let (f3, fps3, rows3, cols3, pad3) = compute_c0_dims(max_valid).unwrap();
        assert_eq!((fps3, rows3), (0x80, 49));
        assert!((1..=127).contains(&f3) && (1..=255).contains(&cols3));
        assert!(pad3 >= max_valid && pad3 % C0_BLOCK_BYTES == 0);
        assert_eq!(pad3, (f3 as usize) * (cols3 as usize) * C0_BLOCK_BYTES);

        assert!(compute_c0_dims(0).is_err());
        assert!(compute_c0_dims(128 * 255 * C0_BLOCK_BYTES).is_err());
    }
}
