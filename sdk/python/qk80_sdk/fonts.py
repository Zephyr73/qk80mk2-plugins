"""Multilingual TTF/TTC font fallback chain and MP3-style marquee renderer."""

from __future__ import annotations

import struct
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

DEFAULT_BG_COLOR = (10, 11, 13)

_FONT_DIRS: tuple[Path, ...] = (
    (Path(r"C:\Windows\Fonts"),)
    if sys.platform == "win32"
    else (
        Path("/System/Library/Fonts"),
        Path("/Library/Fonts"),
        Path("/usr/share/fonts/truetype"),
        Path("/usr/share/fonts/opentype"),
        Path("/usr/share/fonts"),
    )
)

DEFAULT_TITLE_FONT_SPECS: tuple[tuple[str, int, str], ...] = (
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
    # macOS / Linux fallbacks
    ("SFNS.ttf", 0, "latin"),
    ("PingFang.ttc", 0, "zh"),
    ("Hiragino Sans GB.ttc", 0, "ja"),
    ("AppleSDGothicNeo.ttc", 0, "ko"),
    ("dejavu/DejaVuSans-Bold.ttf", 0, "fallback"),
    ("noto/NotoSansCJK-Bold.ttc", 0, "cjk"),
    ("noto/NotoSans-Bold.ttf", 0, "latin_ext"),
)

DEFAULT_ARTIST_FONT_SPECS: tuple[tuple[str, int, str], ...] = (
    ("segoeui.ttf", 0, "latin_ext"),
    ("YuGothM.ttc", 0, "ja"),
    ("YuGothR.ttc", 0, "ja_r"),
    ("malgun.ttf", 0, "ko"),
    ("msyh.ttc", 0, "zh"),
    ("msjh.ttc", 0, "zh_tc"),
    ("LeelawUI.ttf", 0, "thai"),
    ("Nirmala.ttc", 1, "indic"),
    ("seguisym.ttf", 0, "sym"),
    ("arial.ttf", 0, "fallback"),
    ("simsun.ttc", 0, "zh_fb"),
    # macOS / Linux fallbacks
    ("dejavu/DejaVuSans.ttf", 0, "fallback"),
    ("noto/NotoSansCJK-Regular.ttc", 0, "cjk"),
    ("noto/NotoSans-Regular.ttf", 0, "latin_ext"),
)

DEFAULT_MONO_CANDIDATES: tuple[str, ...] = (
    r"C:\Windows\Fonts\consola.ttf",
    r"C:\Windows\Fonts\cour.ttf",
    r"C:\Windows\Fonts\lucon.ttf",
    r"C:\Windows\Fonts\bahnschrift.ttf",
    "/System/Library/Fonts/Menlo.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
)


def parse_hex_color(value: str) -> tuple[int, int, int]:
    """Parse ``#RRGGBB`` into an ``(r, g, b)`` tuple."""
    s = value.strip()
    if len(s) != 7 or not s.startswith("#"):
        raise ValueError(f"Expected '#RRGGBB' color, got {value!r}")
    return (int(s[1:3], 16), int(s[3:5], 16), int(s[5:7], 16))


