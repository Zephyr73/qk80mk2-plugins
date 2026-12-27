"""Host <-> Plugin stdin/stdout binary protocol bridge for QK80 MK2 plugins.

Usage (invoked automatically by ``qk80`` / ``qk80-app``):
    python -m qk80_sdk.bridge

Wire format (stdout, plugin -> host):
    12-byte header: b"QK80" + msg_type(u8) + 3 reserved zero bytes + payload_len(u32 LE)
      0x01 READY       JSON {"name", "fps", "standby_text", "standby_timeout_s"}
      0x02 FRAME_RGB24 Raw 320x172 RGB24 bytes (exact 165,120 bytes)
      0x03 IDLE        JSON {"standby_text", "standby_timeout_s"}
      0x04 ERROR       JSON {"message"}
      0x05 LOG         JSON {"level", "message"}

Wire format (stdin, host -> plugin):
    Newline-delimited UTF-8 JSON commands:
      {"type": "init", "plugin_dir": "...", "config": {...}, "fps": null, "preview": false, "at": 0.8}
      {"type": "config_update", "config": {...}}
      {"type": "stop"}
"""

from __future__ import annotations

import importlib.util
import json
import os
import queue
import struct
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any

# CRITICAL: capture raw binary stdout and redirect sys.stdout -> sys.stderr
# BEFORE importing any plugin module so stray print() calls never corrupt frames.
_PROTO_OUT = sys.stdout.buffer
if sys.platform == "win32":
    try:
        import msvcrt

        msvcrt.setmode(_PROTO_OUT.fileno(), os.O_BINARY)
    except Exception:
        pass
sys.stdout = sys.stderr

_MAGIC = b"QK80"
MSG_READY = 0x01
MSG_FRAME_RGB24 = 0x02
MSG_IDLE = 0x03
MSG_ERROR = 0x04
MSG_LOG = 0x05

LCD_WIDTH = 320
LCD_HEIGHT = 172
FRAME_RGB24_BYTES = LCD_WIDTH * LCD_HEIGHT * 3

_write_lock = threading.Lock()


def _send_packet(msg_type: int, payload: bytes) -> None:
    hdr = _MAGIC + struct.pack("<B3xI", msg_type & 0xFF, len(payload))
    with _write_lock:
        _PROTO_OUT.write(hdr)
        if payload:
            _PROTO_OUT.write(payload)
        _PROTO_OUT.flush()


def _send_json(msg_type: int, obj: dict[str, Any]) -> None:
    _send_packet(msg_type, json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def _image_to_rgb24(img) -> bytes:
    from PIL import Image

    rgb = img.convert("RGB")
    if rgb.size != (LCD_WIDTH, LCD_HEIGHT):
        rgb = rgb.resize((LCD_WIDTH, LCD_HEIGHT), Image.Resampling.LANCZOS)
    raw = rgb.tobytes()
    if len(raw) != FRAME_RGB24_BYTES:
        raise ValueError(f"Expected {FRAME_RGB24_BYTES} RGB24 bytes, got {len(raw)}")
    return raw


def _load_plugin_class(plugin_dir: Path, manifest: dict[str, Any]):
    from qk80_sdk.base import LivePlugin

    entry = plugin_dir / manifest["entry"]
    if not entry.is_file():
        raise FileNotFoundError(f"Plugin entry file not found: {entry}")

    plugin_dir_str = str(plugin_dir.resolve())
    if plugin_dir_str not in sys.path:
        sys.path.insert(0, plugin_dir_str)

    mod_name = f"qk80_ext_plugin_{manifest['id']}"
    spec = importlib.util.spec_from_file_location(mod_name, str(entry))
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not create module spec for {entry}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)

    cls_name = manifest.get("class")
    if cls_name:
        cls = getattr(mod, cls_name)
        if not (isinstance(cls, type) and issubclass(cls, LivePlugin)):
            raise TypeError(f"{cls_name!r} in {entry} is not a LivePlugin subclass")
        return cls

    # Fallback: find the single concrete LivePlugin subclass defined in entry
    candidates = [
        obj
        for obj in vars(mod).values()
        if isinstance(obj, type)
        and issubclass(obj, LivePlugin)
        and obj is not LivePlugin
        and obj.__module__ == mod.__name__
    ]
    if len(candidates) != 1:
        raise ValueError(
            f"Expected exactly 1 LivePlugin subclass in {entry} (or set 'class' in plugin.json), "
            f"found {len(candidates)}"
        )
    return candidates[0]


