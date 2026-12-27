"""Pixel-art Tamagotchi virtual pet plugin for the QK80 MK2 'Live' theme.

Displays an animated pixel companion with idle bounce, blinking eyes, heart
sparkle, and optional night-time sleep mode (23:00..07:00). Persists simple
pet age/stat state cleanly to disk so your companion grows across sessions.
"""

from __future__ import annotations

import datetime
import json
import math
import os
import time
from dataclasses import dataclass
from pathlib import Path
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


@dataclass(frozen=True)
class ThemePalette:
    bg: tuple[int, int, int]
    card_bg: tuple[int, int, int]
    border: tuple[int, int, int]
    accent: tuple[int, int, int]
    accent_dim: tuple[int, int, int]
    text_main: tuple[int, int, int]
    text_dim: tuple[int, int, int]


THEMES: dict[str, ThemePalette] = {
    "obsidian": ThemePalette(
        bg=(10, 11, 13),
        card_bg=(18, 20, 24),
        border=(46, 50, 58),
        accent=(255, 75, 62),
        accent_dim=(68, 34, 36),
        text_main=(244, 246, 248),
        text_dim=(140, 148, 164),
    ),
    "midnight": ThemePalette(
        bg=(8, 12, 18),
        card_bg=(14, 22, 32),
        border=(46, 68, 92),
        accent=(56, 200, 255),
        accent_dim=(24, 52, 72),
        text_main=(238, 246, 255),
        text_dim=(126, 152, 178),
    ),
    "emerald": ThemePalette(
        bg=(8, 13, 11),
        card_bg=(14, 24, 20),
        border=(46, 74, 62),
        accent=(46, 224, 138),
        accent_dim=(24, 58, 44),
        text_main=(238, 250, 244),
        text_dim=(126, 164, 146),
    ),
    "amber": ThemePalette(
        bg=(13, 11, 8),
        card_bg=(24, 20, 14),
        border=(78, 62, 42),
        accent=(255, 176, 46),
        accent_dim=(66, 48, 26),
        text_main=(252, 245, 232),
        text_dim=(172, 148, 118),
    ),
}

# 16x14 pixel sprite matrices: '.' empty, 'O' outline/eyes, 'B' body, 'S' shade, 'C' blush, 'H' highlight
_SPRITE_AWAKE = (
    "....OO....OO....",
    "...OBBO..OBBO...",
    "...OBBBOOBBBO...",
    "..OBBBBBBBBBBO..",
    ".OBBHHBBBBBBBBO.",
    ".OBBBBBBBBBBBBO.",
    "OBBBOBBBBBOBBBBO",
    "OBBCBBBBBBBCBBBO",
    "OBBBBBBOOBBBBBBO",
    "OBBSSSSSSSSSSBBO",
    ".OBBSSSSSSSSBBO.",
    "..OOBBB..BBBOO..",
    "..OO.OO..OO.OO..",
    "................",
)

_SPRITE_BLINK = (
    "....OO....OO....",
    "...OBBO..OBBO...",
    "...OBBBOOBBBO...",
    "..OBBBBBBBBBBO..",
    ".OBBHHBBBBBBBBO.",
    ".OBBBBBBBBBBBBO.",
    "OBBOOBBBBBBOOBBO",
    "OBBCBBBBBBBCBBBO",
    "OBBBBBBOOBBBBBBO",
    "OBBSSSSSSSSSSBBO",
    ".OBBSSSSSSSSBBO.",
    "..OOBBB..BBBOO..",
    "..OO.OO..OO.OO..",
    "................",
)

_SPRITE_SLEEP = (
    "................",
    "................",
    "...OO....OO.....",
    "..OBBO..OBBO....",
    "..OBBBOOBBBO....",
    ".OBBBBBBBBBBO...",
    "OBBHHBBBBBBBBO..",
    "OBBBOOBBBBOOBBO.",
    "OBBCBBBBBBBCBBBO",
    "OBBSSSSSSSSSSBBO",
    ".OOBBBBBBBBBBOO.",
    "..OOOOOOOOOOOO..",
    "................",
    "................",
)

