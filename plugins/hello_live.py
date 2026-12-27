"""Minimal starter plugin for the QK80 MK2 'Live' theme.

Renders a live wall-clock readout with a pulsing progress bar and streams only
changed pixels over USB CDC.

Usage:
    python plugins/hello_live.py --save scratch/hello_preview.png
    python plugins/hello_live.py --usb --seconds 15
    python plugins/hello_live.py --usb --seconds 0 --port COM4
"""

from __future__ import annotations

import argparse
import datetime
import math
import sys
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from live import CDCTransport, LCD_HEIGHT, LCD_WIDTH, LiveCanvas  # noqa: E402
from plugins.base import LivePlugin  # noqa: E402

BG = (10, 11, 13)
ACCENT = (88, 166, 255)
TEXT_MAIN = (244, 246, 248)
TEXT_DIM = (140, 148, 164)
BAR_TRACK = (34, 40, 52)


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in (
        r"C:\Windows\Fonts\consola.ttf",
        r"C:\Windows\Fonts\bahnschrift.ttf",
        "/System/Library/Fonts/Menlo.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
    ):
        if Path(candidate).exists():
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                continue
    return ImageFont.load_default()


class HelloLivePlugin(LivePlugin):
    """Minimal reference plugin displaying the current clock and a pulse bar."""

    name = "hello"
    description = "Minimal starter clock with animated progress bar"
    default_fps = 4.0
    standby_text = "hello paused"

    def __init__(self) -> None:
        self._font_big = _load_font(44)
        self._font_small = _load_font(13)

    def render(self, elapsed_s: float) -> Image.Image:
        """Compose a 320x172 RGB frame showing wall-clock time and a subtle pulse bar."""
        img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), BG)
        draw = ImageDraw.Draw(img)

        now = datetime.datetime.now().strftime("%H:%M:%S")
        draw.text((24, 26), "QK80 MK2 // LIVE", font=self._font_small, fill=ACCENT)
        draw.text((24, 52), now, font=self._font_big, fill=TEXT_MAIN)
        draw.text((24, 110), "Streaming to SRAM  •  0 flash wear", font=self._font_small, fill=TEXT_DIM)

        # Smooth animated bar (exercises dirty-rect diffing)
        x0, x1, y0, y1 = 24, LCD_WIDTH - 24, 138, 146
        draw.rounded_rectangle((x0, y0, x1, y1), radius=4, fill=BAR_TRACK)
        phase = 0.5 + 0.5 * math.sin(elapsed_s * 1.8)
        fill_x = x0 + 10 + int((x1 - x0 - 10) * phase)
        draw.rounded_rectangle((x0, y0, fill_x, y1), radius=4, fill=ACCENT)
        return img


def main() -> None:
    ap = argparse.ArgumentParser(description="Minimal QK80 MK2 Live display starter plugin")
    ap.add_argument("--save", type=Path, help="Save rendered preview PNG")
    ap.add_argument("--usb", action="store_true", help="Stream live over USB CDC to the physical keyboard")
    ap.add_argument("--port", type=str, default=None, help="Serial port (auto-detected if omitted)")
    ap.add_argument("--seconds", type=float, default=15.0, help="Stream duration in seconds (0 = until Ctrl+C)")
    ap.add_argument("--fps", type=float, default=4.0, help="Target FPS")
    args = ap.parse_args()

    plugin = HelloLivePlugin()

    if args.save:
        args.save.parent.mkdir(parents=True, exist_ok=True)
        plugin.render(0.8).save(args.save)
        print(f"Saved preview: {args.save}")

    if args.usb:
        interval = 1.0 / max(0.1, args.fps)
        with plugin:
            with CDCTransport(port=args.port) as transport:
                print(f"Connected on {transport.port_name}. Ctrl+C to stop.", flush=True)
                t0 = time.monotonic()
                frame_idx = 0
                last_hb = 0.0
                with LiveCanvas(transport) as canvas:
                    canvas.set_standby(plugin.standby_message(), timeout_s=plugin.standby_timeout_s)
                    try:
                        while True:
                            elapsed = time.monotonic() - t0
                            if args.seconds > 0 and elapsed >= args.seconds:
                                break
                            info = canvas.push(plugin.render(elapsed))
                            now = time.monotonic()
                            if info is not None:
                                last_hb = now
                            elif now - last_hb >= 4.0:
                                canvas.heartbeat()
                                last_hb = now
                            frame_idx += 1
                            sleep_s = (t0 + frame_idx * interval) - time.monotonic()
                            if sleep_s > 0:
                                time.sleep(sleep_s)
                    except KeyboardInterrupt:
                        pass
                    print(f"Done: {canvas.stats}", flush=True)


if __name__ == "__main__":
    main()
