"""Now-Playing Music Player plugin for the QK80 MK2 'Live' theme.

Renders a 320x172 now-playing card with:
  - Selectable dark LZO1X-friendly theme palette (obsidian, midnight, emerald, amber)
  - Left 108x108 square album art with crisp 1px border
  - Bold uppercase white title + muted slate uppercase artist
  - Multilingual TTF/TTC cmap FontChain fallback + MP3-player carousel marquee
  - 3-row glowing dotted progress bar with hollow diamond playhead
  - Monospace MM:SS elapsed / duration timestamps
  - Automatic Windows SMTC live media detection when available
"""

from __future__ import annotations

import asyncio
import datetime
import io
import math
import random
import sys
import time
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageDraw, ImageFilter
from qk80_sdk import (
    DEFAULT_ARTIST_FONT_SPECS,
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
    art_border: tuple[int, int, int]
    title: tuple[int, int, int]
    artist: tuple[int, int, int]
    time_text: tuple[int, int, int]
    dot_filled: tuple[int, int, int]
    dot_glow: tuple[int, int, int]
    diamond_fill: tuple[int, int, int]
    diamond_outline: tuple[int, int, int]
    dot_unfilled: tuple[int, int, int]


THEMES: dict[str, ThemePalette] = {
    "obsidian": ThemePalette(
        bg=(10, 11, 13),                # #0A0B0D
        art_border=(59, 63, 74),        # #3B3F4A
        title=(244, 246, 248),          # #F4F6F8
        artist=(140, 148, 164),         # #8C94A4
        time_text=(228, 232, 238),      # #E4E8EE
        dot_filled=(255, 75, 62),       # #FF4B3E
        dot_glow=(255, 48, 36),
        diamond_fill=(38, 12, 12),
        diamond_outline=(255, 115, 102),
        dot_unfilled=(68, 34, 36),      # #442224
    ),
    "midnight": ThemePalette(
        bg=(8, 12, 18),                 # #080C12
        art_border=(46, 68, 92),        # #2E445C
        title=(238, 246, 255),          # #EEF6FF
        artist=(126, 152, 178),         # #7E98B2
        time_text=(218, 234, 250),      # #DAEAFA
        dot_filled=(56, 200, 255),      # #38C8FF
        dot_glow=(34, 172, 255),
        diamond_fill=(10, 32, 48),
        diamond_outline=(138, 224, 255),
        dot_unfilled=(28, 48, 66),      # #1C3042
    ),
    "emerald": ThemePalette(
        bg=(8, 13, 11),                 # #080D0B
        art_border=(46, 74, 62),        # #2E4A3E
        title=(238, 250, 244),          # #EEFAF4
        artist=(126, 164, 146),         # #7EA492
        time_text=(218, 242, 230),      # #DAF2E6
        dot_filled=(46, 224, 138),      # #2EE08A
        dot_glow=(28, 198, 114),
        diamond_fill=(10, 38, 24),
        diamond_outline=(134, 242, 188),
        dot_unfilled=(28, 56, 44),      # #1C382C
    ),
    "amber": ThemePalette(
        bg=(13, 11, 8),                 # #0D0B08
        art_border=(78, 62, 42),        # #4E3E2A
        title=(252, 245, 232),          # #FCF5E8
        artist=(172, 148, 118),         # #AC9476
        time_text=(244, 232, 210),      # #F4E8D2
        dot_filled=(255, 176, 46),      # #FFB02E
        dot_glow=(245, 148, 24),
        diamond_fill=(44, 28, 10),
        diamond_outline=(255, 210, 120),
        dot_unfilled=(66, 48, 26),      # #42301A
    ),
}


def _format_mmss(seconds: float) -> str:
    s = max(0, int(seconds))
    return f"{s // 60:02d}:{s % 60:02d}"


def _generate_space_horizon_art(size: int = 108, seed: int = 42) -> Image.Image:
    """Procedural starry horizon + dual moons + coral-lit ridges."""
    rng = random.Random(seed)
    img = Image.new("RGB", (size, size), (8, 9, 13))
    px = img.load()

    for y in range(size):
        t = y / (size - 1)
        if t < 0.45:
            u = t / 0.45
            r = int(8 + 20 * (u ** 2))
            g = int(9 + 14 * (u ** 2))
            b = int(14 + 16 * (u ** 2))
        elif t < 0.72:
            u = (t - 0.45) / 0.27
            r = int(28 + 168 * (u ** 1.25))
            g = int(23 + 82 * (u ** 1.35))
            b = int(30 + 72 * (u ** 1.3))
        else:
            u = (t - 0.72) / 0.28
            r = int(196 * (1 - u) + 32 * u)
            g = int(105 * (1 - u) + 22 * u)
            b = int(102 * (1 - u) + 28 * u)
        for x in range(size):
            px[x, y] = (r, g, b)

    nebula = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    nd = ImageDraw.Draw(nebula)
    for i in range(60):
        u = i / 59.0
        nx = int(size * (0.45 + 0.55 * u) + rng.uniform(-7, 7))
        ny = int(size * (0.50 - 0.48 * u) + rng.uniform(-7, 7))
        rad = rng.randint(4, 11)
        alpha = rng.randint(8, 22)
        nd.ellipse((nx - rad, ny - rad, nx + rad, ny + rad), fill=(215, 200, 210, alpha))
    nebula = nebula.filter(ImageFilter.GaussianBlur(radius=3))
    img = Image.alpha_composite(img.convert("RGBA"), nebula).convert("RGB")
    draw = ImageDraw.Draw(img, "RGBA")

    for _ in range(95):
        sx = rng.randint(1, size - 2)
        sy = rng.randint(1, int(size * 0.56))
        br = rng.randint(145, 255)
        draw.point((sx, sy), fill=(br, br, min(255, br + 10), rng.randint(110, 240)))
    for sx, sy in ((22, 16), (78, 12), (91, 34), (48, 26)):
        draw.ellipse((sx - 1, sy - 1, sx + 1, sy + 1), fill=(255, 245, 240, 235))

    mx, my, mr = int(size * 0.58), int(size * 0.60), int(size * 0.25)
    moon_glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gd = ImageDraw.Draw(moon_glow)
    gd.ellipse((mx - mr - 9, my - mr - 9, mx + mr + 9, my + mr + 9), fill=(255, 145, 120, 65))
    moon_glow = moon_glow.filter(ImageFilter.GaussianBlur(radius=5))
    img = Image.alpha_composite(img.convert("RGBA"), moon_glow)

    moon = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    mpx = moon.load()
    for y in range(max(0, my - mr), min(size, my + mr + 1)):
        for x in range(max(0, mx - mr), min(size, mx + mr + 1)):
            dx = (x - mx) / mr
            dy = (y - my) / mr
            dist2 = dx * dx + dy * dy
            if dist2 <= 1.0:
                dz = math.sqrt(1.0 - dist2)
                dot = max(0.0, (-0.55 * dx + 0.55 * dy + 0.45 * dz))
                crater = 0.08 * math.sin(x * 0.45) * math.cos(y * 0.42)
                lit = min(1.0, max(0.06, dot * 1.15 + crater))
                rr = int(38 + 210 * lit)
                gg = int(34 + 172 * (lit ** 1.1))
                bb = int(42 + 160 * (lit ** 1.15))
                mpx[x, y] = (rr, gg, bb, 255)
    img = Image.alpha_composite(img, moon)

    sx, sy, sr = int(size * 0.22), int(size * 0.30), int(size * 0.11)
    smoon = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    sd = ImageDraw.Draw(smoon)
    sd.ellipse((sx - sr, sy - sr, sx + sr, sy + sr), fill=(212, 204, 212, 255))
    sd.ellipse((sx - sr + 4, sy - sr - 4, sx + sr + 4, sy + sr - 4), fill=(18, 17, 23, 255))
    smask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(smask).ellipse((sx - sr, sy - sr, sx + sr, sy + sr), fill=255)
    img.paste(smoon.convert("RGB"), (0, 0), smask)

    draw = ImageDraw.Draw(img, "RGBA")

    def ridge(base_y: int, amp: float, phase: float, color: tuple[int, int, int]) -> None:
        pts: list[tuple[int, int]] = [(0, size)]
        for x in range(0, size + 2, 2):
            h = (
                math.sin(x * 0.09 + phase) * amp
                + math.sin(x * 0.21 + phase * 1.7) * (amp * 0.45)
                + math.cos(x * 0.37 - phase) * (amp * 0.2)
            )
            pts.append((x, int(base_y - abs(h) + amp * 0.35)))
        pts.append((size, size))
        draw.polygon(pts, fill=color + (255,))

    ridge(int(size * 0.67), 13.0, 0.8, (54, 41, 49))
    ridge(int(size * 0.74), 16.0, 2.3, (29, 23, 30))

    valley = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    vd = ImageDraw.Draw(valley)
    vd.ellipse((int(size * 0.10), int(size * 0.77), int(size * 0.90), int(size * 0.89)), fill=(224, 118, 108, 115))
    valley = valley.filter(ImageFilter.GaussianBlur(radius=4))
    img = Image.alpha_composite(img, valley)
    draw = ImageDraw.Draw(img, "RGBA")

    ridge(int(size * 0.84), 14.0, 4.1, (14, 13, 18))
    return img.convert("RGB")


@dataclass
class TrackInfo:
    title: str
    artist: str
    elapsed_s: float
    duration_s: float
    album_art: Image.Image | None = None
    is_playing: bool = True


def demo_track(t_sec: float = 0.0) -> TrackInfo:
    """Cycle demo tracks starting at MIDNIGHT HORIZON / ASTRO CADET (01:42 / 03:28)."""
    tracks = [
        ("MIDNIGHT HORIZON", "ASTRO CADET", 208.0, 102.0),
        ("NEON DRIFT", "SOLAR ECHO", 245.0, 0.0),
        ("STATIC DREAMS", "NIGHT SIGNAL", 192.0, 0.0),
    ]
    title, artist, dur, start_ofs = tracks[0]
    pos = start_ofs + max(0.0, t_sec)
    if pos < dur:
        return TrackInfo(title=title, artist=artist, elapsed_s=pos, duration_s=dur)
    rem = pos - dur
    for title, artist, dur, _ in tracks[1:]:
        if rem < dur:
            return TrackInfo(title=title, artist=artist, elapsed_s=rem, duration_s=dur)
        rem -= dur
    title, artist, dur, _ = tracks[0]
    return TrackInfo(title=title, artist=artist, elapsed_s=rem % dur, duration_s=dur)


def _crop_square(img: Image.Image) -> Image.Image:
    w, h = img.size
    if w == h:
        return img
    side = min(w, h)
    left = (w - side) // 2
    top = (h - side) // 2
    return img.crop((left, top, left + side, top + side))


def _smtc_available() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winrt.windows.media.control  # noqa: F401
        return True
    except Exception:
        return False


class WindowsSmtcReader:
    """Reads the active Windows SMTC media session (browsers, Spotify, etc.)."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._manager = None
        self._art_cache_key: tuple[str, str] | None = None
        self._art_cache_img: Image.Image | None = None

    def close(self) -> None:
        if not self._loop.is_closed():
            self._loop.close()

    def _pick_session(self, manager, playback_status_enum):
        sessions = list(manager.get_sessions())
        for s in sessions:
            try:
                if s.get_playback_info().playback_status == playback_status_enum.PLAYING:
                    return s
            except Exception:
                continue
        session = manager.get_current_session()
        if session is not None:
            return session
        return sessions[0] if sessions else None

    async def _fetch_thumbnail(self, thumb_ref) -> Image.Image | None:
        if thumb_ref is None:
            return None
        from winrt.windows.storage.streams import DataReader

        stream = await thumb_ref.open_read_async()
        size = int(stream.size)
        if size <= 0 or size > 10_000_000:
            return None
        reader = DataReader(stream)
        try:
            loaded = await reader.load_async(size)
            if loaded <= 0:
                return None
            buf = bytearray(loaded)
            reader.read_bytes(buf)
        finally:
            reader.close()
        img = Image.open(io.BytesIO(bytes(buf))).convert("RGB")
        return _crop_square(img)

    async def _poll_async(self) -> TrackInfo | None:
        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as SessionManager,
            GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
        )

        if self._manager is None:
            self._manager = await SessionManager.request_async()

        session = self._pick_session(self._manager, PlaybackStatus)
        if session is None:
            return None

        props = await session.try_get_media_properties_async()
        if props is None:
            return None
        title = (props.title or "").strip()
        artist = (props.artist or props.album_artist or "").strip()
        if not title and not artist:
            return None

        cache_key = (title, artist)
        if cache_key != self._art_cache_key:
            art_img: Image.Image | None = None
            try:
                art_img = await self._fetch_thumbnail(props.thumbnail)
            except Exception:
                art_img = None
            self._art_cache_key = cache_key
            self._art_cache_img = art_img
        else:
            art_img = self._art_cache_img

        pb = session.get_playback_info()
        is_playing = bool(pb.playback_status == PlaybackStatus.PLAYING)

        tl = session.get_timeline_properties()
        start_s = tl.start_time.total_seconds() if tl.start_time else 0.0
        end_s = tl.end_time.total_seconds() if tl.end_time else 0.0
        pos_s = tl.position.total_seconds() if tl.position else 0.0
        duration_s = max(0.0, end_s - start_s)
        elapsed_s = max(0.0, pos_s - start_s)

        if is_playing and tl.last_updated_time is not None:
            try:
                lut = tl.last_updated_time
                if isinstance(lut, datetime.datetime) and lut.year >= 2000:
                    now = datetime.datetime.now(datetime.timezone.utc)
                    lut_utc = lut if lut.tzinfo is not None else lut.replace(tzinfo=datetime.timezone.utc)
                    delta = (now - lut_utc).total_seconds()
                    if 0.0 <= delta <= 3600.0:
                        elapsed_s += delta
            except Exception:
                pass

        if duration_s > 0.0:
            elapsed_s = min(duration_s, elapsed_s)

        return TrackInfo(
            title=title or "UNKNOWN",
            artist=artist or "UNKNOWN",
            elapsed_s=elapsed_s,
            duration_s=duration_s,
            album_art=art_img,
            is_playing=is_playing,
        )

    def poll(self) -> TrackInfo | None:
        return self._loop.run_until_complete(self._poll_async())


def try_read_windows_smtc() -> TrackInfo | None:
    """One-shot Windows SMTC read (returns None if unavailable or nothing playing)."""
    try:
        reader = WindowsSmtcReader()
    except Exception:
        return None
    try:
        return reader.poll()
    except Exception:
        return None
    finally:
        reader.close()


class MusicPlayerPlugin(LivePlugin):
    """Renders a TrackInfo (demo or live Windows SMTC) into a 320x172 RGB image."""

    name = "music"
    description = "Now-playing card with album art, multilingual fonts, marquee & Windows SMTC"
    default_fps = 4.0
    standby_text = "No media playing"
    idle_grace_s = 10.0

    def __init__(
        self,
        config: dict[str, Any] | None = None,
        *,
        use_smtc: bool | None = None,
        idle_grace_s: float = 10.0,
    ) -> None:
        super().__init__(config)
        self.use_smtc = _smtc_available() if use_smtc is None else use_smtc
        self.idle_grace_s = max(0.0, float(idle_grace_s))
        self._font_title = FontChain(DEFAULT_TITLE_FONT_SPECS, 19)
        self._font_artist = FontChain(DEFAULT_ARTIST_FONT_SPECS, 13)
        self._font_time = load_font(13)
        self._default_art_cache: dict[str, Image.Image] = {}
        self._marquee = MarqueeRenderer()
        self._smtc_reader: WindowsSmtcReader | None = None
        self._last_track_key: tuple[str, str] | None = None
        self._last_track: TrackInfo | None = None
        self._missing_since: float | None = None
        self._marquee_t0: float = 0.0
        self._theme_name: str = "obsidian"
        self._palette: ThemePalette = THEMES["obsidian"]
        if config:
            self.on_config_change(config)

    @property
    def theme_name(self) -> str:
        return self._theme_name

    def on_config_change(self, config: dict[str, Any]) -> None:
        super().on_config_change(config)
        requested = str(config.get("theme", "obsidian")).strip().lower()
        new_theme = requested if requested in THEMES else "obsidian"
        if new_theme != self._theme_name:
            self._theme_name = new_theme
            self._palette = THEMES[new_theme]
            self._marquee.clear()

    def on_start(self) -> None:
        self._last_track_key = None
        self._last_track = None
        self._missing_since = None
        self._marquee_t0 = time.monotonic()
        if self.use_smtc and self._smtc_reader is None:
            self._smtc_reader = WindowsSmtcReader()

    def on_stop(self) -> None:
        if self._smtc_reader is not None:
            self._smtc_reader.close()
            self._smtc_reader = None

    def render(self, elapsed_s: float) -> Image.Image | None:
        """Render the current SMTC or demo track (with a 10s grace buffer on track gaps)."""
        if self.use_smtc:
            if self._smtc_reader is None:
                self._smtc_reader = WindowsSmtcReader()
            now = time.monotonic()
            try:
                track = self._smtc_reader.poll()
            except Exception:
                self._smtc_reader._manager = None
                track = None
            if track is None:
                if self._last_track is None:
                    self._last_track_key = None
                    return None
                if self._missing_since is None:
                    self._missing_since = now
                if (now - self._missing_since) < self.idle_grace_s:
                    scroll_t = max(0.0, now - self._marquee_t0)
                    return self.render_track(self._last_track, scroll_t=scroll_t)
                self._last_track = None
                self._last_track_key = None
                self._missing_since = None
                return None

            self._missing_since = None
            self._last_track = track
            track_key = (track.title, track.artist)
            if track_key != self._last_track_key:
                self._last_track_key = track_key
                self._marquee_t0 = now
            scroll_t = max(0.0, now - self._marquee_t0)
            return self.render_track(track, scroll_t=scroll_t)

        track = demo_track(elapsed_s)
        return self.render_track(track, scroll_t=max(0.0, elapsed_s))

    def render_preview(self, elapsed_s: float) -> Image.Image:
        """Deterministic offline preview showing the selected theme on demo track data."""
        return self.render_track(demo_track(elapsed_s), scroll_t=max(0.0, elapsed_s))

    def _get_art(self, track: TrackInfo, art_size: int) -> Image.Image:
        if track.album_art is not None:
            return track.album_art.convert("RGB").resize((art_size, art_size), Image.Resampling.LANCZOS)
        key = f"{track.title}|{track.artist}|{art_size}"
        cached = self._default_art_cache.get(key)
        if cached is None:
            seed = sum(ord(c) for c in key)
            cached = _generate_space_horizon_art(size=art_size, seed=seed)
            self._default_art_cache[key] = cached
        return cached

    def render_track(self, track: TrackInfo, *, scroll_t: float = 0.0) -> Image.Image:
        pal = self._palette
        canvas = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), pal.bg)
        draw = ImageDraw.Draw(canvas)

        art_x, art_y, art_size = 16, 32, 108
        art = self._get_art(track, art_size)
        canvas.paste(art, (art_x, art_y))
        draw.rectangle(
            (art_x - 1, art_y - 1, art_x + art_size, art_y + art_size),
            outline=pal.art_border,
            width=1,
        )

        col_x = 140
        col_w = LCD_WIDTH - col_x - 14  # 166 px

        self._marquee.draw(
            canvas,
            "title",
            track.title.strip().upper(),
            self._font_title,
            pal.title,
            col_x,
            38,
            col_w,
            28,
            scroll_t,
            bg_color=pal.bg,
            speed_px_s=32.0,
        )

        self._marquee.draw(
            canvas,
            "artist",
            track.artist.strip().upper(),
            self._font_artist,
            pal.artist,
            col_x,
            68,
            col_w,
            20,
            scroll_t,
            bg_color=pal.bg,
            speed_px_s=26.0,
        )

        bar_x0 = col_x
        bar_x1 = col_x + col_w - 2
        bar_y_center = 114
        dot_step_x = 4
        dot_step_y = 4
        cols = (bar_x1 - bar_x0) // dot_step_x + 1
        frac = 0.0 if track.duration_s <= 0 else max(0.0, min(1.0, track.elapsed_s / track.duration_s))
        head_col = int(round(frac * (cols - 1)))
        head_x = bar_x0 + head_col * dot_step_x

        glow = Image.new("RGBA", (LCD_WIDTH, LCD_HEIGHT), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        if head_col > 0:
            gd.rounded_rectangle(
                (bar_x0 - 2, bar_y_center - 6, head_x + 3, bar_y_center + 6),
                radius=4,
                fill=pal.dot_glow + (85,),
            )
        gd.ellipse((head_x - 8, bar_y_center - 8, head_x + 8, bar_y_center + 8), fill=pal.dot_glow + (110,))
        glow = glow.filter(ImageFilter.GaussianBlur(radius=3))
        canvas = Image.alpha_composite(canvas.convert("RGBA"), glow).convert("RGB")
        draw = ImageDraw.Draw(canvas)

        for r_idx in (-1, 0, 1):
            cy = bar_y_center + r_idx * dot_step_y
            for c_idx in range(cols):
                cx = bar_x0 + c_idx * dot_step_x
                if abs(cx - head_x) <= 2 and abs(r_idx) <= 1:
                    continue
                color = pal.dot_filled if c_idx < head_col else pal.dot_unfilled
                draw.ellipse((cx - 1, cy - 1, cx + 1, cy + 1), fill=color)

        dm = 5
        diamond_pts = [
            (head_x, bar_y_center - dm),
            (head_x + dm, bar_y_center),
            (head_x, bar_y_center + dm),
            (head_x - dm, bar_y_center),
        ]
        draw.polygon(diamond_pts, fill=pal.diamond_fill, outline=pal.diamond_outline)

        elapsed_txt = _format_mmss(track.elapsed_s)
        dur_txt = _format_mmss(track.duration_s)
        draw.text((bar_x0, 130), elapsed_txt, font=self._font_time, fill=pal.time_text)
        db = draw.textbbox((0, 0), dur_txt, font=self._font_time)
        dur_w = db[2] - db[0]
        draw.text((bar_x1 - dur_w, 130), dur_txt, font=self._font_time, fill=pal.time_text)

        return canvas
