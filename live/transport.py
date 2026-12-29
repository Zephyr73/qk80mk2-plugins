"""Transports for streaming IAMT packets to QK80 MK2 (Emulator or USB CDC)."""

from __future__ import annotations

import struct
import time
from typing import Protocol

from .protocol import (
    C0_LIVE_FPS,
    C0_LIVE_ROWS,
    CDC_BAUD,
    CDC_CHUNK,
    CDC_ERR_FLAG,
    CDC_FILE_BUFFER,
    CDC_FILE_CANCEL,
    CDC_FILE_INFO,
    CDC_MATRIX_BUFFER,
    CDC_MATRIX_CHUNK,
    CDC_MATRIX_INFO,
    CDC_PACKET_SIZE,
    OUTER_H,
    OUTER_W,
    PRODUCT_ID,
    VENDOR_ID,
    build_iamt_file,
    compute_c0_dims,
)


def _be32(value: int) -> bytes:
    return struct.pack(">I", value & 0xFFFFFFFF)


class LiveTransport(Protocol):
    """Protocol implemented by both EmulatorTransport and CDCTransport."""

    def send_iamt(self, inner: bytes, *, hdr_u16: int = 0) -> None: ...
    def close(self) -> None: ...


class EmulatorTransport:
    """Routes IAMT packets directly into a QK80PLCEmulator instance."""

    def __init__(
        self,
        emu,
        *,
        pump_ms: int = 80,
        insns_per_step: int = 300_000,
    ) -> None:
        self.emu = emu
        self.pump_ms = pump_ms
        self.insns_per_step = insns_per_step
        self.packets_sent = 0
        self.bytes_sent = 0

    def send_iamt(self, inner: bytes, *, hdr_u16: int = 0) -> None:
        self.emu.send_iamt(
            inner,
            outer_w=OUTER_W,
            outer_h=OUTER_H,
            hdr_u16=hdr_u16,
        )
        self.packets_sent += 1
        self.bytes_sent += len(inner)
        if self.pump_ms > 0:
            self.emu.run_ms(
                self.pump_ms,
                step_ms=min(self.pump_ms, 50),
                insns_per_step=self.insns_per_step,
            )

    def close(self) -> None:
        pass


