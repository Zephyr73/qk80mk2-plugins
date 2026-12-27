"""Steam Now-Playing plugin for the QK80 MK2 'Live' theme.

Reads ``HKCU\\Software\\Valve\\Steam`` on Windows to detect the running game,
parses local ``appmanifest_<appid>.acf`` for the title, fetches Store cover art
on a background thread (with procedural fallback when offline), and displays
live session playtime. Returns ``None`` when no Steam game is running (with a
10-second grace buffer for launcher transitions).
"""

from __future__ import annotations

import io
import math
import random
import re
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter
from qk80_sdk import (
    DEFAULT_TITLE_FONT_SPECS,
    LCD_HEIGHT,
    LCD_WIDTH,
    FontChain,
    LivePlugin,
    MarqueeRenderer,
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
        border=(52, 56, 66),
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

_ACF_NAME_RE = re.compile(r'"name"\s+"([^"]+)"', re.IGNORECASE)
_VDF_PATH_RE = re.compile(r'"path"\s+"([^"]+)"', re.IGNORECASE)


@dataclass
class GameInfo:
    app_id: int
    title: str
    session_s: float
    cover: Image.Image | None = None


def _format_duration(seconds: float) -> str:
    s = max(0, int(seconds))
    hrs, rem = divmod(s, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs:02d}h {mins:02d}m"
    return f"{mins:02d}m {secs:02d}s"


def _procedural_cover(app_id: int, w: int, h: int, pal: ThemePalette) -> Image.Image:
    """Crisp dark geometric cover art used offline or while Store art downloads."""
    rng = random.Random(app_id ^ 0x514B)
    img = Image.new("RGB", (w, h), pal.card_bg)
    px = img.load()
    ar, ag, ab = pal.accent
    br, bg, bb = pal.card_bg

    for y in range(h):
        t = y / max(1, h - 1)
        mix = 0.28 * (t ** 1.4)
        r = int(br * (1 - mix) + ar * mix)
        g = int(bg * (1 - mix) + ag * mix)
        b = int(bb * (1 - mix) + ab * mix)
        for x in range(w):
            px[x, y] = (r, g, b)

    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)

    # Diagonal light streak + subtle synth horizon grid
    for _ in range(3):
        x0 = rng.randint(-10, w)
        stripe_w = rng.randint(10, 26)
        od.polygon(
            [(x0, h), (x0 + stripe_w, h), (x0 + stripe_w + 36, 0), (x0 + 36, 0)],
            fill=pal.accent + (38,),
        )

    horizon_y = int(h * 0.62)
    for gy in range(horizon_y, h, 8):
        alpha = int(45 + 65 * ((gy - horizon_y) / max(1, h - horizon_y)))
        od.line((0, gy, w, gy), fill=pal.accent + (alpha,), width=1)
    for i in range(-4, 5):
        bx = w // 2 + i * 28
        tx = w // 2 + i * 7
        od.line((tx, horizon_y, bx, h), fill=pal.accent + (60,), width=1)

    # Glowing stylized sun/emblem
    cx, cy, rad = w // 2, int(h * 0.44), 19
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse((cx - rad - 10, cy - rad - 10, cx + rad + 10, cy + rad + 10), fill=pal.accent + (85,))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=5))
    img = Image.alpha_composite(img.convert("RGBA"), glow)
    img = Image.alpha_composite(img, overlay)
    draw = ImageDraw.Draw(img)
    draw.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=pal.accent, outline=pal.text_main, width=1)

    # Subtle scanline cutouts clipped neatly inside the emblem
    for sy in range(cy + 2, cy + rad, 5):
        dy = sy - cy
        half_w = int(math.sqrt(max(0, rad * rad - dy * dy)))
        if half_w > 1:
            draw.line((cx - half_w, sy, cx + half_w, sy), fill=pal.card_bg, width=2)

    return img.convert("RGB")


