"""Now-Playing Music Player plugin for the QK80 MK2 'Live' theme.

Renders a 320x172 now-playing card with:
  - Deep dark #0A0B0D background
  - Left 108x108 square album art with crisp 1px #3B3F4A border
  - Bold uppercase white title + muted slate uppercase artist
  - Multilingual TTF/TTC cmap FontChain fallback + MP3-player carousel marquee
  - 3-row glowing red dotted progress bar with hollow diamond playhead
  - Monospace MM:SS elapsed / duration timestamps

Usage:
    python plugins/music_player.py --save scratch/music_preview.png
    python plugins/music_player.py --usb --smtc --seconds 0
    python runner.py music --preview scratch/music_preview.png
    python runner.py music --usb --smtc
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import io
import math
import random
import struct
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

# Allow running directly as a script from repo root
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from plugins.base import LivePlugin  # noqa: E402

LCD_WIDTH = 320
LCD_HEIGHT = 172

BG_COLOR = (10, 11, 13)            # #0A0B0D
ART_BORDER = (59, 63, 74)          # #3B3F4A
TITLE_COLOR = (244, 246, 248)      # #F4F6F8
ARTIST_COLOR = (140, 148, 164)     # #8C94A4
TIME_COLOR = (228, 232, 238)       # #E4E8EE
DOT_FILLED = (255, 75, 62)         # #FF4B3E
DOT_GLOW = (255, 48, 36)           # warm red halo
DIAMOND_COLOR = (255, 115, 102)    # #FF7366
DOT_UNFILLED = (68, 34, 36)        # #442224

_FONTS_DIR = Path(r"C:\Windows\Fonts")

_TITLE_FONT_SPECS: tuple[tuple[str, int, str], ...] = (
    ("bahnschrift.ttf", 0, "latin"),
    ("segoeuib.ttf", 0, "latin_ext"),
    ("YuGothB.ttc", 0, "ja"),
    ("malgunbd.ttf", 0, "ko"),
    ("msyhbd.ttc", 0, "zh"),
    ("msjhbd.ttc", 0, "zh_tc"),
    ("LeelaUIb.ttf", 0, "thai"),
    ("Nirmala.ttc", 1, "indic"),
    ("seguisym.ttf", 0, "sym"),
    ("seguiemj.ttf", 0, "emoji"),
    ("arialbd.ttf", 0, "fallback"),
    ("simsun.ttc", 0, "zh_fb"),
)

_ARTIST_FONT_SPECS: tuple[tuple[str, int, str], ...] = (
    ("segoeui.ttf", 0, "latin_ext"),
    ("YuGothM.ttc", 0, "ja"),
    ("YuGothR.ttc", 0, "ja_r"),
    ("malgun.ttf", 0, "ko"),
    ("msyh.ttc", 0, "zh"),
    ("msjh.ttc", 0, "zh_tc"),
    ("LeelawUI.ttf", 0, "thai"),
    ("Nirmala.ttc", 0, "indic"),
    ("seguisym.ttf", 0, "sym"),
    ("arial.ttf", 0, "fallback"),
    ("simsun.ttc", 0, "zh_fb"),
)


def _read_ttf_cmap(path: Path, font_index: int = 0) -> frozenset[int]:
    """Extract supported Unicode codepoints from a TTF or TTC cmap table."""
    try:
        data = path.read_bytes()
    except OSError:
        return frozenset()
    if len(data) < 12:
        return frozenset()

    if data[:4] == b"ttcf":
        if len(data) < 16:
            return frozenset()
        num_fonts = struct.unpack_from(">I", data, 8)[0]
        if font_index >= num_fonts or 12 + (font_index + 1) * 4 > len(data):
            return frozenset()
        tbl_dir_off = struct.unpack_from(">I", data, 12 + font_index * 4)[0]
    else:
        tbl_dir_off = 0

    if tbl_dir_off + 12 > len(data):
        return frozenset()
    num_tables = struct.unpack_from(">H", data, tbl_dir_off + 4)[0]
    cmap_off = None
    for i in range(num_tables):
        rec = tbl_dir_off + 12 + i * 16
        if rec + 16 > len(data):
            break
        if data[rec : rec + 4] == b"cmap":
            cmap_off = struct.unpack_from(">I", data, rec + 8)[0]
            break
    if cmap_off is None or cmap_off + 4 > len(data):
        return frozenset()

    n_sub = struct.unpack_from(">H", data, cmap_off + 2)[0]
    chosen_fmt12 = None
    chosen_fmt4 = None
    for i in range(n_sub):
        rec = cmap_off + 4 + i * 8
        if rec + 8 > len(data):
            break
        plat, enc, rel = struct.unpack_from(">HHI", data, rec)
        sub_off = cmap_off + rel
        if sub_off + 2 > len(data):
            continue
        fmt = struct.unpack_from(">H", data, sub_off)[0]
        if (plat, enc) in ((3, 10), (0, 4)) and fmt == 12:
            chosen_fmt12 = sub_off
        elif (plat, enc) in ((3, 1), (0, 3)) and fmt == 4:
            chosen_fmt4 = sub_off

    cps: set[int] = set()
    if chosen_fmt12 is not None and chosen_fmt12 + 16 <= len(data):
        n_groups = struct.unpack_from(">I", data, chosen_fmt12 + 12)[0]
        for g in range(n_groups):
            go = chosen_fmt12 + 16 + g * 12
            if go + 12 > len(data):
                break
            start_c, end_c, _start_g = struct.unpack_from(">III", data, go)
            if end_c - start_c > 0x20000:
                continue
            cps.update(range(start_c, end_c + 1))

    if not cps and chosen_fmt4 is not None and chosen_fmt4 + 14 <= len(data):
        seg_cnt = struct.unpack_from(">H", data, chosen_fmt4 + 6)[0] // 2
        ends_off = chosen_fmt4 + 14
        starts_off = ends_off + seg_cnt * 2 + 2
        deltas_off = starts_off + seg_cnt * 2
        idrange_off = deltas_off + seg_cnt * 2
        if idrange_off + seg_cnt * 2 <= len(data):
            for s in range(seg_cnt):
                end_c = struct.unpack_from(">H", data, ends_off + s * 2)[0]
                start_c = struct.unpack_from(">H", data, starts_off + s * 2)[0]
                if start_c == 0xFFFF and end_c == 0xFFFF:
                    break
                ro_pos = idrange_off + s * 2
                ro = struct.unpack_from(">H", data, ro_pos)[0]
                if ro == 0:
                    delta = struct.unpack_from(">h", data, deltas_off + s * 2)[0]
                    for cp in range(start_c, end_c + 1):
                        if ((cp + delta) & 0xFFFF) != 0:
                            cps.add(cp)
                else:
                    for cp in range(start_c, end_c + 1):
                        go = ro_pos + ro + (cp - start_c) * 2
                        if go + 2 <= len(data):
                            gid = struct.unpack_from(">H", data, go)[0]
                            if gid != 0:
                                cps.add(cp)
    return frozenset(cps)


class FontChain:
    """Ordered multilingual font fallback chain with exact cmap lookup & baseline alignment."""

    def __init__(self, specs: tuple[tuple[str, int, str], ...], size: int) -> None:
        self.size = size
        self.entries: list[tuple[ImageFont.FreeTypeFont, frozenset[int], str]] = []
        for fname, fidx, tag in specs:
            p = _FONTS_DIR / fname
            if not p.exists():
                continue
            try:
                font = ImageFont.truetype(str(p), size, index=fidx)
            except OSError:
                continue
            cmap = _read_ttf_cmap(p, fidx)
            if cmap:
                self.entries.append((font, cmap, tag))
        if not self.entries:
            fallback = ImageFont.load_default()
            self.entries.append((fallback, frozenset(), "default"))
        # Reference baseline ascent from primary font
        prim = self.entries[0][0]
        self._base_ascent = prim.getmetrics()[0] if hasattr(prim, "getmetrics") else size

    def _prioritize_chain(self, text: str) -> list[tuple[ImageFont.FreeTypeFont, frozenset[int], str]]:
        has_hangul = any(0xAC00 <= ord(c) <= 0xD7AF or 0x3130 <= ord(c) <= 0x318F for c in text)
        has_ja = any(
            0x3040 <= ord(c) <= 0x30FF or c in "【】「」『』／・〜ー"
            for c in text
        )
        if has_hangul:
            return sorted(self.entries, key=lambda e: (0 if e[2] == "ko" else 1))
        if has_ja:
            return sorted(
                self.entries,
                key=lambda e: (
                    0 if e[2] in ("latin", "latin_ext") else (1 if e[2].startswith("ja") else 2)
                ),
            )
        return self.entries

    def _pick_font(self, ch: str, chain: list[tuple[ImageFont.FreeTypeFont, frozenset[int], str]]):
        cp = ord(ch)
        for font, cmap, _tag in chain:
            if cp in cmap:
                return font
        return self.entries[0][0]

    def _split_runs(self, text: str) -> list[tuple[ImageFont.FreeTypeFont, str]]:
        if not text:
            return []
        chain = self._prioritize_chain(text)
        runs: list[tuple[ImageFont.FreeTypeFont, str]] = []
        cur_font = self._pick_font(text[0], chain)
        cur_buf = [text[0]]
        for ch in text[1:]:
            f = self._pick_font(ch, chain)
            if f is cur_font:
                cur_buf.append(ch)
            else:
                runs.append((cur_font, "".join(cur_buf)))
                cur_font = f
                cur_buf = [ch]
        runs.append((cur_font, "".join(cur_buf)))
        return runs

    def render_ribbon(self, text: str, fill: tuple[int, int, int], line_h: int) -> tuple[Image.Image, int]:
        """Render multilingual text onto a single baseline-aligned RGB ribbon image."""
        runs = self._split_runs(text)
        if not runs:
            return Image.new("RGB", (1, line_h), BG_COLOR), 0

        dummy = ImageDraw.Draw(Image.new("RGB", (1, 1)))
        # Target baseline centered vertically inside line_h
        max_asc = max(
            (f.getmetrics()[0] if hasattr(f, "getmetrics") else self.size) for f, _ in runs
        )
        max_desc = max(
            (f.getmetrics()[1] if hasattr(f, "getmetrics") else 4) for f, _ in runs
        )
        baseline_y = max(max_asc, (line_h - (max_asc + max_desc)) // 2 + max_asc)
        if baseline_y + max_desc > line_h:
            baseline_y = max(0, line_h - max_desc)

        # Measure each run accurately
        total_adv = 0.0
        ink_right = 0
        run_layouts: list[tuple[ImageFont.FreeTypeFont, str, int, int]] = []
        for font, seg in runs:
            x_pos = int(round(total_adv))
            asc = font.getmetrics()[0] if hasattr(font, "getmetrics") else self.size
            y_pos = baseline_y - asc
            adv = dummy.textlength(seg, font=font)
            bb = dummy.textbbox((x_pos, y_pos), seg, font=font)
            if bb[2] > ink_right:
                ink_right = bb[2]
            run_layouts.append((font, seg, x_pos, y_pos))
            total_adv += adv

        text_w = max(1, int(round(total_adv)), ink_right)
        ribbon = Image.new("RGB", (text_w + 2, line_h), BG_COLOR)
        rd = ImageDraw.Draw(ribbon)
        for font, seg, x_pos, y_pos in run_layouts:
            rd.text((x_pos, y_pos), seg, font=font, fill=fill)
        return ribbon, text_w
_FONT_CANDIDATES_MONO = (
    r"C:\Windows\Fonts\consola.ttf",
    r"C:\Windows\Fonts\cour.ttf",
    r"C:\Windows\Fonts\lucon.ttf",
)


def _load_font(candidates: tuple[str, ...], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in candidates:
        p = Path(path)
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size)
            except OSError:
                continue
    return ImageFont.load_default()


def _format_mmss(seconds: float) -> str:
    s = max(0, int(seconds))
    return f"{s // 60:02d}:{s % 60:02d}"


def _ellipsize(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> str:
    bbox = draw.textbbox((0, 0), text, font=font)
    if bbox[2] - bbox[0] <= max_w:
        return text
    out = text
    while len(out) > 1:
        out = out[:-1]
        cand = out.rstrip() + "..."
        b = draw.textbbox((0, 0), cand, font=font)
        if b[2] - b[0] <= max_w:
            return cand
    return "..."


def _generate_space_horizon_art(size: int = 108, seed: int = 42) -> Image.Image:
    """Procedural starry horizon + dual moons + coral-lit ridges matching the mockup."""
    rng = random.Random(seed)
    img = Image.new("RGB", (size, size), (8, 9, 13))
    px = img.load()

    # Sky vertical gradient (near-black top -> dusty coral-rose horizon band -> dark valley)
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

    draw = ImageDraw.Draw(img, "RGBA")

    # Milky Way diagonal nebula band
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

    # Starfield
    for _ in range(95):
        sx = rng.randint(1, size - 2)
        sy = rng.randint(1, int(size * 0.56))
        br = rng.randint(145, 255)
        draw.point((sx, sy), fill=(br, br, min(255, br + 10), rng.randint(110, 240)))
    # A couple brighter twinkling stars
    for sx, sy in ((22, 16), (78, 12), (91, 34), (48, 26)):
        draw.ellipse((sx - 1, sy - 1, sx + 1, sy + 1), fill=(255, 245, 240, 235))

    # Large horizon moon (lit from bottom-right with coral glow)
    mx, my, mr = int(size * 0.58), int(size * 0.60), int(size * 0.25)
    moon_glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gd = ImageDraw.Draw(moon_glow)
    gd.ellipse((mx - mr - 9, my - mr - 9, mx + mr + 9, my + mr + 9), fill=(255, 145, 120, 65))
    moon_glow = moon_glow.filter(ImageFilter.GaussianBlur(radius=5))
    img = Image.alpha_composite(img.convert("RGBA"), moon_glow)
    draw = ImageDraw.Draw(img, "RGBA")

    moon = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    mpx = moon.load()
    for y in range(max(0, my - mr), min(size, my + mr + 1)):
        for x in range(max(0, mx - mr), min(size, mx + mr + 1)):
            dx = (x - mx) / mr
            dy = (y - my) / mr
            dist2 = dx * dx + dy * dy
            if dist2 <= 1.0:
                dz = math.sqrt(1.0 - dist2)
                # Rim light from lower-left-horizon
                dot = max(0.0, (-0.55 * dx + 0.55 * dy + 0.45 * dz))
                crater = 0.08 * math.sin(x * 0.45) * math.cos(y * 0.42)
                lit = min(1.0, max(0.06, dot * 1.15 + crater))
                rr = int(38 + 210 * lit)
                gg = int(34 + 172 * (lit ** 1.1))
                bb = int(42 + 160 * (lit ** 1.15))
                mpx[x, y] = (rr, gg, bb, 255)
    img = Image.alpha_composite(img, moon)

    # Small upper-left crescent moon
    sx, sy, sr = int(size * 0.22), int(size * 0.30), int(size * 0.11)
    smoon = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    sd = ImageDraw.Draw(smoon)
    sd.ellipse((sx - sr, sy - sr, sx + sr, sy + sr), fill=(212, 204, 212, 255))
    sd.ellipse((sx - sr + 4, sy - sr - 4, sx + sr + 4, sy + sr - 4), fill=(18, 17, 23, 255))
    # Softly mask back to outer circle
    smask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(smask).ellipse((sx - sr, sy - sr, sx + sr, sy + sr), fill=255)
    img.paste(smoon.convert("RGB"), (0, 0), smask)

    draw = ImageDraw.Draw(img, "RGBA")

    # Distant mountain ridge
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

    # Coral horizon sheen in the valley between mountains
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


class MusicPlayerPlugin(LivePlugin):
    """Renders a TrackInfo (demo or live Windows SMTC) into a 320x172 RGB image."""

    name = "music"
    description = "Now-playing card with album art, multilingual fonts, marquee & Windows SMTC"
    default_fps = 4.0
    standby_text = "No media playing"

    def __init__(self, *, use_smtc: bool = False) -> None:
        self.use_smtc = use_smtc
        self._font_title = FontChain(_TITLE_FONT_SPECS, 19)
        self._font_artist = FontChain(_ARTIST_FONT_SPECS, 13)
        self._font_time = _load_font(_FONT_CANDIDATES_MONO, 13)
        self._default_art_cache: dict[str, Image.Image] = {}
        self._ribbon_cache: dict[tuple[str, str, tuple[int, int, int], int], tuple[Image.Image, int]] = {}
        self._smtc_reader: WindowsSmtcReader | None = None
        self._last_track_key: tuple[str, str] | None = None
        self._marquee_t0: float = 0.0

    def on_start(self) -> None:
        self._last_track_key = None
        self._marquee_t0 = time.monotonic()
        if self.use_smtc and self._smtc_reader is None:
            self._smtc_reader = WindowsSmtcReader()

    def on_stop(self) -> None:
        if self._smtc_reader is not None:
            self._smtc_reader.close()
            self._smtc_reader = None

    def render(self, elapsed_s: float) -> Image.Image | None:
        """Render the current demo or SMTC track (returns None when no media session)."""
        if self.use_smtc:
            if self._smtc_reader is None:
                self._smtc_reader = WindowsSmtcReader()
            track = self._smtc_reader.poll()
            if track is None:
                self._last_track_key = None
                return None
            track_key = (track.title, track.artist)
            if track_key != self._last_track_key:
                self._last_track_key = track_key
                self._marquee_t0 = time.monotonic()
            scroll_t = max(0.0, time.monotonic() - self._marquee_t0)
            return self.render_track(track, scroll_t=scroll_t)

        track = demo_track(elapsed_s)
        return self.render_track(track, scroll_t=max(0.0, elapsed_s))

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

    def _get_cached_ribbon(
        self,
        slot: str,
        chain: FontChain,
        text: str,
        fill: tuple[int, int, int],
        line_h: int,
    ) -> tuple[Image.Image, int]:
        key = (slot, text, fill, line_h)
        cached = self._ribbon_cache.get(key)
        if cached is not None:
            return cached
        if len(self._ribbon_cache) > 32:
            self._ribbon_cache.clear()
        val = chain.render_ribbon(text, fill, line_h)
        self._ribbon_cache[key] = val
        return val

    def _draw_marquee_text(
        self,
        canvas: Image.Image,
        slot: str,
        text: str,
        chain: FontChain,
        fill: tuple[int, int, int],
        x: int,
        y: int,
        max_w: int,
        line_h: int,
        scroll_t: float,
        *,
        dwell_s: float = 1.8,
        speed_px_s: float = 32.0,
        gap: str = "   \u2022   ",
    ) -> None:
        """Draw multilingual text statically if it fits, or rotate continuously like an MP3 player."""
        ribbon, text_w = self._get_cached_ribbon(slot, chain, text, fill, line_h)
        if text_w <= max_w:
            canvas.paste(ribbon.crop((0, 0, min(ribbon.width, max_w), line_h)), (x, y))
            return

        loop_ribbon, loop_w = self._get_cached_ribbon(slot + "_loop", chain, text + gap, fill, line_h)
        loop_w = max(1, loop_w)
        cycle_s = dwell_s + (loop_w / speed_px_s)
        t_in_cycle = max(0.0, scroll_t) % cycle_s
        if t_in_cycle < dwell_s:
            offset = 0
        else:
            offset = int((t_in_cycle - dwell_s) * speed_px_s) % loop_w

        # Exact crop + wrap paste so 100% of the full title rotates cleanly across max_w
        strip = Image.new("RGB", (max_w, line_h), BG_COLOR)
        first_w = min(max_w, loop_w - offset)
        strip.paste(loop_ribbon.crop((offset, 0, offset + first_w, line_h)), (0, 0))
        if first_w < max_w:
            rem_w = max_w - first_w
            strip.paste(loop_ribbon.crop((0, 0, min(rem_w, loop_w), line_h)), (first_w, 0))

        # Subtle edge fades into BG_COLOR (left fade only when actively scrolled)
        spx = strip.load()
        if offset > 0:
            lf = min(6, max_w)
            for fx in range(lf):
                t = (fx + 1) / float(lf)
                for py in range(line_h):
                    r, g, b = spx[fx, py]
                    spx[fx, py] = (
                        int(BG_COLOR[0] + (r - BG_COLOR[0]) * t),
                        int(BG_COLOR[1] + (g - BG_COLOR[1]) * t),
                        int(BG_COLOR[2] + (b - BG_COLOR[2]) * t),
                    )
        rf = min(8, max_w)
        for fx in range(rf):
            px_x = max_w - rf + fx
            t = 1.0 - (fx + 1) / float(rf)
            for py in range(line_h):
                r, g, b = spx[px_x, py]
                spx[px_x, py] = (
                    int(BG_COLOR[0] + (r - BG_COLOR[0]) * t),
                    int(BG_COLOR[1] + (g - BG_COLOR[1]) * t),
                    int(BG_COLOR[2] + (b - BG_COLOR[2]) * t),
                )

        canvas.paste(strip, (x, y))

    def render_track(self, track: TrackInfo, *, scroll_t: float = 0.0) -> Image.Image:
        canvas = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), BG_COLOR)
        draw = ImageDraw.Draw(canvas)

        # Left 108x108 album art with crisp 1px #3B3F4A frame
        art_x, art_y, art_size = 16, 32, 108
        art = self._get_art(track, art_size)
        canvas.paste(art, (art_x, art_y))
        draw.rectangle(
            (art_x - 1, art_y - 1, art_x + art_size, art_y + art_size),
            outline=ART_BORDER,
            width=1,
        )

        # Right column layout
        col_x = 140
        col_w = LCD_WIDTH - col_x - 14  # 166 px

        # Bold uppercase title (carousel marquee when longer than col_w; preserves non-Latin scripts)
        self._draw_marquee_text(
            canvas,
            "title",
            track.title.strip().upper(),
            self._font_title,
            TITLE_COLOR,
            col_x,
            38,
            col_w,
            28,
            scroll_t,
            speed_px_s=32.0,
        )

        # Muted slate uppercase artist (carousel marquee when longer than col_w)
        self._draw_marquee_text(
            canvas,
            "artist",
            track.artist.strip().upper(),
            self._font_artist,
            ARTIST_COLOR,
            col_x,
            68,
            col_w,
            20,
            scroll_t,
            speed_px_s=26.0,
        )

        # 3-row glowing dotted progress bar + hollow diamond playhead
        bar_x0 = col_x
        bar_x1 = col_x + col_w - 2
        bar_y_center = 114
        dot_step_x = 4
        dot_step_y = 4
        cols = (bar_x1 - bar_x0) // dot_step_x + 1
        frac = 0.0 if track.duration_s <= 0 else max(0.0, min(1.0, track.elapsed_s / track.duration_s))
        head_col = int(round(frac * (cols - 1)))
        head_x = bar_x0 + head_col * dot_step_x

        # Soft red glow behind the filled portion + playhead
        glow = Image.new("RGBA", (LCD_WIDTH, LCD_HEIGHT), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        if head_col > 0:
            gd.rounded_rectangle(
                (bar_x0 - 2, bar_y_center - 6, head_x + 3, bar_y_center + 6),
                radius=4,
                fill=DOT_GLOW + (85,),
            )
        gd.ellipse((head_x - 8, bar_y_center - 8, head_x + 8, bar_y_center + 8), fill=DOT_GLOW + (110,))
        glow = glow.filter(ImageFilter.GaussianBlur(radius=3))
        canvas = Image.alpha_composite(canvas.convert("RGBA"), glow).convert("RGB")
        draw = ImageDraw.Draw(canvas)

        # Draw 3 rows of dots
        for r_idx in (-1, 0, 1):
            cy = bar_y_center + r_idx * dot_step_y
            for c_idx in range(cols):
                cx = bar_x0 + c_idx * dot_step_x
                # Leave room right inside the diamond playhead
                if abs(cx - head_x) <= 2 and abs(r_idx) <= 1:
                    continue
                color = DOT_FILLED if c_idx < head_col else DOT_UNFILLED
                draw.ellipse((cx - 1, cy - 1, cx + 1, cy + 1), fill=color)

        # Hollow diamond playhead indicator
        dm = 5
        diamond_pts = [
            (head_x, bar_y_center - dm),
            (head_x + dm, bar_y_center),
            (head_x, bar_y_center + dm),
            (head_x - dm, bar_y_center),
        ]
        draw.polygon(diamond_pts, fill=(38, 12, 12), outline=DIAMOND_COLOR)

        # Monospace MM:SS timestamps
        elapsed_txt = _format_mmss(track.elapsed_s)
        dur_txt = _format_mmss(track.duration_s)
        draw.text((bar_x0, 130), elapsed_txt, font=self._font_time, fill=TIME_COLOR)
        db = draw.textbbox((0, 0), dur_txt, font=self._font_time)
        dur_w = db[2] - db[0]
        draw.text((bar_x1 - dur_w, 130), dur_txt, font=self._font_time, fill=TIME_COLOR)

        return canvas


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
    """Center-crop a non-square image (e.g. 16:9 YouTube thumbnail) to a square."""
    w, h = img.size
    if w == h:
        return img
    side = min(w, h)
    left = (w - side) // 2
    top = (h - side) // 2
    return img.crop((left, top, left + side, top + side))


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
        # Prefer any actively PLAYING session (so a playing music tab beats a paused tab)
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

        # Cache decoded album art keyed by (title, artist)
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


def main() -> None:
    ap = argparse.ArgumentParser(description="Render or USB-stream the Music Player plugin")
    ap.add_argument("--save", type=Path, help="Save direct rendered PIL preview PNG")
    ap.add_argument("--usb", action="store_true", help="Stream live over USB CDC to the physical QK80 MK2")
    ap.add_argument("--smtc", action="store_true", help="Read live track/art from Windows SMTC (browsers, Spotify, etc.)")
    ap.add_argument("--port", type=str, default=None, help="Serial port (e.g. COM4); auto-detected if omitted")
    ap.add_argument("--seconds", type=float, default=12.0, help="USB stream duration in seconds (0 = until Ctrl+C)")
    ap.add_argument("--fps", type=float, default=None, help="USB stream target FPS (default: 4.0 for --smtc, 1.0 for demo)")
    args = ap.parse_args()
    if args.fps is None:
        args.fps = 4.0 if args.smtc else 1.0

    plugin = MusicPlayerPlugin(use_smtc=args.smtc)
    if args.save:
        args.save.parent.mkdir(parents=True, exist_ok=True)
        img = plugin.render_track(demo_track(0.0))
        img.save(args.save)
        print(f"Saved preview: {args.save}")

    if args.usb:
        from live import CDCTransport, LiveCanvas

        interval = 1.0 / max(0.1, args.fps)
        mode_str = "SMTC live" if args.smtc else "demo"
        print(f"Opening USB CDC ({args.port or 'auto-detect 514B:4D02'}, mode={mode_str})...", flush=True)
        with plugin:
            with CDCTransport(port=args.port) as transport:
                print(
                    f"Connected on {transport.port_name}. Streaming (duration={args.seconds or 'inf'}s, fps={args.fps})...",
                    flush=True,
                )
                t_start = time.monotonic()
                frame_idx = 0
                last_track_key: tuple[str, str] | None = None
                last_hb_t = 0.0
                streaming_active = False
                idle_standby_sent = False
                with LiveCanvas(transport) as canvas:
                    try:
                        while True:
                            elapsed = time.monotonic() - t_start
                            if args.seconds > 0 and elapsed >= args.seconds:
                                break

                            tf0 = time.monotonic()
                            img = plugin.render(elapsed)
                            if img is None:
                                if streaming_active or not idle_standby_sent:
                                    canvas.set_standby(plugin.standby_message(), timeout_s=plugin.standby_timeout_s)
                                    canvas.disconnect()
                                    streaming_active = False
                                    idle_standby_sent = True
                                    last_track_key = None
                                    print(f"[{elapsed:6.1f}s] No active media session — standby.", flush=True)
                            else:
                                idle_standby_sent = False
                                if plugin._last_track_key != last_track_key:
                                    last_track_key = plugin._last_track_key
                                    if last_track_key is not None:
                                        print(f"[{elapsed:6.1f}s] Now playing: {last_track_key[0]} — {last_track_key[1]}", flush=True)
                                info = canvas.push(img)
                                dt_ms = (time.monotonic() - tf0) * 1000.0
                                streaming_active = True
                                now_m = time.monotonic()
                                if info is not None:
                                    last_hb_t = now_m
                                    if not args.smtc or info["wire_bytes"] >= 1000:
                                        print(
                                            f"[{elapsed:6.1f}s] rect={info['rect']} op=0x{info['op']:02X} "
                                            f"wire={info['wire_bytes']:5d} B ({dt_ms:5.1f} ms)",
                                            flush=True,
                                        )
                                elif (now_m - last_hb_t) >= 4.0:
                                    canvas.heartbeat()
                                    last_hb_t = now_m

                            frame_idx += 1
                            next_t = t_start + frame_idx * interval
                            sleep_s = next_t - time.monotonic()
                            if sleep_s > 0:
                                time.sleep(sleep_s)
                    except KeyboardInterrupt:
                        print("\nInterrupted — releasing screen back to standby...", flush=True)
                    print(f"Done. Final stats: {canvas.stats}", flush=True)


if __name__ == "__main__":
    main()