def _instantiate_plugin(cls, merged_config: dict[str, Any]):
    try:
        plugin = cls(config=merged_config)
    except TypeError:
        plugin = cls()
    plugin.config = dict(merged_config)
    plugin.on_config_change(dict(merged_config))
    return plugin


def _stdin_reader(cmd_queue: queue.Queue[dict[str, Any]], stop_event: threading.Event) -> None:
    try:
        for line in sys.stdin:
            raw = line.strip()
            if not raw:
                continue
            try:
                cmd = json.loads(raw)
            except json.JSONDecodeError as exc:
                _send_json(MSG_LOG, {"level": "warn", "message": f"Invalid stdin JSON: {exc}"})
                continue
            cmd_type = cmd.get("type")
            if cmd_type == "stop":
                stop_event.set()
                break
            cmd_queue.put(cmd)
    except Exception:
        pass
    finally:
        stop_event.set()


def main() -> int:
    from qk80_sdk.config import load_manifest, validate_and_merge_config

    try:
        first_line = sys.stdin.readline()
        if not first_line:
            _send_json(MSG_ERROR, {"message": "stdin closed before init message"})
            return 1
        init_cmd = json.loads(first_line)
        if init_cmd.get("type") != "init":
            _send_json(MSG_ERROR, {"message": f"Expected init command, got {init_cmd.get('type')!r}"})
            return 1

        plugin_dir = Path(init_cmd["plugin_dir"]).resolve()
        manifest = load_manifest(plugin_dir)
        schema = manifest.get("config_schema", [])
        merged_cfg = validate_and_merge_config(schema, init_cmd.get("config") or {})

        cls = _load_plugin_class(plugin_dir, manifest)
        plugin = _instantiate_plugin(cls, merged_cfg)

        fps_override = init_cmd.get("fps")
        fps = float(fps_override) if fps_override is not None else float(
            manifest.get("default_fps", plugin.default_fps)
        )
        fps = max(0.05, min(30.0, fps))
        interval = 1.0 / fps

        is_preview = bool(init_cmd.get("preview", False))
        at_s = float(init_cmd.get("at", 0.8))

        with plugin:
            _send_json(
                MSG_READY,
                {
                    "name": manifest["id"],
                    "fps": fps,
                    "standby_text": plugin.standby_message(),
                    "standby_timeout_s": int(plugin.standby_timeout_s),
                },
            )

            if is_preview:
                img = plugin.render_preview(at_s)
                if img is None:
                    _send_json(
                        MSG_IDLE,
                        {
                            "standby_text": plugin.standby_message(),
                            "standby_timeout_s": int(plugin.standby_timeout_s),
                        },
                    )
                else:
                    _send_packet(MSG_FRAME_RGB24, _image_to_rgb24(img))
                return 0

            cmd_queue: queue.Queue[dict[str, Any]] = queue.Queue()
            stop_event = threading.Event()
            reader_t = threading.Thread(
                target=_stdin_reader,
                args=(cmd_queue, stop_event),
                daemon=True,
                name="qk80-stdin-reader",
            )
            reader_t.start()

            t0 = time.monotonic()
            frame_idx = 0
            while not stop_event.is_set():
                # Drain any queued live config updates on the render thread
                while True:
                    try:
                        cmd = cmd_queue.get_nowait()
                    except queue.Empty:
                        break
                    if cmd.get("type") == "config_update":
                        try:
                            new_cfg = validate_and_merge_config(schema, cmd.get("config") or {})
                            plugin.on_config_change(new_cfg)
                            _send_json(MSG_LOG, {"level": "info", "message": "Config updated live"})
                        except Exception as exc:
                            _send_json(MSG_LOG, {"level": "error", "message": f"Config update failed: {exc}"})

                elapsed = time.monotonic() - t0
                img = plugin.render(elapsed)
                if img is None:
                    _send_json(
                        MSG_IDLE,
                        {
                            "standby_text": plugin.standby_message(),
                            "standby_timeout_s": int(plugin.standby_timeout_s),
                        },
                    )
                else:
                    _send_packet(MSG_FRAME_RGB24, _image_to_rgb24(img))

                frame_idx += 1
                sleep_s = (t0 + frame_idx * interval) - time.monotonic()
                if sleep_s > 0:
                    stop_event.wait(sleep_s)

        return 0
    except BrokenPipeError:
        return 0
    except Exception as exc:
        tb = traceback.format_exc()
        sys.stderr.write(tb + "\n")
        sys.stderr.flush()
        try:
            _send_json(MSG_ERROR, {"message": f"{type(exc).__name__}: {exc}"})
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
