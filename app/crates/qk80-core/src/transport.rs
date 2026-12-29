//! USB CDC serial transport implementing Master v1.1.1's non-blocking 0xC0/0xC1
//! and legacy 0xE0/0xE1/0xE2 IAMT relays.

use std::io::{Read, Write};
use std::time::Duration;

use serde::{Deserialize, Serialize};
use serialport::{SerialPort, SerialPortType};
use thiserror::Error;

use crate::protocol::{
    build_iamt_file, compute_c0_dims, CDC_BAUD, CDC_CHUNK, CDC_ERR_FLAG, CDC_FILE_BUFFER,
    CDC_FILE_CANCEL, CDC_FILE_INFO, CDC_MATRIX_BUFFER, CDC_MATRIX_CHUNK, CDC_MATRIX_INFO,
    CDC_PACKET_SIZE, OUTER_H, OUTER_W, PRODUCT_ID, VENDOR_ID,
};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum CdcChannel {
    #[default]
    C0,
    E0,
}

#[derive(Debug, Error)]
pub enum TransportError {
    #[error("QK80 MK2 keyboard not found (VID 0x{VENDOR_ID:04X} / PID 0x{PRODUCT_ID:04X})")]
    DeviceNotFound,
    #[error("Serial error: {0}")]
    Serial(#[from] serialport::Error),
    #[error("I/O error: {0}")]
    Io(#[from] std::io::Error),
    #[error("CDC response short ({0} bytes)")]
    ShortResponse(usize),
    #[error("IAMT header rejected by keyboard (0xEE)")]
    HeaderRejected,
    #[error("Bad CDC echo at offset {0}")]
    BadEcho(usize),
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DetectedPort {
    pub name: String,
    pub description: String,
    pub is_qk80: bool,
}

pub fn list_serial_ports() -> Vec<DetectedPort> {
    let mut out = Vec::new();
    if let Ok(ports) = serialport::available_ports() {
        for p in ports {
            let (desc, is_qk80) = match p.port_type {
                SerialPortType::UsbPort(info) => {
                    let match_id = info.vid == VENDOR_ID && info.pid == PRODUCT_ID;
                    let label = info
                        .product
                        .unwrap_or_else(|| format!("USB {:04X}:{:04X}", info.vid, info.pid));
                    (label, match_id)
                }
                _ => ("Serial Port".to_string(), false),
            };
            out.push(DetectedPort {
                name: p.port_name,
                description: desc,
                is_qk80,
            });
        }
    }
    out.sort_by(|a, b| b.is_qk80.cmp(&a.is_qk80).then_with(|| a.name.cmp(&b.name)));
    out
}

pub trait LiveTransport {
    fn send_iamt(&mut self, inner: &[u8], hdr_u16: u16) -> Result<(), TransportError>;
}

/// Core 0xE0/0xE1 framing logic shared between real `serialport` handles and unit-test stubs.
fn send_iamt_e0_over_io<IO: Read + Write>(
    io: &mut IO,
    inner: &[u8],
    hdr_u16: u16,
) -> Result<(), TransportError> {
    let data = build_iamt_file(inner, hdr_u16, OUTER_W, OUTER_H);
    let hdr = &data[0..20];

    write_packet(io, CDC_FILE_INFO, hdr)?;
    let resp = read_response(io)?;
    if resp[21] == CDC_ERR_FLAG {
        return Err(TransportError::HeaderRejected);
    }
    let flow = resp[22] != 0;

    let res = (|| -> Result<(), TransportError> {
        // CRITICAL Master v1.1.1 quirk: send the 20-byte outer header ALONE in the
        // first 0xE1 packet (offset = 0, len = 20) so tiny op=0x02/0x03 packets commit.
        let mut first_args = Vec::with_capacity(5 + hdr.len());
        first_args.extend_from_slice(&0u32.to_be_bytes());
        first_args.push(hdr.len() as u8);
        first_args.extend_from_slice(hdr);
        write_packet(io, CDC_FILE_BUFFER, &first_args)?;
        if flow {
            let r = read_response(io)?;
            if !echo_ok(&r, CDC_FILE_BUFFER, &first_args) {
                return Err(TransportError::BadEcho(0));
            }
        }

        let mut off = 20usize;
        while off < data.len() {
            let end = (off + CDC_CHUNK).min(data.len());
            let chunk = &data[off..end];
            let mut args = Vec::with_capacity(5 + chunk.len());
            args.extend_from_slice(&(off as u32).to_be_bytes());
            args.push(chunk.len() as u8);
            args.extend_from_slice(chunk);
            write_packet(io, CDC_FILE_BUFFER, &args)?;
            if flow {
                let r = read_response(io)?;
                if !echo_ok(&r, CDC_FILE_BUFFER, &args) {
                    return Err(TransportError::BadEcho(off));
                }
            }
            off = end;
        }
        Ok(())
    })();

    if res.is_err() {
        let _ = write_packet(io, CDC_FILE_CANCEL, &[]);
    }
    res
}

fn write_packet<W: Write>(w: &mut W, cmd: u8, args: &[u8]) -> Result<(), TransportError> {
    let mut pkt = [0u8; CDC_PACKET_SIZE];
    pkt[0] = cmd;
    pkt[1..1 + args.len()].copy_from_slice(args);
    w.write_all(&pkt)?;
    let _ = w.flush();
    Ok(())
}

fn read_response<R: Read>(r: &mut R) -> Result<[u8; CDC_PACKET_SIZE], TransportError> {
    let mut buf = [0u8; CDC_PACKET_SIZE];
    let mut got = 0usize;
    while got < CDC_PACKET_SIZE {
        match r.read(&mut buf[got..]) {
            Ok(0) => return Err(TransportError::ShortResponse(got)),
            Ok(n) => got += n,
            Err(e) if e.kind() == std::io::ErrorKind::Interrupted => continue,
            Err(e) => return Err(TransportError::Io(e)),
        }
    }
    Ok(buf)
}

fn echo_ok(resp: &[u8; CDC_PACKET_SIZE], cmd: u8, args: &[u8]) -> bool {
    resp[0] == cmd && &resp[1..1 + args.len()] == args
}

/// Non-blocking 0xC0/0xC1 framing logic (Master v1.1.1 never sets upload-lock 0x2000D4A5).
fn send_iamt_c0_over_io<IO: Read + Write>(
    io: &mut IO,
    inner: &[u8],
    hdr_u16: u16,
) -> Result<(), TransportError> {
    let mut data = build_iamt_file(inner, hdr_u16, OUTER_W, OUTER_H);
    let (frames, fps, rows, cols, padded_len) =
        compute_c0_dims(data.len()).map_err(|_| TransportError::HeaderRejected)?;
    data.resize(padded_len, 0);

    write_packet(io, CDC_MATRIX_INFO, &[frames, fps, rows, cols])?;
    let resp = read_response(io)?;
    if resp[5] == CDC_ERR_FLAG {
        return Err(TransportError::HeaderRejected);
    }
    let flow = resp[6] != 0;

    let mut off = 0usize;
    while off < padded_len {
        let end = (off + CDC_MATRIX_CHUNK).min(padded_len);
        let chunk = &data[off..end];
        let mut args = Vec::with_capacity(5 + chunk.len());
        args.extend_from_slice(&(off as u32).to_be_bytes());
        args.push(chunk.len() as u8);
        args.extend_from_slice(chunk);
        write_packet(io, CDC_MATRIX_BUFFER, &args)?;
        if flow {
            let r = read_response(io)?;
            if !echo_ok(&r, CDC_MATRIX_BUFFER, &args) {
                return Err(TransportError::BadEcho(off));
            }
        }
        off = end;
    }
    Ok(())
}

pub struct CdcTransport {
    pub port_name: String,
    pub channel: CdcChannel,
    port: Box<dyn SerialPort>,
}

impl CdcTransport {
    pub fn open(port: Option<&str>) -> Result<Self, TransportError> {
        Self::open_with_channel(port, CdcChannel::C0)
    }

    pub fn open_with_channel(
        port: Option<&str>,
        channel: CdcChannel,
    ) -> Result<Self, TransportError> {
        let resolved = match port.filter(|s| !s.trim().is_empty()) {
            Some(name) => name.to_string(),
            None => list_serial_ports()
                .into_iter()
                .find(|p| p.is_qk80)
                .map(|p| p.name)
                .ok_or(TransportError::DeviceNotFound)?,
        };

        let mut sp = serialport::new(&resolved, CDC_BAUD)
            .data_bits(serialport::DataBits::Eight)
            .parity(serialport::Parity::None)
            .stop_bits(serialport::StopBits::One)
            .flow_control(serialport::FlowControl::None)
            .timeout(Duration::from_millis(2000))
            .open()?;
        // USB CDC-ACM (nRF52840) expects DTR/RTS asserted like pyserial defaults
        let _ = sp.write_data_terminal_ready(true);
        let _ = sp.write_request_to_send(true);
        std::thread::sleep(Duration::from_millis(200));
        Ok(Self {
            port_name: resolved,
            channel,
            port: sp,
        })
    }

    pub fn cancel(&mut self) {
        let _ = write_packet(&mut self.port, CDC_FILE_CANCEL, &[]);
    }
}

impl LiveTransport for CdcTransport {
    fn send_iamt(&mut self, inner: &[u8], hdr_u16: u16) -> Result<(), TransportError> {
        match self.channel {
            CdcChannel::C0 => send_iamt_c0_over_io(&mut self.port, inner, hdr_u16),
            CdcChannel::E0 => send_iamt_e0_over_io(&mut self.port, inner, hdr_u16),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::protocol::{build_inner_packet, OP_HEARTBEAT};
    use std::collections::VecDeque;

    struct FakeMasterIo {
        flow: bool,
        e1_packets: Vec<(u32, u8, Vec<u8>)>,
        resp_queue: VecDeque<[u8; 64]>,
        cancels: usize,
        c0_dims: Option<(u8, u8, u8, u8)>,
        c1_packets: Vec<(u32, u8, Vec<u8>)>,
        last_hdr: Vec<u8>,
        assembled: Vec<u8>,
    }

    impl FakeMasterIo {
        fn new(flow: bool) -> Self {
            Self {
                flow,
                e1_packets: Vec::new(),
                resp_queue: VecDeque::new(),
                cancels: 0,
                c0_dims: None,
                c1_packets: Vec::new(),
                last_hdr: Vec::new(),
                assembled: Vec::new(),
            }
        }
    }

    impl Write for FakeMasterIo {
        fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
            assert_eq!(buf.len(), 64);
            match buf[0] {
                0xE0 => {
                    self.last_hdr = buf[1..21].to_vec();
                    let mut resp = [0u8; 64];
                    resp[0] = 0xE0;
                    resp[22] = if self.flow { 1 } else { 0 };
                    self.resp_queue.push_back(resp);
                }
                0xE1 => {
                    let off = u32::from_be_bytes([buf[1], buf[2], buf[3], buf[4]]);
                    let ln = buf[5];
                    let chunk = buf[6..6 + ln as usize].to_vec();
                    self.e1_packets.push((off, ln, chunk.clone()));
                    if off as usize == self.assembled.len() {
                        self.assembled.extend_from_slice(&chunk);
                    }
                    if self.flow {
                        let mut resp = [0u8; 64];
                        resp[..6 + ln as usize].copy_from_slice(&buf[..6 + ln as usize]);
                        self.resp_queue.push_back(resp);
                    }
                }
                0xE2 => {
                    self.cancels += 1;
                }
                0xC0 => {
                    self.c0_dims = Some((buf[1], buf[2], buf[3], buf[4]));
                    self.assembled.clear();
                    self.c1_packets.clear();
                    let mut resp = [0u8; 64];
                    resp[0] = 0xC0;
                    resp[5] = 0;
                    resp[6] = if self.flow { 1 } else { 0 };
                    self.resp_queue.push_back(resp);
                }
                0xC1 => {
                    let off = u32::from_be_bytes([buf[1], buf[2], buf[3], buf[4]]);
                    let ln = buf[5];
                    let chunk = buf[6..6 + ln as usize].to_vec();
                    self.c1_packets.push((off, ln, chunk.clone()));
                    if off as usize == self.assembled.len() {
                        self.assembled.extend_from_slice(&chunk);
                    }
                    if self.flow {
                        let mut resp = [0u8; 64];
                        resp[..6 + ln as usize].copy_from_slice(&buf[..6 + ln as usize]);
                        self.resp_queue.push_back(resp);
                    }
                }
                other => panic!("unexpected cmd 0x{other:02X}"),
            }
            Ok(buf.len())
        }
        fn flush(&mut self) -> std::io::Result<()> {
            Ok(())
        }
    }

    impl Read for FakeMasterIo {
        fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
            let pkt = self.resp_queue.pop_front().expect("no queued response");
            buf[..64].copy_from_slice(&pkt);
            Ok(64)
        }
    }

    #[test]
    fn isolates_20_byte_outer_header_in_first_e1_packet() {
        let mut fake = FakeMasterIo::new(true);
        let inner = build_inner_packet(0, 0, 0, 0, OP_HEARTBEAT, 1, &[]);
        send_iamt_e0_over_io(&mut fake, &inner, 0).unwrap();

        assert_eq!(fake.cancels, 0);
        assert!(fake.e1_packets.len() >= 2);
        assert_eq!(fake.e1_packets[0].0, 0);
        assert_eq!(fake.e1_packets[0].1, 20);
        assert_eq!(fake.e1_packets[0].2, fake.last_hdr);
        assert_eq!(fake.e1_packets[1].0, 20);
        assert_eq!(fake.e1_packets[1].1, 12);
        assert_eq!(&fake.assembled[20..], inner.as_slice());
    }

    #[test]
    fn c0_streams_without_echo_when_flow_is_zero() {
        let mut fake = FakeMasterIo::new(false);
        let inner = build_inner_packet(0, 0, 0, 0, OP_HEARTBEAT, 3, &[]);
        send_iamt_c0_over_io(&mut fake, &inner, 0).unwrap();

        let (frames, fps, rows, cols) = fake.c0_dims.unwrap();
        assert_eq!((frames, fps, rows, cols), (1, 0x80, 49, 1));
        assert_eq!(fake.assembled.len(), 147);
        assert_eq!(&fake.assembled[0..4], b"IAMT");
        assert_eq!(&fake.assembled[20..20 + inner.len()], inner.as_slice());
        assert!(fake.assembled[20 + inner.len()..].iter().all(|&b| b == 0));
        assert!(fake.resp_queue.is_empty());
    }

    #[test]
    fn c0_verifies_echo_when_flow_is_one() {
        let mut fake = FakeMasterIo::new(true);
        let payload = vec![0x5Au8; 200];
        let inner = build_inner_packet(0, 0, 10, 10, 0x00, 9, &payload);
        send_iamt_c0_over_io(&mut fake, &inner, 0).unwrap();

        let (frames, fps, rows, cols) = fake.c0_dims.unwrap();
        assert_eq!((fps, rows), (0x80, 49));
        let expected_len = (frames as usize) * (cols as usize) * 147;
        assert_eq!(fake.assembled.len(), expected_len);
        assert_eq!(&fake.assembled[0..4], b"IAMT");
        assert_eq!(&fake.assembled[20..20 + inner.len()], inner.as_slice());
        assert!(fake.c1_packets.len() >= 4);
        assert!(fake.resp_queue.is_empty());
    }
}