def _read_steam_registry() -> tuple[int, Path | None]:
    if sys.platform != "win32":
        return 0, None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            try:
                app_id, _ = winreg.QueryValueEx(key, "RunningAppID")
                app_id = int(app_id)
            except OSError:
                app_id = 0
            try:
                steam_path_str, _ = winreg.QueryValueEx(key, "SteamPath")
                steam_path = Path(str(steam_path_str))
            except OSError:
                steam_path = None
            return app_id, steam_path
    except Exception:
        return 0, None


def _find_steam_game_title(steam_path: Path | None, app_id: int) -> str:
    if steam_path is None or app_id <= 0:
        return f"Steam App {app_id}"
    libraries: list[Path] = [steam_path]
    vdf = steam_path / "steamapps" / "libraryfolders.vdf"
    if vdf.is_file():
        try:
            text = vdf.read_text(encoding="utf-8", errors="ignore")
            for match in _VDF_PATH_RE.findall(text):
                p = Path(match.replace("\\\\", "\\"))
                if p.is_dir() and p not in libraries:
                    libraries.append(p)
        except OSError:
            pass

    for lib in libraries:
        manifest = lib / "steamapps" / f"appmanifest_{app_id}.acf"
        if manifest.is_file():
            try:
                text = manifest.read_text(encoding="utf-8", errors="ignore")
                m = _ACF_NAME_RE.search(text)
                if m:
                    return m.group(1).strip()
            except OSError:
                continue
    return f"App {app_id}"


def _fetch_cover_bytes(app_id: int) -> Image.Image | None:
    url = f"https://cdn.cloudflare.steamstatic.com/steam/apps/{app_id}/header.jpg"
    req = urllib.request.Request(url, headers={"User-Agent": "qk80-live/0.2"})
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            data = resp.read(2_000_000)
        return Image.open(io.BytesIO(data)).convert("RGB")
    except Exception:
        return None


