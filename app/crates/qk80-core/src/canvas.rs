//! High-level 320x172 live display stream with dirty-rect diffing and raw/LZO1X selection.

use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

use crate::lzo1x::lzo1x_compress;
use crate::protocol::{
    build_inner_packet, rgb24_to_rgb565_le, LCD_HEIGHT, LCD_HEIGHT_USIZE, LCD_WIDTH,
    LCD_WIDTH_USIZE, LIVE_HDR_BYTES, LIVE_STAGING_SIZE, OP_DISCONNECT, OP_HEARTBEAT, OP_LZO1X,
    OP_RAW, OP_STANDBY_CFG,
};
use crate::transport::{LiveTransport, TransportError};

const ROW_BYTES: usize = LCD_WIDTH_USIZE * 2;

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct StreamStats {
    pub frames_pushed: u64,
    pub frames_skipped: u64,
    #[serde(default)]
    pub keyframes: u64,
    pub lzo_frames: u64,
    pub raw_frames: u64,
    pub heartbeats: u64,
    pub standby_updates: u64,
    pub disconnects: u64,
    pub raw_rect_bytes_total: u64,
    pub wire_bytes_total: u64,
}

#[derive(Debug, Clone)]
pub struct PushInfo {
    pub rect: (u16, u16, u16, u16),
    pub op: u8,
    pub raw_bytes: usize,
    pub wire_bytes: usize,
    pub seq: u8,
}

fn compute_dirty_rect(prev: &[u8], curr: &[u8]) -> Option<(u16, u16, u16, u16)> {
    if prev == curr {
        return None;
    }

    let mut y_min = LCD_HEIGHT_USIZE;
    let mut y_max = 0usize;
    let mut dirty_rows = Vec::new();
    for y in 0..LCD_HEIGHT_USIZE {
        let s = y * ROW_BYTES;
        let e = s + ROW_BYTES;
        if prev[s..e] != curr[s..e] {
            if y < y_min {
                y_min = y;
            }
            y_max = y;
            dirty_rows.push(y);
        }
    }
    if dirty_rows.is_empty() {
        return None;
    }

    let mut x_min = LCD_WIDTH_USIZE;
    let mut x_max = 0usize;
    for y in dirty_rows {
        let base = y * ROW_BYTES;
        let row_p = &prev[base..base + ROW_BYTES];
        let row_c = &curr[base..base + ROW_BYTES];

        if x_min > 0 {
            for x in 0..x_min {
                let o = x * 2;
                if row_p[o] != row_c[o] || row_p[o + 1] != row_c[o + 1] {
                    x_min = x;
                    break;
                }
            }
        }
        if x_max < LCD_WIDTH_USIZE - 1 {
            for x in (x_max..LCD_WIDTH_USIZE).rev() {
                let o = x * 2;
                if row_p[o] != row_c[o] || row_p[o + 1] != row_c[o + 1] {
                    x_max = x;
                    break;
                }
            }
        }
        if x_min == 0 && x_max == LCD_WIDTH_USIZE - 1 {
            break;
        }
    }

    Some((
        x_min as u16,
        y_min as u16,
        (x_max - x_min + 1) as u16,
        (y_max - y_min + 1) as u16,
    ))
}

fn extract_rect(fb: &[u8], x: u16, y: u16, w: u16, h: u16) -> Vec<u8> {
    if x == 0 && w == LCD_WIDTH {
        let s = (y as usize) * ROW_BYTES;
        let e = s + (h as usize) * ROW_BYTES;
        return fb[s..e].to_vec();
    }
    let row_len = (w as usize) * 2;
    let mut out = vec![0u8; row_len * (h as usize)];
    for r in 0..(h as usize) {
        let src = (((y as usize) + r) * LCD_WIDTH_USIZE + (x as usize)) * 2;
        let dst = r * row_len;
        out[dst..dst + row_len].copy_from_slice(&fb[src..src + row_len]);
    }
    out
}

