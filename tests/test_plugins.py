"""Zero-hardware unit and mock-serial protocol tests for QK80 MK2 plugins."""

from __future__ import annotations

import struct

from PIL import Image, ImageChops

from live import (
    LCD_HEIGHT,
    LCD_WIDTH,
    OP_DISCONNECT,
    OP_HEARTBEAT,
    OP_LZO1X,
    OP_STANDBY_CFG,
    OUTER_H,
    OUTER_W,
    CDCTransport,
    LiveCanvas,
    crc16_ccitt_false,
)
from plugins import PLUGINS, LivePlugin, create_plugin
from plugins.music_player import MusicPlayerPlugin, TrackInfo


class FakeMasterSerial:
    """Minimal in-memory Master v1.1.1 CDC stub that captures 0xE0/0xE1/0xE2 packets."""

    def __init__(self, *, flow: bool = True) -> None:
        self.flow = flow
        self.is_open = True
        self.writes: list[bytes] = []
        self._resp_queue: list[bytes] = []
        self.transfers: list[dict] = []
        self._current: dict | None = None
        self.cancels = 0

    def write(self, data: bytes) -> int:
        assert len(data) == 64
        self.writes.append(bytes(data))
        cmd = data[0]
        if cmd == 0xE0:
            hdr = data[1:21]
            self._current = {"hdr": hdr, "e1_packets": [], "buf": bytearray()}
            resp = bytearray(64)
            resp[0] = 0xE0
            resp[22] = 1 if self.flow else 0
            self._resp_queue.append(bytes(resp))
        elif cmd == 0xE1:
            assert self._current is not None
            off = struct.unpack_from(">I", data, 1)[0]
            ln = data[5]
            chunk = data[6 : 6 + ln]
            self._current["e1_packets"].append((off, ln, chunk))
            if off == len(self._current["buf"]):
                self._current["buf"].extend(chunk)
            total = struct.unpack_from("<I", self._current["hdr"], 8)[0]
            if len(self._current["buf"]) >= total:
                self.transfers.append(self._current)
                self._current = None
            if self.flow:
                resp = bytearray(64)
                resp[: 6 + ln] = data[: 6 + ln]
                self._resp_queue.append(bytes(resp))
        elif cmd == 0xE2:
            self.cancels += 1
            self._current = None
        else:
            raise AssertionError(f"Unexpected CDC cmd 0x{cmd:02X}")
        return len(data)

    def read(self, n: int) -> bytes:
        assert n == 64 and self._resp_queue
        return self._resp_queue.pop(0)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        self.is_open = False


def test_registry_and_base_contract() -> None:
    assert "hello" in PLUGINS
    assert "music" in PLUGINS
    for name in sorted(PLUGINS):
        plugin = create_plugin(name)
        assert isinstance(plugin, LivePlugin)
        assert plugin.name == name
        assert plugin.description
        assert plugin.default_fps > 0
        assert 0 < len(plugin.standby_message().encode("ascii")) <= 62


def test_hello_plugin_renders_and_animates() -> None:
    plugin = create_plugin("hello")
    with plugin:
        f0 = plugin.render(0.0)
        f1 = plugin.render(1.0)
    assert f0 is not None and f1 is not None
    assert f0.size == (LCD_WIDTH, LCD_HEIGHT) and f0.mode == "RGB"
    assert f1.size == (LCD_WIDTH, LCD_HEIGHT) and f1.mode == "RGB"
    diff = ImageChops.difference(f0, f1)
    assert diff.getbbox() is not None


def test_music_plugin_multilingual_and_marquee_rotation() -> None:
    plugin = MusicPlayerPlugin(use_smtc=False)
    demo = plugin.render(0.0)
    assert demo is not None
    assert demo.size == (LCD_WIDTH, LCD_HEIGHT) and demo.mode == "RGB"

    multilingual = TrackInfo(
        title="【official】カーニバル／otetsu feat.GUMI — 한국어 中文 Кириллица",
        artist="café naïve résumé • テストアーティスト名",
        elapsed_s=42.0,
        duration_s=215.0,
    )
    t_dwell = plugin.render_track(multilingual, scroll_t=0.5)
    t_scroll = plugin.render_track(multilingual, scroll_t=3.5)
    assert t_dwell.size == (LCD_WIDTH, LCD_HEIGHT) and t_dwell.mode == "RGB"
    assert t_scroll.size == (LCD_WIDTH, LCD_HEIGHT) and t_scroll.mode == "RGB"
    # Title/artist marquee must visibly rotate after the initial dwell window
    diff = ImageChops.difference(t_dwell, t_scroll)
    bbox = diff.getbbox()
    assert bbox is not None
    assert bbox[1] < 95


def test_crc16_check_vector() -> None:
    assert crc16_ccitt_false(b"123456789") == 0x29B1


def test_cdc_iamt_framing_and_live_canvas_lifecycle() -> None:
    fake = FakeMasterSerial(flow=True)
    plugin = create_plugin("hello")
    frame0 = plugin.render(0.2)
    assert frame0 is not None

    with CDCTransport(ser=fake) as transport:
        with LiveCanvas(transport) as canvas:
            canvas.set_standby("Testing", timeout_s=12)
            first = canvas.push(frame0)
            dup = canvas.push(frame0)
            canvas.heartbeat()

    assert first is not None
    assert dup is None
    assert fake.cancels == 0

    # Standby + full frame + heartbeat + auto-disconnect = 4 transfers
    assert len(fake.transfers) == 4
    expected_ops = [OP_STANDBY_CFG, OP_LZO1X, OP_HEARTBEAT, OP_DISCONNECT]
    for xfer, expected_op in zip(fake.transfers, expected_ops, strict=True):
        magic, ver, hdr_sz, total, ow, oh, _hdr_u16, resv = struct.unpack("<4sHHIHHHH", xfer["hdr"])
        assert magic == b"IAMT"
        assert ver == 20
        assert hdr_sz == 20
        assert ow == OUTER_W == 320
        assert oh == OUTER_H == 173
        assert resv == 0
        assert total == len(xfer["buf"])

        # Critical Master v1.1.1 quirk: first 0xE1 packet MUST isolate the 20-byte outer header
        off0, len0, chunk0 = xfer["e1_packets"][0]
        assert off0 == 0 and len0 == 20 and chunk0 == xfer["hdr"]

        inner = bytes(xfer["buf"][20:])
        _x, _y, _w, _h, op, _seq, crc_rx = struct.unpack_from("<HHHHBBH", inner, 0)
        assert op == expected_op
        crc_calc = crc16_ccitt_false(inner[:10] + inner[12:])
        assert crc_rx == crc_calc