class SteamNowPlayingPlugin(LivePlugin):
    """Displays the currently running Steam game and live session playtime."""

    name = "steam"
    description = "Active Steam game, cover art, AppID & live session playtime"
    default_fps = 1.0
    standby_text = "No Steam game running"
    idle_grace_s = 10.0

    def __init__(
        self,
        config: dict[str, Any] | None = None,
        *,
        idle_grace_s: float = 10.0,
    ) -> None:
        super().__init__(config)
        self.idle_grace_s = max(0.0, float(idle_grace_s))
        self._font_title = FontChain(DEFAULT_TITLE_FONT_SPECS, 16)
        self._font_label = load_font(11)
        self._font_time = load_font(22)
        self._font_meta = load_font(12)
        self._marquee = MarqueeRenderer()
        self._theme_name = "obsidian"
        self._palette = THEMES["obsidian"]
        self._lock = threading.Lock()
        self._cover_cache: dict[int, Image.Image | None] = {}
        self._fetching_ids: set[int] = set()
        self._active_app_id = 0
        self._active_title = ""
        self._session_t0 = 0.0
        self._missing_since: float | None = None
        self._last_info: GameInfo | None = None
        if config:
            self.on_config_change(config)

    @property
    def theme_name(self) -> str:
        return self._theme_name

    def on_config_change(self, config: dict[str, Any]) -> None:
        super().on_config_change(config)
        req = str(config.get("theme", "obsidian")).strip().lower()
        new_theme = req if req in THEMES else "obsidian"
        if new_theme != self._theme_name:
            self._theme_name = new_theme
            self._palette = THEMES[new_theme]
            self._marquee.clear()

    def on_start(self) -> None:
        self._active_app_id = 0
        self._active_title = ""
        self._session_t0 = time.monotonic()
        self._missing_since = None
        self._last_info = None

    def _poll_steam(self) -> tuple[int, Path | None]:
        return _read_steam_registry()

    def _ensure_cover_async(self, app_id: int) -> None:
        with self._lock:
            if app_id in self._cover_cache or app_id in self._fetching_ids:
                return
            self._fetching_ids.add(app_id)

        def worker() -> None:
            img = _fetch_cover_bytes(app_id)
            with self._lock:
                self._cover_cache[app_id] = img
                self._fetching_ids.discard(app_id)

        threading.Thread(target=worker, daemon=True, name=f"qk80-steam-art-{app_id}").start()

    def render(self, elapsed_s: float) -> Image.Image | None:
        now = time.monotonic()
        app_id, steam_path = self._poll_steam()
        if app_id <= 0:
            if self._last_info is None:
                return None
            if self._missing_since is None:
                self._missing_since = now
            if (now - self._missing_since) < self.idle_grace_s:
                return self.render_game(self._last_info, scroll_t=max(0.0, now - self._session_t0))
            self._last_info = None
            self._active_app_id = 0
            self._missing_since = None
            return None

        self._missing_since = None
        if app_id != self._active_app_id:
            self._active_app_id = app_id
            self._active_title = _find_steam_game_title(steam_path, app_id)
            self._session_t0 = now
            self._ensure_cover_async(app_id)

        with self._lock:
            cover = self._cover_cache.get(app_id)

        info = GameInfo(
            app_id=app_id,
            title=self._active_title,
            session_s=max(0.0, now - self._session_t0),
            cover=cover,
        )
        self._last_info = info
        return self.render_game(info, scroll_t=max(0.0, now - self._session_t0))

    def render_preview(self, elapsed_s: float) -> Image.Image:
        demo = GameInfo(
            app_id=1091500,
            title="CYBER DRIFT 2077",
            session_s=8045.0 + max(0.0, elapsed_s),
            cover=None,
        )
        return self.render_game(demo, scroll_t=max(0.0, elapsed_s))

    def render_game(self, info: GameInfo, *, scroll_t: float = 0.0) -> Image.Image:
        pal = self._palette
        canvas = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), pal.bg)
        draw = ImageDraw.Draw(canvas)

        # Left cover art (126x80 Steam header proportions)
        art_x, art_y, art_w, art_h = 14, 26, 126, 80
        if info.cover is not None:
            cover = info.cover.convert("RGB").resize((art_w, art_h), Image.Resampling.LANCZOS)
        else:
            cover = _procedural_cover(info.app_id, art_w, art_h, pal)
        canvas.paste(cover, (art_x, art_y))
        draw.rectangle(
            (art_x - 1, art_y - 1, art_x + art_w, art_y + art_h),
            outline=pal.border,
            width=1,
        )

        # AppID chip under cover art
        draw.rectangle((art_x, 118, art_x + art_w, 144), fill=pal.card_bg, outline=pal.border, width=1)
        draw.text((art_x + 8, 125), f"APPID {info.app_id}", font=self._font_label, fill=pal.text_dim)

        # Right column details
        rx = 154
        rw = LCD_WIDTH - rx - 14  # 152 px

        # Status badge
        draw.rectangle((rx, 26, rx + 92, 43), fill=pal.accent_dim, outline=pal.accent, width=1)
        draw.text((rx + 8, 29), "NOW PLAYING", font=self._font_label, fill=pal.text_main)

        # Multilingual marquee title
        self._marquee.draw(
            canvas,
            "steam_title",
            info.title.strip().upper(),
            self._font_title,
            pal.text_main,
            rx,
            52,
            rw,
            28,
            scroll_t,
            bg_color=pal.bg,
            speed_px_s=28.0,
        )

        # Divider line
        draw.line((rx, 88, rx + rw, 88), fill=pal.border, width=1)

        # Session playtime
        draw.text((rx, 98), "SESSION TIME", font=self._font_label, fill=pal.text_dim)
        draw.text((rx, 114), _format_duration(info.session_s), font=self._font_time, fill=pal.accent)

        # Bottom subtle status dot
        pulse = int(128 + 127 * math.sin(scroll_t * 2.5))
        dot_c = (
            (pal.accent[0] * pulse) // 255,
            (pal.accent[1] * pulse) // 255,
            (pal.accent[2] * pulse) // 255,
        )
        draw.rectangle((rx, 146, rx + 6, 152), fill=dot_c)
        draw.text((rx + 12, 142), "STEAM LIVE", font=self._font_label, fill=pal.text_dim)

        return canvas