pub struct LiveCanvas<T: LiveTransport> {
    pub transport: T,
    pub prefer_lzo: bool,
    pub keyframe_interval: Option<Duration>,
    pub full_rect_threshold: f32,
    pub stats: StreamStats,
    prev_fb: Option<Vec<u8>>,
    last_full_t: Option<Instant>,
    seq: u8,
}

impl<T: LiveTransport> LiveCanvas<T> {
    pub fn new(transport: T) -> Self {
        Self {
            transport,
            prefer_lzo: true,
            keyframe_interval: Some(Duration::from_secs(5)),
            full_rect_threshold: 0.35,
            stats: StreamStats::default(),
            prev_fb: None,
            last_full_t: None,
            seq: 0,
        }
    }

    pub fn reset_cache(&mut self) {
        self.prev_fb = None;
        self.last_full_t = None;
    }

    fn next_seq(&mut self) -> u8 {
        let s = self.seq;
        self.seq = self.seq.wrapping_add(1);
        s
    }

    pub fn push_rgb24(
        &mut self,
        rgb: &[u8],
        force_full: bool,
    ) -> Result<Option<PushInfo>, TransportError> {
        let curr_fb = rgb24_to_rgb565_le(rgb);
        let keyframe_due = self
            .keyframe_interval
            .zip(self.last_full_t)
            .map(|(iv, t)| t.elapsed() >= iv)
            .unwrap_or(false);
        let rect = match &self.prev_fb {
            None => (0, 0, LCD_WIDTH, LCD_HEIGHT),
            Some(_) if force_full || keyframe_due => (0, 0, LCD_WIDTH, LCD_HEIGHT),
            Some(prev) => match compute_dirty_rect(prev, &curr_fb) {
                Some(r) => {
                    let threshold_px = ((LCD_WIDTH_USIZE * LCD_HEIGHT_USIZE) as f32
                        * self.full_rect_threshold) as usize;
                    if self.full_rect_threshold > 0.0
                        && (r.2 as usize) * (r.3 as usize) >= threshold_px
                    {
                        (0, 0, LCD_WIDTH, LCD_HEIGHT)
                    } else {
                        r
                    }
                }
                None => {
                    self.stats.frames_skipped += 1;
                    return Ok(None);
                }
            },
        };

        let (mut x, y, mut w, h) = rect;
        let mut raw_rect = extract_rect(&curr_fb, x, y, w, h);
        let mut raw_len = raw_rect.len();

        let mut op = OP_RAW;
        let mut payload = raw_rect.clone();
        let mut hdr_u16 = 0u16;

        if self.prefer_lzo && raw_len > 0 {
            let comp = lzo1x_compress(&raw_rect);
            let comp_len = comp.len();
            if comp_len < raw_len && LIVE_HDR_BYTES + comp_len <= LIVE_STAGING_SIZE {
                if w == LCD_WIDTH {
                    op = OP_LZO1X;
                    payload = comp;
                    hdr_u16 = comp_len as u16;
                } else {
                    // Partial rects decompress into the 4-byte-aligned staging buffer tail
                    let tmp_off = (LIVE_HDR_BYTES + comp_len + 3) & !3;
                    if tmp_off + raw_len <= LIVE_STAGING_SIZE {
                        op = OP_LZO1X;
                        payload = comp;
                        hdr_u16 = comp_len as u16;
                    } else {
                        let full_raw = extract_rect(&curr_fb, 0, y, LCD_WIDTH, h);
                        let full_comp = lzo1x_compress(&full_raw);
                        if full_comp.len() < raw_len
                            && LIVE_HDR_BYTES + full_comp.len() <= LIVE_STAGING_SIZE
                        {
                            x = 0;
                            w = LCD_WIDTH;
                            raw_rect = full_raw;
                            raw_len = raw_rect.len();
                            hdr_u16 = full_comp.len() as u16;
                            op = OP_LZO1X;
                            payload = full_comp;
                        }
                    }
                }
            }
        }

        let seq = self.next_seq();
        let inner = build_inner_packet(x, y, w, h, op, seq, &payload);
        self.transport.send_iamt(&inner, hdr_u16)?;

        self.prev_fb = Some(curr_fb);
        if (x, y, w, h) == (0, 0, LCD_WIDTH, LCD_HEIGHT) {
            self.last_full_t = Some(Instant::now());
            self.stats.keyframes += 1;
        }
        self.stats.frames_pushed += 1;
        self.stats.raw_rect_bytes_total += raw_len as u64;
        self.stats.wire_bytes_total += inner.len() as u64;
        if op == OP_LZO1X {
            self.stats.lzo_frames += 1;
        } else {
            self.stats.raw_frames += 1;
        }

        Ok(Some(PushInfo {
            rect: (x, y, w, h),
            op,
            raw_bytes: raw_len,
            wire_bytes: inner.len(),
            seq,
        }))
    }

