"""Zero-hardware unit, bridge, registry, and mock-serial protocol tests."""

from __future__ import annotations

import json
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
SDK_DIR = ROOT / "sdk" / "python"
if str(SDK_DIR) not in sys.path:
    sys.path.insert(0, str(SDK_DIR))

from live import (  # noqa: E402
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
from plugins import MANIFESTS, PLUGIN_DIRS, PLUGINS, LivePlugin, create_plugin  # noqa: E402
from qk80_sdk.config import (  # noqa: E402
    format_config_value,
    load_manifest,
    parse_cli_value,
    validate_and_merge_config,
    validate_manifest,
)


class FakeMasterSerial:
    """Minimal in-memory Master v1.1.1 CDC stub that captures 0xC0/0xC1 and 0xE0/0xE1/0xE2 packets."""

    def __init__(self, *, flow: bool = True) -> None:
        self.flow = flow
        self.is_open = True
        self.writes: list[bytes] = []
        self._resp_queue: list[bytes] = []
        self.transfers: list[dict] = []
        self._current: dict | None = None
        self.c0_transfers: list[dict] = []
        self._current_c0: dict | None = None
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
        elif cmd == 0xC0:
            frames, fps, rows, cols = data[1], data[2], data[3], data[4]
            total = frames * rows * cols * 3
            self._current_c0 = {
                "dims": (frames, fps, rows, cols),
                "total": total,
                "c1_packets": [],
                "buf": bytearray(),
            }
            resp = bytearray(64)
            resp[0] = 0xC0
            resp[5] = 0
            resp[6] = 1 if self.flow else 0
            self._resp_queue.append(bytes(resp))
        elif cmd == 0xC1:
            assert self._current_c0 is not None
            off = struct.unpack_from(">I", data, 1)[0]
            ln = data[5]
            chunk = data[6 : 6 + ln]
            self._current_c0["c1_packets"].append((off, ln, chunk))
            if off == len(self._current_c0["buf"]):
                self._current_c0["buf"].extend(chunk)
            if len(self._current_c0["buf"]) >= self._current_c0["total"]:
                self.c0_transfers.append(self._current_c0)
                self._current_c0 = None
            if self.flow:
                resp = bytearray(64)
                resp[: 6 + ln] = data[: 6 + ln]
                self._resp_queue.append(bytes(resp))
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


def test_dynamic_discovery_and_manifests() -> None:
    expected = {"hello", "music", "pet", "steam", "telemetry", "ticker", "volume", "weather"}
    assert expected.issubset(set(PLUGINS))
    for name in sorted(PLUGINS):
        manifest = MANIFESTS[name]
        validate_manifest(manifest)
        assert manifest["id"] == name
        assert manifest["id"] == PLUGIN_DIRS[name].name
        plugin = create_plugin(name)
        assert isinstance(plugin, LivePlugin)
        assert plugin.name == name
        assert plugin.description
        assert plugin.default_fps > 0
        assert 0 < len(plugin.standby_message().encode("ascii")) <= 62

        preview_path = PLUGIN_DIRS[name] / "preview.png"
        assert preview_path.is_file(), f"Missing preview.png for {name}"
        with Image.open(preview_path) as pim:
            assert pim.size == (LCD_WIDTH, LCD_HEIGHT)


def test_new_plugins_render_previews_and_configs(monkeypatch) -> None:
    # Steam: preview works offline, idle returns None, grace buffer holds on transient drop
    steam = create_plugin("steam", config={"theme": "midnight"})
    sf = steam.render_preview(0.5)
    assert sf is not None and sf.size == (LCD_WIDTH, LCD_HEIGHT) and sf.mode == "RGB"
    steam_mod = sys.modules[PLUGINS["steam"].__module__]
    fake_now = [50.0]
    monkeypatch.setattr(steam_mod.time, "monotonic", lambda: fake_now[0])
    monkeypatch.setattr(steam, "_ensure_cover_async", lambda _app_id: None)
    monkeypatch.setattr(steam, "_poll_steam", lambda: (0, None))
    assert steam.render(0.0) is None
    monkeypatch.setattr(steam, "_poll_steam", lambda: (1091500, None))
    assert steam.render(1.0) is not None
    monkeypatch.setattr(steam, "_poll_steam", lambda: (0, None))
    fake_now[0] = 53.0
    assert steam.render(3.0) is not None
    fake_now[0] = 62.9
    assert steam.render(12.9) is not None
    fake_now[0] = 63.0
    assert steam.render(13.0) is None

    # Weather: C vs F and theme produce distinct frames
    w_c = create_plugin("weather", config={"city": "Tokyo", "units": "C", "theme": "midnight"}).render_preview(0.0)
    w_f = create_plugin("weather", config={"city": "Tokyo", "units": "F", "theme": "amber"}).render_preview(0.0)
    assert w_c is not None and w_f is not None
    assert w_c.size == (LCD_WIDTH, LCD_HEIGHT) and w_c.mode == "RGB"
    assert ImageChops.difference(w_c, w_f).getbbox() is not None

    # Volume: renders crisp mixer preview and distinct theme
    v_obs = create_plugin("volume", config={"theme": "obsidian"}).render_preview(0.4)
    v_em = create_plugin("volume", config={"theme": "emerald"}).render_preview(0.4)
    assert v_obs is not None and v_em is not None
    assert v_obs.size == (LCD_WIDTH, LCD_HEIGHT) and v_obs.mode == "RGB"
    assert ImageChops.difference(v_obs, v_em).getbbox() is not None

    # Ticker: parses comma-separated symbols cleanly
    tk = create_plugin("ticker", config={"symbols": "nvda, eth-usd, aapl", "cycle_seconds": 5})
    assert tk.symbols == ["NVDA", "ETH-USD", "AAPL"]
    tf = tk.render_preview(0.0)
    assert tf is not None and tf.size == (LCD_WIDTH, LCD_HEIGHT) and tf.mode == "RGB"

    # Pet: animates across frames
    pet = create_plugin("pet", config={"pet_name": "MOCHI", "theme": "obsidian"})
    p0 = pet.render_preview(0.0)
    p1 = pet.render_preview(1.2)
    assert p0 is not None and p1 is not None
    assert p0.size == (LCD_WIDTH, LCD_HEIGHT) and p0.mode == "RGB"
    assert ImageChops.difference(p0, p1).getbbox() is not None

    # Telemetry: C vs F and theme produce distinct frames
    t_c = create_plugin("telemetry", config={"theme": "obsidian", "temp_unit": "C"}).render_preview(0.0)
    t_f = create_plugin("telemetry", config={"theme": "midnight", "temp_unit": "F"}).render_preview(0.0)
    assert t_c is not None and t_f is not None
    assert t_c.size == (LCD_WIDTH, LCD_HEIGHT) and t_c.mode == "RGB"
    assert ImageChops.difference(t_c, t_f).getbbox() is not None


def test_music_exposes_only_theme_config() -> None:
    schema = MANIFESTS["music"]["config_schema"]
    assert len(schema) == 1
    assert schema[0]["key"] == "theme"
    assert schema[0]["type"] == "select"
    option_values = [o["value"] for o in schema[0]["options"]]
    assert option_values == ["obsidian", "blue", "white", "silver", "pink", "tea"]


def test_starter_template_manifest_valid() -> None:
    starter_dir = ROOT / "templates" / "python-starter"
    manifest = load_manifest(starter_dir)
    assert manifest["id"] == "my-plugin"
    assert len(manifest["config_schema"]) >= 2


def test_config_schema_validation_and_cli_parsing() -> None:
    schema = [
        {"key": "theme", "type": "select", "label": "Theme", "default": "dark", "options": ["dark", "light"]},
        {"key": "enabled", "type": "boolean", "label": "Enabled", "default": True},
        {"key": "count", "type": "integer", "label": "Count", "default": 5, "min": 1, "max": 10},
        {"key": "speed", "type": "number", "label": "Speed", "default": 1.5, "min": 0.5, "max": 5.0},
        {"key": "name", "type": "string", "label": "Name", "default": "qk80"},
        {"key": "api_key", "type": "secret", "label": "API Key", "default": ""},
        {"key": "accent", "type": "color", "label": "Accent", "default": "#FF4B3E"},
    ]
    merged = validate_and_merge_config(schema, {"theme": "light", "accent": "#00e5ff"})
    assert merged["theme"] == "light"
    assert merged["accent"] == "#00E5FF"
    assert merged["count"] == 5

    assert parse_cli_value(schema[1], "false") is False
    assert parse_cli_value(schema[2], "8") == 8
    assert parse_cli_value(schema[3], "2.5") == 2.5
    assert format_config_value(schema[5], "supersecret") == "********"
    assert format_config_value(schema[5], "") == ""

    with pytest.raises(ValueError):
        validate_and_merge_config(schema, {"theme": "nope"})
    with pytest.raises(ValueError):
        validate_and_merge_config(schema, {"count": 99})
    with pytest.raises(ValueError):
        validate_and_merge_config(schema, {"accent": "red"})


def test_hello_plugin_renders_and_animates() -> None:
    plugin = create_plugin("hello")
    with plugin:
        f0 = plugin.render(0.0)
        f1 = plugin.render(1.0)
        p0 = plugin.render_preview(0.8)
    assert f0 is not None and f1 is not None and p0 is not None
    assert f0.size == (LCD_WIDTH, LCD_HEIGHT) and f0.mode == "RGB"
    assert f1.size == (LCD_WIDTH, LCD_HEIGHT) and f1.mode == "RGB"
    assert p0.size == (LCD_WIDTH, LCD_HEIGHT) and p0.mode == "RGB"
    assert ImageChops.difference(f0, f1).getbbox() is not None


def test_music_themes_are_distinct_and_support_multilingual_marquee() -> None:
    music_mod = sys.modules[PLUGINS["music"].__module__]
    track_cls = music_mod.TrackInfo

    frames: dict[str, Image.Image] = {}
    for theme in ("obsidian", "blue", "white", "silver", "pink", "tea"):
        plugin = create_plugin("music", config={"theme": theme}, use_smtc=False)
        img = plugin.render_preview(0.0)
        assert img is not None
        assert img.size == (LCD_WIDTH, LCD_HEIGHT) and img.mode == "RGB"
        frames[theme] = img

    # Every theme must render a visually distinct frame
    names = list(frames)
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            assert ImageChops.difference(frames[a], frames[b]).getbbox() is not None, (
                f"Themes {a} and {b} rendered identically"
            )

    plugin = create_plugin("music", config={"theme": "blue"}, use_smtc=False)
    multilingual = track_cls(
        title="【official】カーニバル／otetsu feat.GUMI — 한국어 中文 Кириллица",
        artist="café naïve résumé • テストアーティスト名",
        elapsed_s=42.0,
        duration_s=215.0,
    )
    t_dwell = plugin.render_track(multilingual, scroll_t=0.5)
    t_scroll = plugin.render_track(multilingual, scroll_t=3.5)
    assert t_dwell.size == (LCD_WIDTH, LCD_HEIGHT) and t_dwell.mode == "RGB"
    assert t_scroll.size == (LCD_WIDTH, LCD_HEIGHT) and t_scroll.mode == "RGB"
    bbox = ImageChops.difference(t_dwell, t_scroll).getbbox()
    assert bbox is not None
    assert bbox[1] < 95

    # Unknown theme falls back cleanly to obsidian without crashing
    plugin.on_config_change({"theme": "does-not-exist"})
    assert plugin.theme_name == "obsidian"


def test_music_smtc_grace_buffer_and_instant_switch(monkeypatch) -> None:
    music_mod = sys.modules[PLUGINS["music"].__module__]
    track_cls = music_mod.TrackInfo

    t1 = track_cls(title="FIRST SONG", artist="ARTIST A", elapsed_s=10.0, duration_s=180.0)
    t2 = track_cls(title="SECOND SONG", artist="ARTIST B", elapsed_s=1.0, duration_s=200.0)

    fake_now = [100.0]
    monkeypatch.setattr(music_mod.time, "monotonic", lambda: fake_now[0])

    class FakeReader:
        def __init__(self) -> None:
            self.current = t1
            self.error: Exception | None = None
            self._manager: object | None = object()

        def poll(self):
            if self.error is not None:
                raise self.error
            return self.current

        def close(self) -> None:
            pass

    plugin = create_plugin("music", config={"theme": "obsidian"}, use_smtc=True, idle_grace_s=10.0)
    reader = FakeReader()
    plugin._smtc_reader = reader

    # 1. Playing track 1
    f1 = plugin.render(0.0)
    assert f1 is not None

    # 2. Transient gap during track skip (e.g. 2 seconds) holds last frame instead of screensaver
    reader.current = None
    fake_now[0] = 102.0
    f_gap = plugin.render(2.0)
    assert f_gap is not None

    # 2b. Transient WinRT/COM error during track transition resets manager and stays buffered
    reader.error = RuntimeError("transient COM error")
    fake_now[0] = 102.2
    f_err = plugin.render(2.2)
    assert f_err is not None
    assert reader._manager is None
    reader.error = None

    # 3. New track arrives -> updates immediately
    reader.current = t2
    fake_now[0] = 102.5
    f2 = plugin.render(2.5)
    assert f2 is not None
    assert ImageChops.difference(f1, f2).getbbox() is not None

    # 4. Media truly stops -> stays buffered for <10s, then returns None (screensaver) at 10s
    reader.current = None
    fake_now[0] = 103.0
    assert plugin.render(3.0) is not None
    fake_now[0] = 112.9
    assert plugin.render(12.9) is not None
    fake_now[0] = 113.0
    assert plugin.render(13.0) is None


def _read_bridge_packet(stream) -> tuple[int, bytes]:
    hdr = stream.read(12)
    assert len(hdr) == 12, f"Expected 12-byte bridge header, got {len(hdr)}"
    assert hdr[:4] == b"QK80", f"Bad bridge magic: {hdr[:4]!r}"
    msg_type = hdr[4]
    payload_len = struct.unpack_from("<I", hdr, 8)[0]
    payload = stream.read(payload_len)
    assert len(payload) == payload_len
    return msg_type, payload


def test_python_bridge_protocol_and_live_config_update() -> None:
    env_script = [
        sys.executable,
        "-m",
        "qk80_sdk.bridge",
    ]
    env = {"PYTHONPATH": str(SDK_DIR)}
    import os

    full_env = {**os.environ, **env}
    proc = subprocess.Popen(
        env_script,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=full_env,
    )
    try:
        assert proc.stdin is not None and proc.stdout is not None
        init = {
            "type": "init",
            "plugin_dir": str(PLUGIN_DIRS["music"]),
            "config": {"theme": "obsidian"},
            "fps": 10.0,
            "preview": True,
            "at": 0.0,
        }
        proc.stdin.write((json.dumps(init) + "\n").encode("utf-8"))
        proc.stdin.flush()

        msg_type, payload = _read_bridge_packet(proc.stdout)
        assert msg_type == 0x01  # READY
        ready = json.loads(payload.decode("utf-8"))
        assert ready["name"] == "music"

        msg_type, payload = _read_bridge_packet(proc.stdout)
        assert msg_type == 0x02  # FRAME_RGB24
        assert len(payload) == LCD_WIDTH * LCD_HEIGHT * 3
        rc = proc.wait(timeout=10)
        assert rc == 0
    finally:
        if proc.poll() is None:
            proc.kill()


def test_python_bridge_live_stream_and_stop() -> None:
    import os

    full_env = {**os.environ, "PYTHONPATH": str(SDK_DIR)}
    proc = subprocess.Popen(
        [sys.executable, "-m", "qk80_sdk.bridge"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=full_env,
    )
    try:
        assert proc.stdin is not None and proc.stdout is not None
        init = {
            "type": "init",
            "plugin_dir": str(PLUGIN_DIRS["hello"]),
            "config": {},
            "fps": 5.0,
            "preview": False,
        }
        proc.stdin.write((json.dumps(init) + "\n").encode("utf-8"))
        proc.stdin.flush()

        m1, p1 = _read_bridge_packet(proc.stdout)
        assert m1 == 0x01 and json.loads(p1.decode("utf-8"))["name"] == "hello"

        m2, p2 = _read_bridge_packet(proc.stdout)
        assert m2 == 0x02 and len(p2) == LCD_WIDTH * LCD_HEIGHT * 3

        proc.stdin.write((json.dumps({"type": "config_update", "config": {}}) + "\n").encode("utf-8"))
        proc.stdin.write((json.dumps({"type": "stop"}) + "\n").encode("utf-8"))
        proc.stdin.flush()
        rc = proc.wait(timeout=10)
        assert rc == 0
    finally:
        if proc.poll() is None:
            proc.kill()


def test_crc16_check_vector() -> None:
    assert crc16_ccitt_false(b"123456789") == 0x29B1


def test_cdc_iamt_framing_and_live_canvas_lifecycle() -> None:
    fake = FakeMasterSerial(flow=True)
    plugin = create_plugin("hello")
    frame0 = plugin.render(0.2)
    assert frame0 is not None

    with CDCTransport(ser=fake, channel="e0") as transport:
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

        off0, len0, chunk0 = xfer["e1_packets"][0]
        assert off0 == 0 and len0 == 20 and chunk0 == xfer["hdr"]

        inner = bytes(xfer["buf"][20:])
        _x, _y, _w, _h, op, _seq, crc_rx = struct.unpack_from("<HHHHBBH", inner, 0)
        assert op == expected_op
        crc_calc = crc16_ccitt_false(inner[:10] + inner[12:])
        assert crc_rx == crc_calc


@pytest.mark.parametrize("flow", [False, True])
def test_cdc_c0_nonblocking_framing_flow_off_and_on(flow: bool) -> None:
    fake = FakeMasterSerial(flow=flow)
    plugin = create_plugin("hello")
    frame0 = plugin.render(0.2)
    assert frame0 is not None

    with CDCTransport(ser=fake) as transport:
        assert transport.channel == "c0"
        with LiveCanvas(transport) as canvas:
            assert canvas.keyframe_interval_s == 3.0
            canvas.set_standby("C0 test", timeout_s=12)
            first = canvas.push(frame0)
            dup = canvas.push(frame0)
            canvas.heartbeat()

    assert first is not None
    assert dup is None
    assert fake.cancels == 0
    assert not fake._resp_queue
    assert len(fake.c0_transfers) == 4
    expected_ops = [OP_STANDBY_CFG, OP_LZO1X, OP_HEARTBEAT, OP_DISCONNECT]
    for xfer, expected_op in zip(fake.c0_transfers, expected_ops, strict=True):
        frames, fps, rows, cols = xfer["dims"]
        assert 1 <= frames <= 127
        assert fps == 0x80
        assert rows == 49
        assert 1 <= cols <= 255
        assert len(xfer["buf"]) == frames * cols * 147
        assert len(xfer["buf"]) % 147 == 0

        magic, ver, hdr_sz, total, ow, oh, _hdr_u16, resv = struct.unpack_from("<4sHHIHHHH", xfer["buf"], 0)
        assert magic == b"IAMT"
        assert ver == 20
        assert hdr_sz == 20
        assert ow == OUTER_W == 320
        assert oh == OUTER_H == 173
        assert resv == 0
        assert total <= len(xfer["buf"])

        inner = bytes(xfer["buf"][20:total])
        _x, _y, _w, _h, op, _seq, crc_rx = struct.unpack_from("<HHHHBBH", inner, 0)
        assert op == expected_op
        crc_calc = crc16_ccitt_false(inner[:10] + inner[12:])
        assert crc_rx == crc_calc


def test_live_canvas_keyframe_interval_refreshes_static_frame() -> None:
    fake = FakeMasterSerial(flow=True)
    img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), (10, 11, 13))
    with CDCTransport(ser=fake) as transport:
        with LiveCanvas(transport, keyframe_interval_s=0.05, auto_disconnect=False) as canvas:
            r1 = canvas.push(img)
            r_skip = canvas.push(img)
            time.sleep(0.06)
            r_kf = canvas.push(img)
            assert r1 is not None and r1["rect"] == (0, 0, LCD_WIDTH, LCD_HEIGHT)
            assert r_skip is None
            assert r_kf is not None and r_kf["rect"] == (0, 0, LCD_WIDTH, LCD_HEIGHT)
            assert canvas.stats.keyframes == 2


