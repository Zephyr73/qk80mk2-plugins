"""Copy-paste starter template for a QK80 MK2 'Live' display plugin.

Copy this folder to ``plugins/<your-plugin-id>/``, customize ``plugin.json``
and this file, render ``preview.png`` (320x172), and open a PR!
"""

from __future__ import annotations

from typing import Any

from PIL import Image, ImageDraw
from qk80_sdk import (
    DEFAULT_TITLE_FONT_SPECS,
    LCD_HEIGHT,
    LCD_WIDTH,
    FontChain,
    LivePlugin,
    load_font,
)

BG = (10, 11, 13)
TEXT_MAIN = (244, 246, 248)
TEXT_DIM = (140, 148, 164)

ACCENTS = {
    "blue": (88, 166, 255),
    "green": (46, 224, 138),
    "coral": (255, 92, 76),
}


class MyStarterPlugin(LivePlugin):
    """Example plugin demonstrating config_schema and multilingual fonts."""

    name = "my-plugin"
    description = "Short one-line description shown in the Marketplace and CLI"
    default_fps = 1.0
    standby_text = "MyPlugin paused"

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        super().__init__(config)
        self._font_header = FontChain(DEFAULT_TITLE_FONT_SPECS, 20)
        self._font_body = load_font(14)

    def on_config_change(self, config: dict[str, Any]) -> None:
        # Called before on_start() and whenever the user changes a setting live.
        super().on_config_change(config)

    def render(self, elapsed_s: float) -> Image.Image | None:
        accent = ACCENTS.get(self.config.get("theme", "blue"), ACCENTS["blue"])
        label = str(self.config.get("label", "HELLO WORLD"))
        show_uptime = bool(self.config.get("show_uptime", True))

        img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), BG)
        draw = ImageDraw.Draw(img)

        # Multilingual-safe header (never renders CJK/Cyrillic/symbols as tofu boxes)
        ribbon, _ = self._font_header.render_ribbon(label, accent, 28, bg_color=BG)
        img.paste(ribbon.crop((0, 0, min(ribbon.width, LCD_WIDTH - 48), 28)), (24, 34))

        draw.line((24, 72, LCD_WIDTH - 24, 72), fill=accent, width=2)

        if show_uptime:
            mins, secs = divmod(int(elapsed_s), 60)
            draw.text((24, 92), f"Uptime: {mins:02d}:{secs:02d}", font=self._font_body, fill=TEXT_MAIN)

        draw.text((24, 128), "Edit plugins/<id>/main.py", font=self._font_body, fill=TEXT_DIM)
        return img
