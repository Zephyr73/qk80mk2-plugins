"""Minimal starter plugin for the QK80 MK2 'Live' theme.

Renders a live wall-clock readout with a pulsing progress bar so dirty-rect
diffing and LZO1X compression can be verified easily.
"""

from __future__ import annotations

import datetime
import math
from typing import Any

from PIL import Image, ImageDraw
from qk80_sdk import LCD_HEIGHT, LCD_WIDTH, LivePlugin, load_font

BG = (10, 11, 13)
ACCENT = (88, 166, 255)
TEXT_MAIN = (244, 246, 248)
TEXT_DIM = (140, 148, 164)
BAR_TRACK = (34, 40, 52)


class HelloLivePlugin(LivePlugin):
    """Minimal reference plugin displaying the current clock and a pulse bar."""

    name = "hello"
    description = "Minimal starter clock with animated progress bar"
    default_fps = 4.0
    standby_text = "hello paused"

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        super().__init__(config)
        self._font_big = load_font(44)
        self._font_small = load_font(13)

    def render(self, elapsed_s: float) -> Image.Image:
        """Compose a 320x172 RGB frame showing wall-clock time and a subtle pulse bar."""
        img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), BG)
        draw = ImageDraw.Draw(img)

        now = datetime.datetime.now().strftime("%H:%M:%S")
        draw.text((24, 26), "QK80 MK2 // LIVE", font=self._font_small, fill=ACCENT)
        draw.text((24, 52), now, font=self._font_big, fill=TEXT_MAIN)
        draw.text((24, 110), "Streaming to SRAM  •  0 flash wear", font=self._font_small, fill=TEXT_DIM)

        x0, x1, y0, y1 = 24, LCD_WIDTH - 24, 138, 146
        draw.rounded_rectangle((x0, y0, x1, y1), radius=4, fill=BAR_TRACK)
        phase = 0.5 + 0.5 * math.sin(elapsed_s * 1.8)
        fill_x = x0 + 10 + int((x1 - x0 - 10) * phase)
        draw.rounded_rectangle((x0, y0, fill_x, y1), radius=4, fill=ACCENT)
        return img

    def render_preview(self, elapsed_s: float) -> Image.Image:
        """Deterministic preview frame with fixed clock text for marketplace cards."""
        img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), BG)
        draw = ImageDraw.Draw(img)

        draw.text((24, 26), "QK80 MK2 // LIVE", font=self._font_small, fill=ACCENT)
        draw.text((24, 52), "12:34:56", font=self._font_big, fill=TEXT_MAIN)
        draw.text((24, 110), "Streaming to SRAM  •  0 flash wear", font=self._font_small, fill=TEXT_DIM)

        x0, x1, y0, y1 = 24, LCD_WIDTH - 24, 138, 146
        draw.rounded_rectangle((x0, y0, x1, y1), radius=4, fill=BAR_TRACK)
        phase = 0.5 + 0.5 * math.sin(elapsed_s * 1.8)
        fill_x = x0 + 10 + int((x1 - x0 - 10) * phase)
        draw.rounded_rectangle((x0, y0, fill_x, y1), radius=4, fill=ACCENT)
        return img