def test_live_canvas_full_rect_threshold_and_invalidate() -> None:
    fake = FakeMasterSerial(flow=True)
    base = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), (10, 11, 13))
    small = base.copy()
    ImageDraw.Draw(small).rectangle((10, 10, 29, 29), fill=(255, 80, 80))  # 20x20 = 0.7%
    large = base.copy()
    ImageDraw.Draw(large).rectangle((0, 20, 240, 140), fill=(80, 180, 255))  # > 35%

    with CDCTransport(ser=fake) as transport:
        with LiveCanvas(transport, keyframe_interval_s=0.0, full_rect_threshold=0.35, auto_disconnect=False) as canvas:
            r0 = canvas.push(base)
            r_small = canvas.push(small)
            r_large = canvas.push(large)
            r_skip = canvas.push(large)
            canvas.invalidate()
            r_inv = canvas.push(large)

            assert r0 is not None and r0["rect"] == (0, 0, LCD_WIDTH, LCD_HEIGHT)
            assert r_small is not None and r_small["rect"] == (10, 10, 20, 20)
            assert r_large is not None and r_large["rect"] == (0, 0, LCD_WIDTH, LCD_HEIGHT)
            assert r_skip is None
            assert r_inv is not None and r_inv["rect"] == (0, 0, LCD_WIDTH, LCD_HEIGHT)
            assert canvas.stats.keyframes == 3