_HEART = (
    ".AA.AA.",
    "AAAAAAA",
    "AAAAAAA",
    ".AAAAA.",
    "..AAA..",
    "...A...",
)


def _state_file_path() -> Path:
    custom = os.environ.get("QK80_DATA_DIR")
    if custom:
        return Path(custom) / "pet_state.json"
    return Path.home() / ".qk80_pet.json"


def _load_pet_state() -> dict[str, Any]:
    path = _state_file_path()
    now = time.time()
    default = {
        "born_ts": now,
        "last_ts": now,
        "hunger": 82.0,
        "happiness": 90.0,
        "energy": 78.0,
    }
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                default.update(data)
    except Exception:
        pass
    return default


def _save_pet_state(state: dict[str, Any]) -> None:
    path = _state_file_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        tmp.replace(path)
    except Exception:
        pass


def _draw_matrix(
    draw: ImageDraw.ImageDraw,
    matrix: tuple[str, ...],
    x0: int,
    y0: int,
    scale: int,
    palette_map: dict[str, tuple[int, int, int]],
    *,
    flip_x: bool = False,
) -> None:
    for r, row in enumerate(matrix):
        cols = reversed(row) if flip_x else row
        for c, ch in enumerate(cols):
            color = palette_map.get(ch)
            if color is None:
                continue
            px = x0 + c * scale
            py = y0 + r * scale
            draw.rectangle((px, py, px + scale - 1, py + scale - 1), fill=color)