def load_font(
    size: int,
    candidates: tuple[str, ...] = DEFAULT_MONO_CANDIDATES,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Load the first existing TrueType font from ``candidates`` at ``size``."""
    for path in candidates:
        p = Path(path)
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size)
            except OSError:
                continue
    return ImageFont.load_default()


def read_ttf_cmap(path: Path, font_index: int = 0) -> frozenset[int]:
    """Extract supported Unicode codepoints from a TTF or TTC ``cmap`` table."""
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


def _find_font_path(fname: str) -> Path | None:
    p = Path(fname)
    if p.is_absolute() and p.exists():
        return p
    for base in _FONT_DIRS:
        cand = base / fname
        if cand.exists():
            return cand
    return None


class FontChain:
    """Ordered multilingual font fallback chain with exact cmap lookup & baseline alignment."""

    def __init__(self, specs: tuple[tuple[str, int, str], ...], size: int) -> None:
        self.size = size
        self.entries: list[tuple[ImageFont.FreeTypeFont, frozenset[int], str]] = []
        for fname, fidx, tag in specs:
            p = _find_font_path(fname)
            if p is None:
                continue
            try:
                font = ImageFont.truetype(str(p), size, index=fidx)
            except OSError:
                continue
            cmap = read_ttf_cmap(p, fidx)
            if cmap:
                self.entries.append((font, cmap, tag))
        if not self.entries:
            fallback = ImageFont.load_default()
            self.entries.append((fallback, frozenset(), "default"))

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

    def render_ribbon(
        self,
        text: str,
        fill: tuple[int, int, int],
        line_h: int,
        bg_color: tuple[int, int, int] = DEFAULT_BG_COLOR,
    ) -> tuple[Image.Image, int]:
        """Render multilingual text onto a single baseline-aligned RGB ribbon image."""
        runs = self._split_runs(text)
        if not runs:
            return Image.new("RGB", (1, line_h), bg_color), 0

        dummy = ImageDraw.Draw(Image.new("RGB", (1, 1)))
        max_asc = max(
            (f.getmetrics()[0] if hasattr(f, "getmetrics") else self.size) for f, _ in runs
        )
        max_desc = max(
            (f.getmetrics()[1] if hasattr(f, "getmetrics") else 4) for f, _ in runs
        )
        baseline_y = max(max_asc, (line_h - (max_asc + max_desc)) // 2 + max_asc)
        if baseline_y + max_desc > line_h:
            baseline_y = max(0, line_h - max_desc)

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
        ribbon = Image.new("RGB", (text_w + 2, line_h), bg_color)
        rd = ImageDraw.Draw(ribbon)
        for font, seg, x_pos, y_pos in run_layouts:
            rd.text((x_pos, y_pos), seg, font=font, fill=fill)
        return ribbon, text_w


class MarqueeRenderer:
    """Cached MP3-player carousel marquee with dwell-and-loop and soft edge fades."""

    def __init__(self, max_cache: int = 32) -> None:
        self._max_cache = max_cache
        self._cache: dict[
            tuple[str, str, tuple[int, int, int], tuple[int, int, int], int],
            tuple[Image.Image, int],
        ] = {}

    def clear(self) -> None:
        self._cache.clear()

    def _get_ribbon(
        self,
        slot: str,
        chain: FontChain,
        text: str,
        fill: tuple[int, int, int],
        bg_color: tuple[int, int, int],
        line_h: int,
    ) -> tuple[Image.Image, int]:
        key = (slot, text, fill, bg_color, line_h)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        if len(self._cache) >= self._max_cache:
            self._cache.clear()
        val = chain.render_ribbon(text, fill, line_h, bg_color=bg_color)
        self._cache[key] = val
        return val

    def draw(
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
        bg_color: tuple[int, int, int] = DEFAULT_BG_COLOR,
        dwell_s: float = 1.8,
        speed_px_s: float = 32.0,
        gap: str = "   \u2022   ",
    ) -> None:
        """Draw text statically if it fits, or rotate continuously across ``max_w``."""
        ribbon, text_w = self._get_ribbon(slot, chain, text, fill, bg_color, line_h)
        if text_w <= max_w:
            canvas.paste(ribbon.crop((0, 0, min(ribbon.width, max_w), line_h)), (x, y))
            return

        loop_ribbon, loop_w = self._get_ribbon(slot + "_loop", chain, text + gap, fill, bg_color, line_h)
        loop_w = max(1, loop_w)
        cycle_s = dwell_s + (loop_w / max(1.0, speed_px_s))
        t_in_cycle = max(0.0, scroll_t) % cycle_s
        if t_in_cycle < dwell_s:
            offset = 0
        else:
            offset = int((t_in_cycle - dwell_s) * speed_px_s) % loop_w

        strip = Image.new("RGB", (max_w, line_h), bg_color)
        first_w = min(max_w, loop_w - offset)
        strip.paste(loop_ribbon.crop((offset, 0, offset + first_w, line_h)), (0, 0))
        if first_w < max_w:
            rem_w = max_w - first_w
            strip.paste(loop_ribbon.crop((0, 0, min(rem_w, loop_w), line_h)), (first_w, 0))

        spx = strip.load()
        if offset > 0:
            lf = min(6, max_w)
            for fx in range(lf):
                t = (fx + 1) / float(lf)
                for py in range(line_h):
                    r, g, b = spx[fx, py]
                    spx[fx, py] = (
                        int(bg_color[0] + (r - bg_color[0]) * t),
                        int(bg_color[1] + (g - bg_color[1]) * t),
                        int(bg_color[2] + (b - bg_color[2]) * t),
                    )
        rf = min(8, max_w)
        for fx in range(rf):
            px_x = max_w - rf + fx
            t = 1.0 - (fx + 1) / float(rf)
            for py in range(line_h):
                r, g, b = spx[px_x, py]
                spx[px_x, py] = (
                    int(bg_color[0] + (r - bg_color[0]) * t),
                    int(bg_color[1] + (g - bg_color[1]) * t),
                    int(bg_color[2] + (b - bg_color[2]) * t),
                )

        canvas.paste(strip, (x, y))