    pub fn heartbeat(&mut self) -> Result<(), TransportError> {
        let seq = self.next_seq();
        let inner = build_inner_packet(0, 0, 0, 0, OP_HEARTBEAT, seq, &[]);
        self.transport.send_iamt(&inner, 0)?;
        self.stats.heartbeats += 1;
        self.stats.wire_bytes_total += inner.len() as u64;
        Ok(())
    }

    pub fn set_standby(&mut self, text: &str, timeout_s: u16) -> Result<(), TransportError> {
        let clamped_timeout = timeout_s.clamp(1, 3600);
        let ascii: Vec<u8> = text
            .bytes()
            .map(|b| if b.is_ascii() && b >= 0x20 { b } else { b'?' })
            .take(62)
            .collect();
        let mut payload = Vec::with_capacity(2 + ascii.len());
        payload.extend_from_slice(&clamped_timeout.to_le_bytes());
        payload.extend_from_slice(&ascii);

        let seq = self.next_seq();
        let inner = build_inner_packet(0, 0, 0, 0, OP_STANDBY_CFG, seq, &payload);
        self.transport.send_iamt(&inner, payload.len() as u16)?;
        self.stats.standby_updates += 1;
        self.stats.wire_bytes_total += inner.len() as u64;
        Ok(())
    }