class TamagotchiPetPlugin(LivePlugin):
    """Animated pixel-art virtual pet with day/night cycle and persistent age."""

    name = "pet"
    description = "Pixel-art Tamagotchi pet with bounce animations, sleep cycle & persistent stats"
    default_fps = 6.0
    standby_text = "Pet sleeping"

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        super().__init__(config)
        self._font_name = FontChain(DEFAULT_TITLE_FONT_SPECS, 15)
        self._font_small = load_font(11)
        self._pet_name = "MOCHI"
        self._theme_name = "obsidian"
        self._palette = THEMES["obsidian"]
        self._sleep_at_night = True
        self._state: dict[str, Any] = _load_pet_state()
        self._last_save_t = 0.0
        if config:
            self.on_config_change(config)

    def on_config_change(self, config: dict[str, Any]) -> None:
        super().on_config_change(config)
        self._pet_name = (str(config.get("pet_name", "MOCHI")).strip() or "MOCHI").upper()
        req = str(config.get("theme", "obsidian")).strip().lower()
        self._theme_name = req if req in THEMES else "obsidian"
        self._palette = THEMES[self._theme_name]
        self._sleep_at_night = bool(config.get("sleep_at_night", True))

    def on_start(self) -> None:
        self._state = _load_pet_state()
        self._last_save_t = time.monotonic()

    def on_stop(self) -> None:
        self._state["last_ts"] = time.time()
        _save_pet_state(self._state)

    def _is_sleeping(self) -> bool:
        if not self._sleep_at_night:
            return False
        hour = datetime.datetime.now().hour
        return hour >= 23 or hour < 7

    def render(self, elapsed_s: float) -> Image.Image:
        sleeping = self._is_sleeping()
        age_days = max(1, int((time.time() - float(self._state.get("born_ts", time.time()))) // 86400) + 1)

        # Gentle rhythmic oscillation of mood/energy stats while alive
        if time.monotonic() - self._last_save_t >= 60.0:
            self._state["last_ts"] = time.time()
            _save_pet_state(self._state)
            self._last_save_t = time.monotonic()

        return self.render_pet(
            elapsed_s,
            sleeping=sleeping,
            age_days=age_days,
            food=int(self._state.get("hunger", 82)),
            mood=int(self._state.get("happiness", 90)),
            energy=int(self._state.get("energy", 78)),
        )

    def render_preview(self, elapsed_s: float) -> Image.Image:
        return self.render_pet(
            elapsed_s,
            sleeping=False,
            age_days=4,
            food=86,
            mood=92,
            energy=78,
        )

    def _draw_stat_bar(
        self,
        draw: ImageDraw.ImageDraw,
        x: int,
        y: int,
        label: str,
        pct: int,
        pal: ThemePalette,
    ) -> None:
        draw.text((x, y), label, font=self._font_small, fill=pal.text_dim)
        bx = x + 32
        bw = 52
        draw.rectangle((bx, y + 2, bx + bw, y + 10), fill=pal.card_bg, outline=pal.border, width=1)
        fill_w = max(0, int(round((bw - 2) * max(0, min(100, pct)) / 100.0)))
        if fill_w > 0:
            draw.rectangle((bx + 1, y + 3, bx + 1 + fill_w, y + 9), fill=pal.accent)

    def render_pet(
        self,
        elapsed_s: float,
        *,
        sleeping: bool,
        age_days: int,
        food: int,
        mood: int,
        energy: int,
    ) -> Image.Image:
        pal = self._palette
        img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), pal.bg)
        draw = ImageDraw.Draw(img)

        # Top HUD strip
        ribbon, _ = self._font_name.render_ribbon(self._pet_name, pal.text_main, 22, bg_color=pal.bg)
        img.paste(ribbon.crop((0, 0, min(ribbon.width, 160), 22)), (16, 10))

        badge = f"DAY {age_days}"
        draw.rectangle((LCD_WIDTH - 68, 12, LCD_WIDTH - 16, 29), fill=pal.accent_dim, outline=pal.accent, width=1)
        draw.text((LCD_WIDTH - 60, 14), badge, font=self._font_small, fill=pal.text_main)

        # Enclosure border & floor line
        ex0, ey0, ex1, ey1 = 16, 36, LCD_WIDTH - 16, 136
        draw.rectangle((ex0, ey0, ex1, ey1), fill=pal.card_bg, outline=pal.border, width=1)
        floor_y = 122
        draw.line((ex0 + 6, floor_y, ex1 - 6, floor_y), fill=pal.border, width=1)

        # Sprite colors derived from active theme
        cmap = {
            "O": (40, 44, 54),
            "B": pal.text_main,
            "S": (188, 194, 206),
            "C": pal.accent,
            "H": (255, 255, 255),
            "A": pal.accent,
        }

        scale = 4
        if sleeping:
            bob = int(round(math.sin(elapsed_s * 1.4) * 1.5))
            sx = (LCD_WIDTH - 16 * scale) // 2
            sy = floor_y - 12 * scale + bob
            _draw_matrix(draw, _SPRITE_SLEEP, sx, sy, scale, cmap)
            # Floating Zzz
            z_off = int((elapsed_s * 8.0) % 14)
            draw.text((sx + 68, sy - 6 - z_off // 2), "Z", font=self._font_name.entries[0][0], fill=pal.accent)
            draw.text((sx + 80, sy - 16 - z_off // 2), "z", font=self._font_small, fill=pal.text_dim)
        else:
            walk_x = int(round(math.sin(elapsed_s * 0.7) * 44))
            facing_left = math.cos(elapsed_s * 0.7) < 0
            bounce_y = int(round(abs(math.sin(elapsed_s * 3.8)) * 7))
            blink = (elapsed_s % 3.6) > 3.35
            sprite = _SPRITE_BLINK if blink else _SPRITE_AWAKE

            sx = (LCD_WIDTH - 16 * scale) // 2 + walk_x
            sy = floor_y - 13 * scale - bounce_y
            # Floor shadow
            sh_w = 24 - bounce_y
            draw.ellipse(
                (sx + 32 - sh_w, floor_y + 1, sx + 32 + sh_w, floor_y + 6),
                fill=(10, 11, 13),
            )
            _draw_matrix(draw, sprite, sx, sy, scale, cmap, flip_x=facing_left)

            # Floating pixel heart above pet
            h_bob = int(round(math.sin(elapsed_s * 3.0) * 3))
            _draw_matrix(draw, _HEART, sx + 56, sy - 12 + h_bob, 2, cmap)

        # Bottom compact stat bars
        self._draw_stat_bar(draw, 16, 147, "FOOD", food, pal)
        self._draw_stat_bar(draw, 118, 147, "MOOD", mood, pal)
        self._draw_stat_bar(draw, 220, 147, "ENER", energy, pal)

        return img
