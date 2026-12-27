"""Windows Volume Mixer & live VU Meter plugin for the QK80 MK2 'Live' theme.

Reads master endpoint volume, mute status, and up to 3 active Windows Core
Audio application sessions via ``pycaw`` + ``comtypes`` (lazily imported on
Windows). When ``auto_hide`` is enabled, returns ``None`` after 5 seconds with
no volume change or audio peak activity.
"""

from __future__ import annotations

import math
import sys
import time
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageDraw
from qk80_sdk import (
    DEFAULT_ARTIST_FONT_SPECS,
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


@dataclass
class AudioSessionInfo:
    name: str
    volume: float  # 0.0..1.0
    peak: float    # 0.0..1.0
    muted: bool = False


@dataclass
class MixerState:
    master_volume: float
    master_muted: bool
    master_peak: float
    sessions: list[AudioSessionInfo]


class WindowsAudioReader:
    """Thin COM-safe wrapper around pycaw Core Audio APIs."""

    def __init__(self) -> None:
        self._com_init = False
        self._available = False
        self._endpoint = None
        self._meter = None
        self._pycaw_util = None
        self._init()

    def _init(self) -> None:
        if sys.platform != "win32":
            return
        try:
            import comtypes
            from ctypes import POINTER, cast
            from comtypes import CLSCTX_ALL
            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume, IAudioMeterInformation

            comtypes.CoInitialize()
            self._com_init = True
            self._pycaw_util = AudioUtilities
            devices = AudioUtilities.GetSpeakers()
            iface_vol = devices.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
            self._endpoint = cast(iface_vol, POINTER(IAudioEndpointVolume))
            iface_meter = devices.Activate(IAudioMeterInformation._iid_, CLSCTX_ALL, None)
            self._meter = cast(iface_meter, POINTER(IAudioMeterInformation))
            self._available = True
        except Exception:
            self._available = False

    def close(self) -> None:
        if self._com_init:
            try:
                import comtypes

                comtypes.CoUninitialize()
            except Exception:
                pass
            self._com_init = False

    def poll(self) -> MixerState | None:
        if not self._available or self._endpoint is None:
            return None
        try:
            master_vol = float(self._endpoint.GetMasterVolumeLevelScalar())
            master_muted = bool(self._endpoint.GetMute())
            master_peak = float(self._meter.GetPeakValue()) if self._meter is not None else 0.0

            sessions: list[AudioSessionInfo] = []
            for s in self._pycaw_util.GetAllSessions():
                proc = s.Process
                if proc is None:
                    continue
                name = proc.name().replace(".exe", "")
                vol = float(s.SimpleAudioVolume.GetMasterVolume())
                muted = bool(s.SimpleAudioVolume.GetMute())
                peak = 0.0
                try:
                    meter = s._ctl.QueryInterface(
                        __import__("pycaw.pycaw", fromlist=["IAudioMeterInformation"]).IAudioMeterInformation
                    )
                    peak = float(meter.GetPeakValue())
                except Exception:
                    peak = 0.0
                sessions.append(AudioSessionInfo(name=name, volume=vol, peak=peak, muted=muted))

            sessions.sort(key=lambda x: (x.peak, x.volume), reverse=True)
            return MixerState(
                master_volume=max(0.0, min(1.0, master_vol)),
                master_muted=master_muted,
                master_peak=max(0.0, min(1.0, master_peak)),
                sessions=sessions[:3],
            )
        except Exception:
            return None


def _sample_mixer(t: float) -> MixerState:
    return MixerState(
        master_volume=0.74,
        master_muted=False,
        master_peak=0.45 + 0.30 * abs(math.sin(t * 2.4)),
        sessions=[
            AudioSessionInfo("Spotify", 0.85, 0.55 + 0.28 * abs(math.sin(t * 3.1))),
            AudioSessionInfo("Chrome", 0.52, 0.22 + 0.16 * abs(math.cos(t * 1.9))),
            AudioSessionInfo("Discord", 0.68, 0.10 + 0.25 * abs(math.sin(t * 1.3 + 0.8))),
        ],
    )


def _draw_segmented_bar(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    w: int,
    h: int,
    level: float,
    peak: float,
    pal: ThemePalette,
    *,
    muted: bool = False,
) -> None:
    seg_w = 5
    gap = 2
    count = max(1, (w + gap) // (seg_w + gap))
    filled = int(round(max(0.0, min(1.0, level)) * count))
    peak_idx = int(round(max(0.0, min(1.0, peak)) * (count - 1))) if peak > 0.02 else -1

    for i in range(count):
        sx = x + i * (seg_w + gap)
        if muted:
            c = (56, 58, 66) if i < filled else (26, 28, 32)
        elif i < filled:
            c = pal.accent if i < int(count * 0.85) else (255, 75, 62)
        else:
            c = pal.accent_dim
        draw.rectangle((sx, y, sx + seg_w - 1, y + h), fill=c)

    if peak_idx >= 0 and not muted:
        px = x + peak_idx * (seg_w + gap)
        draw.rectangle((px, y, px + seg_w - 1, y + h), fill=pal.text_main)


class VolumeMixerPlugin(LivePlugin):
    """Windows Core Audio mixer with live segmented VU meters."""

    name = "volume"
    description = "Windows master volume, per-app sessions & live VU meters"
    default_fps = 8.0
    standby_text = "Volume idle"

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        super().__init__(config)
        self._font_label = FontChain(DEFAULT_ARTIST_FONT_SPECS, 12)
        self._font_big = load_font(26)
        self._font_small = load_font(11)
        self._theme_name = "obsidian"
        self._palette = THEMES["obsidian"]
        self._auto_hide = False
        self._reader: WindowsAudioReader | None = None
        self._last_change_t = 0.0
        self._last_sig: tuple[int, bool] | None = None
        if config:
            self.on_config_change(config)

    def on_config_change(self, config: dict[str, Any]) -> None:
        super().on_config_change(config)
        req = str(config.get("theme", "obsidian")).strip().lower()
        self._theme_name = req if req in THEMES else "obsidian"
        self._palette = THEMES[self._theme_name]
        self._auto_hide = bool(config.get("auto_hide", False))

    def on_start(self) -> None:
        self._last_change_t = time.monotonic()
        self._last_sig = None
        if self._reader is None:
            self._reader = WindowsAudioReader()

    def on_stop(self) -> None:
        if self._reader is not None:
            self._reader.close()
            self._reader = None

    def render(self, elapsed_s: float) -> Image.Image | None:
        if self._reader is None:
            self._reader = WindowsAudioReader()
        state = self._reader.poll()
        if state is None:
            return _render_unavailable(self._palette, self._font_small)

        now = time.monotonic()
        sig = (int(round(state.master_volume * 100)), state.master_muted)
        if sig != self._last_sig or state.master_peak > 0.03:
            self._last_sig = sig
            self._last_change_t = now
        if self._auto_hide and (now - self._last_change_t) >= 5.0:
            return None
        return self.render_mixer(state)

    def render_preview(self, elapsed_s: float) -> Image.Image:
        return self.render_mixer(_sample_mixer(elapsed_s))

    def render_mixer(self, state: MixerState) -> Image.Image:
        pal = self._palette
        img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), pal.bg)
        draw = ImageDraw.Draw(img)

        # Master header row
        pct = int(round(state.master_volume * 100))
        draw.text((16, 12), "MASTER", font=self._font_small, fill=pal.accent)
        if state.master_muted:
            draw.rectangle((70, 10, 114, 26), fill=pal.accent_dim, outline=pal.accent, width=1)
            draw.text((76, 12), "MUTED", font=self._font_small, fill=pal.text_main)

        pct_str = f"{pct}%"
        pbb = draw.textbbox((0, 0), pct_str, font=self._font_big)
        draw.text((LCD_WIDTH - 16 - (pbb[2] - pbb[0]), 6), pct_str, font=self._font_big, fill=pal.text_main)

        _draw_segmented_bar(
            draw,
            16,
            36,
            LCD_WIDTH - 32,
            14,
            state.master_volume,
            state.master_peak,
            pal,
            muted=state.master_muted,
        )

        # Divider
        draw.line((16, 62, LCD_WIDTH - 16, 62), fill=pal.border, width=1)

        # Up to 3 active app sessions
        y_base = 72
        row_h = 30
        if not state.sessions:
            draw.text((16, 98), "No active audio apps", font=self._font_small, fill=pal.text_dim)
        else:
            for idx, s in enumerate(state.sessions[:3]):
                ry = y_base + idx * row_h
                name = s.name.strip()[:12]
                ribbon, _ = self._font_label.render_ribbon(name, pal.text_main, 18, bg_color=pal.bg)
                img.paste(ribbon.crop((0, 0, min(ribbon.width, 76), 18)), (16, ry + 1))

                _draw_segmented_bar(
                    draw,
                    98,
                    ry + 4,
                    174,
                    10,
                    s.volume,
                    s.peak,
                    pal,
                    muted=s.muted or state.master_muted,
                )

                val_txt = "MUTE" if s.muted else f"{int(round(s.volume * 100)):>3d}%"
                vbb = draw.textbbox((0, 0), val_txt, font=self._font_small)
                draw.text(
                    (LCD_WIDTH - 16 - (vbb[2] - vbb[0]), ry + 3),
                    val_txt,
                    font=self._font_small,
                    fill=pal.text_dim,
                )

        return img


def _render_unavailable(pal: ThemePalette, font) -> Image.Image:
    img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), pal.bg)
    draw = ImageDraw.Draw(img)
    draw.text((20, 64), "Windows Core Audio unavailable", font=font, fill=pal.text_main)
    draw.text((20, 86), "Install: pycaw + comtypes", font=font, fill=pal.text_dim)
    return img