    pub fn disconnect(&mut self) -> Result<(), TransportError> {
        let seq = self.next_seq();
        let inner = build_inner_packet(0, 0, 0, 0, OP_DISCONNECT, seq, &[]);
        self.transport.send_iamt(&inner, 0)?;
        self.prev_fb = None;
        self.last_full_t = None;
        self.stats.disconnects += 1;
        self.stats.wire_bytes_total += inner.len() as u64;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::protocol::{crc16_ccitt_false, FRAME_RGB24_BYTES};

    struct MockTransport {
        sent: Vec<(Vec<u8>, u16)>,
    }

    impl LiveTransport for MockTransport {
        fn send_iamt(&mut self, inner: &[u8], hdr_u16: u16) -> Result<(), TransportError> {
            self.sent.push((inner.to_vec(), hdr_u16));
            Ok(())
        }
    }

    #[test]
    fn dirty_rect_and_dedup() {
        let mock = MockTransport { sent: Vec::new() };
        let mut canvas = LiveCanvas::new(mock);

        let mut frame = vec![10u8; FRAME_RGB24_BYTES];
        let p1 = canvas.push_rgb24(&frame, false).unwrap().unwrap();
        assert_eq!(p1.rect, (0, 0, 320, 172));
        assert_eq!(p1.op, OP_LZO1X);

        let p_dup = canvas.push_rgb24(&frame, false).unwrap();
        assert!(p_dup.is_none());

        // Change a tiny 4x3 patch at (100, 50)
        for dy in 0..3 {
            for dx in 0..4 {
                let idx = ((50 + dy) * LCD_WIDTH_USIZE + (100 + dx)) * 3;
                frame[idx] = 250;
                frame[idx + 1] = 20;
                frame[idx + 2] = 20;
            }
        }
        let p2 = canvas.push_rgb24(&frame, false).unwrap().unwrap();
        assert_eq!(p2.rect, (100, 50, 4, 3));

        canvas.set_standby("Testing", 15).unwrap();
        canvas.heartbeat().unwrap();
        canvas.disconnect().unwrap();

        let expected_ops = [OP_LZO1X, p2.op, OP_STANDBY_CFG, OP_HEARTBEAT, OP_DISCONNECT];
        assert_eq!(canvas.transport.sent.len(), expected_ops.len());
        for ((inner, _), &exp_op) in canvas.transport.sent.iter().zip(expected_ops.iter()) {
            assert_eq!(inner[8], exp_op);
            let crc_rx = u16::from_le_bytes([inner[10], inner[11]]);
            let mut body = Vec::with_capacity(inner.len() - 2);
            body.extend_from_slice(&inner[0..10]);
            body.extend_from_slice(&inner[12..]);
            assert_eq!(crc_rx, crc16_ccitt_false(&body));
        }
    }

    #[test]
    fn keyframe_interval_refreshes_static_frame() {
        let mock = MockTransport { sent: Vec::new() };
        let mut canvas = LiveCanvas::new(mock);
        canvas.keyframe_interval = Some(Duration::from_millis(40));

        let frame = vec![10u8; FRAME_RGB24_BYTES];
        let p1 = canvas.push_rgb24(&frame, false).unwrap().unwrap();
        assert_eq!(p1.rect, (0, 0, LCD_WIDTH, LCD_HEIGHT));
        assert!(canvas.push_rgb24(&frame, false).unwrap().is_none());

        std::thread::sleep(Duration::from_millis(55));
        let p_kf = canvas.push_rgb24(&frame, false).unwrap().unwrap();
        assert_eq!(p_kf.rect, (0, 0, LCD_WIDTH, LCD_HEIGHT));
        assert_eq!(canvas.stats.keyframes, 2);
    }

    #[test]
    fn full_rect_threshold_and_reset_cache() {
        let mock = MockTransport { sent: Vec::new() };
        let mut canvas = LiveCanvas::new(mock);
        canvas.keyframe_interval = None;
        canvas.full_rect_threshold = 0.35;

        let base = vec![10u8; FRAME_RGB24_BYTES];
        let mut small = base.clone();
        for dy in 0..4 {
            for dx in 0..5 {
                let idx = ((10 + dy) * LCD_WIDTH_USIZE + (10 + dx)) * 3;
                small[idx] = 240;
            }
        }
        let mut large = base.clone();
        for dy in 20..140 {
            for dx in 0..240 {
                let idx = (dy * LCD_WIDTH_USIZE + dx) * 3;
                large[idx + 2] = 255;
            }
        }

        let p0 = canvas.push_rgb24(&base, false).unwrap().unwrap();
        let p_small = canvas.push_rgb24(&small, false).unwrap().unwrap();
        let p_large = canvas.push_rgb24(&large, false).unwrap().unwrap();
        assert!(canvas.push_rgb24(&large, false).unwrap().is_none());
        canvas.reset_cache();
        let p_reset = canvas.push_rgb24(&large, false).unwrap().unwrap();

        assert_eq!(p0.rect, (0, 0, LCD_WIDTH, LCD_HEIGHT));
        assert_eq!(p_small.rect, (10, 10, 5, 4));
        assert_eq!(p_large.rect, (0, 0, LCD_WIDTH, LCD_HEIGHT));
        assert_eq!(p_reset.rect, (0, 0, LCD_WIDTH, LCD_HEIGHT));
        assert_eq!(canvas.stats.keyframes, 3);
    }
}
