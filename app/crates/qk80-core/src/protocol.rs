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
pub const CDC_ERR_FLAG: u8 = 0xEE;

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
}
