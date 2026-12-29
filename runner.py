"""Single-active-plugin Python CLI host for the QK80 MK2 'Live' theme.

This script is convenient for rapid Python plugin iteration and testing. For
the full portable desktop experience (system tray, Marketplace, live config UI,
and standalone CLI without requiring a local Python venv), use the native
Rust app (``qk80`` / ``qk80-app``) in ``app/``.

Examples:
    python runner.py --list
    python runner.py music --config
    python runner.py hello --preview scratch/hello.png
    python runner.py music --preview scratch/music_blue.png --set theme=blue
    python runner.py hello --usb --seconds 15
    python runner.py music --usb --smtc --set theme=white --verbose
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parent
_SDK_DIR = _ROOT / "sdk" / "python"
if _SDK_DIR.is_dir() and str(_SDK_DIR) not in sys.path:
    sys.path.insert(0, str(_SDK_DIR))

from live import CDCTransport, LiveCanvas  # noqa: E402
from plugins import MANIFESTS, PLUGINS, LivePlugin, create_plugin  # noqa: E402
from qk80_sdk.config import format_config_value, parse_cli_value, validate_and_merge_config  # noqa: E402

HEARTBEAT_INTERVAL_S = 4.0


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Run a single QK80 MK2 'Live' display plugin")
    ap.add_argument("plugin", nargs="?", help="Plugin id to run (see --list)")
    ap.add_argument("--list", action="store_true", help="List all discovered plugins and exit")
    ap.add_argument("--config", action="store_true", help="Show plugin config_schema options and exit")
    ap.add_argument(
        "--set",
        dest="overrides",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Override a config_schema option (repeatable)",
    )
    ap.add_argument("--preview", type=Path, help="Render one preview frame offline and save to PNG")
    ap.add_argument("--at", type=float, default=0.8, help="Elapsed timestamp (s) used with --preview")
    ap.add_argument("--usb", action="store_true", help="Stream live over USB CDC to the keyboard")
    ap.add_argument("--port", type=str, default=None, help="Serial port (e.g. COM4); auto-detected if omitted")
    ap.add_argument(
        "--channel",
        choices=("c0", "e0"),
        default="c0",
        help="USB CDC relay channel: 'c0' non-blocking (firmware v1.1.1-live.1.2.0+, default) or 'e0' legacy",
    )
    ap.add_argument("--seconds", type=float, default=0.0, help="Run duration in seconds (0 = until Ctrl+C)")
    ap.add_argument("--fps", type=float, default=None, help="Override plugin default FPS")
    ap.add_argument("--smtc", action="store_true", help="Force Windows SMTC mode (music plugin)")
    ap.add_argument("--demo", action="store_true", help="Force demo track mode (music plugin)")
    ap.add_argument("--verbose", action="store_true", help="Log every pushed frame rect, op, size, and latency")
    return ap


def _list_plugins() -> None:
    print("Available QK80 MK2 Live plugins:")
    for name in sorted(PLUGINS):
        manifest = MANIFESTS[name]
        fps = manifest.get("default_fps", PLUGINS[name].default_fps)
        ver = manifest.get("version", "0.0.0")
        desc = manifest.get("description", PLUGINS[name].description)
        print(f"  {name:<12}  v{ver:<6}  {fps:>4.1f} fps  {desc}")


def _print_config_schema(name: str) -> None:
    manifest = MANIFESTS[name]
    schema = manifest.get("config_schema", [])
    print(f"Config options for '{name}' (v{manifest.get('version', '0.0.0')}):")
    if not schema:
        print("  (none)")
        return
    for field in schema:
        key = field["key"]
        ftype = field["type"]
        default = format_config_value(field, field["default"])
        label = field.get("label", key)
        desc = field.get("description", "")
        print(f"  {key:<16}  [{ftype}] default={default!r}  — {label}")
        if desc:
            print(f"    {desc}")
        if ftype == "select":
            opts = [
                f"{o['value']} ({o.get('label', o['value'])})" if isinstance(o, dict) else str(o)
                for o in field.get("options", [])
            ]
            print(f"    choices: {', '.join(opts)}")
        if ftype in ("integer", "number") and ("min" in field or "max" in field):
            print(f"    range: {field.get('min', '-inf')} .. {field.get('max', '+inf')}")


def _parse_overrides(schema: list[dict[str, Any]], pairs: list[str]) -> dict[str, Any]:
    by_key = {f["key"]: f for f in schema}
    parsed: dict[str, Any] = {}
    for item in pairs:
        if "=" not in item:
            raise ValueError(f"Expected KEY=VALUE for --set, got {item!r}")
        key, raw_val = item.split("=", 1)
        key = key.strip()
        if key not in by_key:
            valid = ", ".join(sorted(by_key)) or "(none)"
            raise ValueError(f"Unknown config key {key!r}. Valid keys: {valid}")
        parsed[key] = parse_cli_value(by_key[key], raw_val)
    return validate_and_merge_config(schema, parsed, strict_unknown=True)


def _stream_plugin(plugin: LivePlugin, args: argparse.Namespace) -> None:
    fps = args.fps if args.fps is not None else plugin.default_fps
    interval = 1.0 / max(0.1, fps)
    standby_sent = False
    streaming_active = False
    last_hb_t = 0.0

    with plugin:
        with CDCTransport(port=args.port, channel=args.channel) as transport:
            print(
                f"Connected on {transport.port_name}. Running plugin '{plugin.name}' "
                f"at {fps:.1f} fps (Ctrl+C to stop).",
                flush=True,
            )
            t0 = time.monotonic()
            frame_idx = 0
            with LiveCanvas(transport) as canvas:
                canvas.set_standby(plugin.standby_message(), timeout_s=plugin.standby_timeout_s)
                try:
                    while True:
                        elapsed = time.monotonic() - t0
                        if args.seconds > 0 and elapsed >= args.seconds:
                            break

                        tf0 = time.monotonic()
                        img = plugin.render(elapsed)
                        if img is None:
                            if streaming_active or not standby_sent:
                                canvas.set_standby(
                                    plugin.standby_message(),
                                    timeout_s=plugin.standby_timeout_s,
                                )
                                canvas.disconnect()
                                streaming_active = False
                                standby_sent = True
                                print(f"[{elapsed:6.1f}s] Plugin idle — standby.", flush=True)
                        else:
                            standby_sent = False
                            info = canvas.push(img)
                            dt_ms = (time.monotonic() - tf0) * 1000.0
                            streaming_active = True
                            now_m = time.monotonic()
                            if info is not None:
                                last_hb_t = now_m
                                if args.verbose:
                                    print(
                                        f"[{elapsed:6.1f}s] rect={info['rect']} op=0x{info['op']:02X} "
                                        f"wire={info['wire_bytes']:5d} B ({dt_ms:5.1f} ms)",
                                        flush=True,
                                    )
                            elif (now_m - last_hb_t) >= HEARTBEAT_INTERVAL_S:
                                canvas.heartbeat()
                                last_hb_t = now_m

                        frame_idx += 1
                        sleep_s = (t0 + frame_idx * interval) - time.monotonic()
                        if sleep_s > 0:
                            time.sleep(sleep_s)
                except KeyboardInterrupt:
                    print("\nInterrupted — releasing screen back to standby...", flush=True)
                print(f"Done. Final stats: {canvas.stats}", flush=True)


def main() -> int:
    ap = _build_parser()
    args = ap.parse_args()

    if args.list:
        _list_plugins()
        return 0

    if not args.plugin:
        ap.print_help()
        return 1

    key = args.plugin.strip().lower()
    if key not in PLUGINS:
        print(f"Unknown plugin {args.plugin!r}. Available: {', '.join(sorted(PLUGINS))}", file=sys.stderr)
        return 1

    if args.config:
        _print_config_schema(key)
        return 0

    schema = MANIFESTS[key].get("config_schema", [])
    try:
        config = _parse_overrides(schema, args.overrides)
    except ValueError as exc:
        print(f"Config error: {exc}", file=sys.stderr)
        return 2

    kwargs: dict[str, Any] = {}
    if key == "music":
        if args.smtc:
            kwargs["use_smtc"] = True
        elif args.demo:
            kwargs["use_smtc"] = False

    plugin = create_plugin(key, config=config, **kwargs)

    if not args.preview and not args.usb:
        ap.error("Specify --preview <out.png> and/or --usb (or --list / --config).")

    if args.preview:
        args.preview.parent.mkdir(parents=True, exist_ok=True)
        with plugin:
            img = plugin.render_preview(args.at)
        if img is None:
            print(f"Plugin '{plugin.name}' returned None (standby) at t={args.at:.2f}s.", file=sys.stderr)
            return 2
        img.save(args.preview)
        print(f"Saved preview: {args.preview}")

    if args.usb:
        _stream_plugin(plugin, args)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