class CDCTransport:
    """USB CDC serial transport supporting Master v1.1.1's non-blocking 0xC0/0xC1 and legacy 0xE0/0xE1 relays."""

    def __init__(
        self,
        port: str | None = None,
        *,
        ser=None,
        baud: int = CDC_BAUD,
        timeout: float = 2.0,
        channel: str = "c0",
    ) -> None:
        if channel not in ("c0", "e0"):
            raise ValueError(f"Unsupported CDC channel: {channel!r} (expected 'c0' or 'e0')")
        self.port_name = port
        self.ser = ser
        self.baud = baud
        self.timeout = timeout
        self.channel = channel
        self._owns_serial = ser is None
        self.packets_sent = 0
        self.bytes_sent = 0

    def open(self) -> None:
        if self.ser is not None:
            return
        import serial
        from serial.tools import list_ports

        if not self.port_name:
            for p in list_ports.comports():
                if getattr(p, "vid", None) == VENDOR_ID and getattr(p, "pid", None) == PRODUCT_ID:
                    self.port_name = p.device
                    break
            if not self.port_name:
                raise RuntimeError(
                    f"QK80 MK2 serial port not found (VID/PID 0x{VENDOR_ID:04X}/0x{PRODUCT_ID:04X}). "
                    "Pass port='COMx'."
                )
        if "://" in self.port_name:
            self.ser = serial.serial_for_url(
                self.port_name,
                baudrate=self.baud,
                timeout=self.timeout,
                write_timeout=self.timeout,
            )
            self._owns_serial = True
            time.sleep(0.02)
            return
        self.ser = serial.Serial(
            self.port_name,
            self.baud,
            timeout=self.timeout,
            write_timeout=self.timeout,
        )
        self._owns_serial = True
        time.sleep(0.2)

    def close(self) -> None:
        if self._owns_serial and self.ser is not None and getattr(self.ser, "is_open", False):
            self.ser.close()

    def __enter__(self) -> CDCTransport:
        self.open()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> bool:
        self.close()
        return False

    def _write(self, cmd: int, args: bytes) -> None:
        packet = bytearray(CDC_PACKET_SIZE)
        packet[0] = cmd & 0xFF
        packet[1 : 1 + len(args)] = args
        self.ser.write(bytes(packet))
        if hasattr(self.ser, "flush"):
            self.ser.flush()

    def _read_response(self) -> bytes:
        resp = self.ser.read(CDC_PACKET_SIZE)
        if len(resp) != CDC_PACKET_SIZE:
            raise TimeoutError(f"CDC response short: {len(resp)} bytes")
        return resp

    def cancel(self) -> None:
        """Abort any in-progress transfer with CDC 0xE2."""
        for _ in range(2):
            try:
                self._write(CDC_FILE_CANCEL, b"")
                break
            except BaseException:
                continue

    @staticmethod
    def _echo_ok(resp: bytes, cmd: int, args: bytes) -> bool:
        return resp[0] == cmd and resp[1 : 1 + len(args)] == args

    def send_iamt_c0(self, inner: bytes, *, hdr_u16: int = 0) -> None:
        """Stream an IAMT packet over Master v1.1.1's non-blocking 0xC0/0xC1 channel."""
        if self.ser is None:
            self.open()
        data = build_iamt_file(inner, hdr_u16=hdr_u16, outer_w=OUTER_W, outer_h=OUTER_H)
        frames, fps, rows, cols, padded_len = compute_c0_dims(len(data))
        if fps != C0_LIVE_FPS or rows != C0_LIVE_ROWS:
            raise AssertionError("Unexpected 0xC0 live framing constants")
        padded = data.ljust(padded_len, b"\x00")

        self._write(CDC_MATRIX_INFO, bytes([frames, fps, rows, cols]))
        resp = self._read_response()
        if resp[5] == CDC_ERR_FLAG:
            raise RuntimeError("IAMT 0xC0 header rejected by keyboard (0xEE)")
        flow = bool(resp[6])

        for off in range(0, padded_len, CDC_MATRIX_CHUNK):
            chunk = padded[off : off + CDC_MATRIX_CHUNK]
            args = _be32(off) + bytes([len(chunk)]) + chunk
            self._write(CDC_MATRIX_BUFFER, args)
            if flow:
                r = self._read_response()
                if not self._echo_ok(r, CDC_MATRIX_BUFFER, args):
                    raise RuntimeError(f"bad CDC echo on 0xC1 at offset {off}")

        self.packets_sent += 1
        self.bytes_sent += len(inner)

    def send_iamt(self, inner: bytes, *, hdr_u16: int = 0) -> None:
        if self.channel == "c0":
            self.send_iamt_c0(inner, hdr_u16=hdr_u16)
            return
        if self.ser is None:
            self.open()
        data = build_iamt_file(inner, hdr_u16=hdr_u16, outer_w=OUTER_W, outer_h=OUTER_H)
        hdr = data[:20]

        self._write(CDC_FILE_INFO, hdr)
        resp = self._read_response()
        if resp[21] == CDC_ERR_FLAG:
            raise RuntimeError("IAMT header rejected by keyboard (0xEE)")
        flow = bool(resp[22])

        try:
            # Master v1.1.1 quirk (0x0002C9BE..0x0002C9DE): send the 20-byte outer header
            # alone as the first 0xE1 packet so Master strips it cleanly even for tiny
            # 12-byte heartbeats (op=0x03) and disconnects (op=0x02).
            first_args = _be32(0) + bytes([len(hdr)]) + hdr
            self._write(CDC_FILE_BUFFER, first_args)
            if flow:
                r = self._read_response()
                if not self._echo_ok(r, CDC_FILE_BUFFER, first_args):
                    raise RuntimeError("bad CDC echo on IAMT header packet")

            for off in range(20, len(data), CDC_CHUNK):
                chunk = data[off : off + CDC_CHUNK]
                args = _be32(off) + bytes([len(chunk)]) + chunk
                self._write(CDC_FILE_BUFFER, args)
                if flow:
                    r = self._read_response()
                    if not self._echo_ok(r, CDC_FILE_BUFFER, args):
                        raise RuntimeError(f"bad CDC echo at offset {off}")

            self.packets_sent += 1
            self.bytes_sent += len(inner)
        except BaseException:
            self.cancel()
            raise
