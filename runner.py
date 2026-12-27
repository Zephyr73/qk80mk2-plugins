"""Single-active-plugin CLI host for the QK80 MK2 'Live' theme.

This runner implements the exact lifecycle a desktop GUI plugin host wraps:
only one plugin feeds the keyboard at a time, heartbeats keep the display alive
when pixels are unchanged, returning ``None`` switches to the screensaver clock,
and exiting always sends ``op=0x02`` disconnect cleanly.

Examples:
    python runner.py --list
    python runner.py hello --preview scratch/hello.png
    python runner.py music --preview scratch/music.png --at 0.0
    python runner.py hello --usb --seconds 15
    python runner.py music --usb --smtc --seconds 0
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from live import CDCTransport, LiveCanvas
from plugins import PLUGINS, LivePlugin, create_plugin

HEARTBEAT_INTERVAL_S = 4.0


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Run a single QK80 MK2 'Live' display plugin")
    ap.add_argument("plugin", nargs="?", help="Plugin name to run (see --list)")
    ap.add_argument("--list", action="store_true", help="List all registered plugins and exit")
    ap.add_argument("--preview", type=Path, help="Render one frame offline and save to PNG")
    ap.add_argument("--at", type=float, default=0.8, help="Elapsed timestamp (s) used with --preview")
    ap.add_argument("--usb", action="store_true", help="Stream live over USB CDC to the keyboard")
    ap.add_argument("--port", type=str, default=None, help="Serial port (e.g. COM4); auto-detected if omitted")
    ap.add_argument("--seconds", type=float, default=0.0, help="Run duration in seconds (0 = until Ctrl+C)")
    ap.add_argument("--fps", type=float, default=None, help="Override plugin default FPS")
    ap.add_argument("--smtc", action="store_true", help="Enable Windows SMTC live media mode (music plugin)")
    ap.add_argument("--verbose", action="store_true", help="Log every pushed frame rect, op, size, and latency")
    return ap


def _list_plugins() -> None:
    print("Available QK80 MK2 Live plugins:")
    for name in sorted(PLUGINS):
        cls = PLUGINS[name]
        print(f"  {name:<12}  {cls.default_fps:>4.1f} fps  {cls.description}")


def _stream_plugin(plugin: LivePlugin, args: argparse.Namespace) -> None:
    fps = args.fps if args.fps is not None else plugin.default_fps
    interval = 1.0 / max(0.1, fps)
    standby_sent = False
    streaming_active = False
    last_hb_t = 0.0

    with plugin:
        with CDCTransport(port=args.port) as transport:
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

    kwargs: dict = {}
    if args.plugin.strip().lower() == "music" and args.smtc:
        kwargs["use_smtc"] = True

    plugin = create_plugin(args.plugin, **kwargs)

    if not args.preview and not args.usb:
        ap.error("Specify --preview <out.png> and/or --usb (or --list).")

    if args.preview:
        args.preview.parent.mkdir(parents=True, exist_ok=True)
        with plugin:
            img = plugin.render(args.at)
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
