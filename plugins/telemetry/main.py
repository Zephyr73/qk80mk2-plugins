"""PC CPU/GPU/RAM Telemetry plugin for the QK80 MK2 'Live' theme.

Reads CPU % + RAM via ``psutil`` and optional NVIDIA GPU utilization/temp/VRAM
via ``nvidia-smi`` on a background thread (with ``CREATE_NO_WINDOW`` on Windows).
Falls back gracefully to Disk usage when no NVIDIA GPU is present.
"""

from __future__ import annotations

import collections
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageDraw
from qk80_sdk import LCD_HEIGHT, LCD_WIDTH, LivePlugin, load_font

CREATE_NO_WINDOW = 0x0800_0000


@dataclass(frozen=True)
class ThemePalette:
    bg: tuple[int, int, int]
    card_bg: tuple[int, int, int]
    border: tuple[int, int, int]
    accent: tuple[int, int, int]
    accent_dim: tuple[int, int, int]
    text_main: tuple[int, int, int]
    text_dim: tuple[int, int, int]
    warn: tuple[int, int, int]


THEMES: dict[str, ThemePalette] = {
    "obsidian": ThemePalette(
        bg=(10, 11, 13),
        card_bg=(18, 20, 24),
        border=(46, 50, 58),
        accent=(255, 75, 62),
        accent_dim=(68, 34, 36),
        text_main=(244, 246, 248),
        text_dim=(140, 148, 164),
        warn=(255, 75, 62),
    ),
    "midnight": ThemePalette(
        bg=(8, 12, 18),
        card_bg=(14, 22, 32),
        border=(46, 68, 92),
        accent=(56, 200, 255),
        accent_dim=(24, 52, 72),
        text_main=(238, 246, 255),
        text_dim=(126, 152, 178),
        warn=(255, 75, 62),
    ),
    "emerald": ThemePalette(
        bg=(8, 13, 11),
        card_bg=(14, 24, 20),
        border=(46, 74, 62),
        accent=(46, 224, 138),
        accent_dim=(24, 58, 44),
        text_main=(238, 250, 244),
        text_dim=(126, 164, 146),
        warn=(255, 75, 62),
    ),
    "amber": ThemePalette(
        bg=(13, 11, 8),
        card_bg=(24, 20, 14),
        border=(78, 62, 42),
        accent=(255, 176, 46),
        accent_dim=(66, 48, 26),
        text_main=(252, 245, 232),
        text_dim=(172, 148, 118),
        warn=(255, 75, 62),
    ),
}


@dataclass
class GpuStats:
    util_pct: float
    temp_c: float
    mem_used_gb: float
    mem_total_gb: float


@dataclass
class TelemetrySnapshot:
    cpu_pct: float
    cpu_history: list[float]
    ram_pct: float
    ram_used_gb: float
    ram_total_gb: float
    gpu: GpuStats | None = None
    disk_pct: float = 0.0
    disk_used_gb: float = 0.0
    disk_total_gb: float = 0.0


def _query_nvidia_smi() -> GpuStats | None:
    cmd = [
        "nvidia-smi",
        "--query-gpu=utilization.gpu,temperature.gpu,memory.used,memory.total",
        "--format=csv,noheader,nounits",
    ]
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "timeout": 2.0,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = CREATE_NO_WINDOW
    try:
        proc = subprocess.run(cmd, **kwargs)
        if proc.returncode != 0:
            return None
        line = (proc.stdout or "").strip().splitlines()[0]
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 4:
            return None
        return GpuStats(
            util_pct=float(parts[0]),
            temp_c=float(parts[1]),
            mem_used_gb=float(parts[2]) / 1024.0,
            mem_total_gb=float(parts[3]) / 1024.0,
        )
    except Exception:
        return None


def _sample_snapshot() -> TelemetrySnapshot:
    return TelemetrySnapshot(
        cpu_pct=38.0,
        cpu_history=[24, 28, 31, 27, 35, 42, 39, 34, 30, 33, 37, 45, 48, 44, 41, 36, 38, 40, 35, 32, 34, 39, 43, 41, 38, 36, 34, 37, 42, 39, 35, 38],
        ram_pct=56.0,
        ram_used_gb=17.9,
        ram_total_gb=32.0,
        gpu=GpuStats(util_pct=64.0, temp_c=61.0, mem_used_gb=5.4, mem_total_gb=12.0),
    )


class TelemetryPlugin(LivePlugin):
    """Live PC CPU/GPU/RAM dashboard plugin."""

    name = "telemetry"
    description = "Live CPU sparkline, GPU temp/VRAM & RAM usage dashboard"
    default_fps = 1.0
    standby_text = "Telemetry paused"

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        super().__init__(config)
        self._font_label = load_font(12)
        self._font_val = load_font(18)
        self._font_small = load_font(11)
        self._theme_name = "obsidian"
        self._palette = THEMES["obsidian"]
        self._temp_unit = "C"
        self._cpu_history: collections.deque[float] = collections.deque(maxlen=32)
        self._lock = threading.Lock()
        self._gpu_cache: GpuStats | None = None
        self._gpu_fetching = False
        self._last_gpu_t = 0.0
        self._psutil = None
        if config:
            self.on_config_change(config)

    def on_config_change(self, config: dict[str, Any]) -> None:
        super().on_config_change(config)
        req = str(config.get("theme", "obsidian")).strip().lower()
        self._theme_name = req if req in THEMES else "obsidian"
        self._palette = THEMES[self._theme_name]
        unit = str(config.get("temp_unit", "C")).strip().upper()
        self._temp_unit = unit if unit in ("C", "F") else "C"

    def on_start(self) -> None:
        try:
            import psutil

            self._psutil = psutil
            self._psutil.cpu_percent(interval=None)
        except Exception:
            self._psutil = None
        self._trigger_gpu_poll()

    def _trigger_gpu_poll(self) -> None:
        with self._lock:
            if self._gpu_fetching:
                return
            self._gpu_fetching = True

        def worker() -> None:
            stats = _query_nvidia_smi()
            with self._lock:
                self._gpu_cache = stats
                self._last_gpu_t = time.monotonic()
                self._gpu_fetching = False

        threading.Thread(target=worker, daemon=True, name="qk80-gpu-poll").start()

    def _fmt_temp(self, temp_c: float) -> str:
        if self._temp_unit == "F":
            return f"{int(round(temp_c * 9.0 / 5.0 + 32.0))}°F"
        return f"{int(round(temp_c))}°C"

    def render(self, elapsed_s: float) -> Image.Image:
        now = time.monotonic()
        with self._lock:
            if (now - self._last_gpu_t) >= 2.0 and not self._gpu_fetching:
                need_gpu = True
            else:
                need_gpu = False
            gpu = self._gpu_cache
        if need_gpu:
            self._trigger_gpu_poll()

        if self._psutil is None:
            return self.render_snapshot(_sample_snapshot())

        cpu = float(self._psutil.cpu_percent(interval=None))
        self._cpu_history.append(cpu)
        vm = self._psutil.virtual_memory()
        disk = self._psutil.disk_usage("/")
        snap = TelemetrySnapshot(
            cpu_pct=cpu,
            cpu_history=list(self._cpu_history),
            ram_pct=float(vm.percent),
            ram_used_gb=vm.used / (1024 ** 3),
            ram_total_gb=vm.total / (1024 ** 3),
            gpu=gpu,
            disk_pct=float(disk.percent),
            disk_used_gb=disk.used / (1024 ** 3),
            disk_total_gb=disk.total / (1024 ** 3),
        )
        return self.render_snapshot(snap)

    def render_preview(self, elapsed_s: float) -> Image.Image:
        return self.render_snapshot(_sample_snapshot())

    def _draw_row_bar(
        self,
        draw: ImageDraw.ImageDraw,
        y: int,
        label: str,
        pct: float,
        meta: str,
        pal: ThemePalette,
        *,
        hot: bool = False,
        sparkline: list[float] | None = None,
    ) -> None:
        h = 46
        x0, x1 = 14, LCD_WIDTH - 14
        draw.rectangle((x0, y, x1, y + h), fill=pal.card_bg, outline=pal.border, width=1)

        bar_color = pal.warn if hot else pal.accent
        draw.text((x0 + 10, y + 6), label, font=self._font_label, fill=bar_color)
        draw.text((x0 + 10, y + 21), f"{int(round(pct)):>2d}%", font=self._font_val, fill=pal.text_main)

        if meta:
            mbb = draw.textbbox((0, 0), meta, font=self._font_small)
            draw.text((x1 - 10 - (mbb[2] - mbb[0]), y + 7), meta, font=self._font_small, fill=pal.text_dim)

        bx0, bx1 = x0 + 70, x1 - 10
        if sparkline and len(sparkline) >= 2:
            # Draw rolling CPU sparkline inside right half
            sy0, sy1 = y + 21, y + h - 6
            pts: list[tuple[int, int]] = []
            for i, v in enumerate(sparkline):
                px = bx0 + int(round((i / (len(sparkline) - 1)) * (bx1 - bx0)))
                py = sy1 - int(round((max(0.0, min(100.0, v)) / 100.0) * (sy1 - sy0)))
                pts.append((px, py))
            poly = [(pts[0][0], sy1)] + pts + [(pts[-1][0], sy1)]
            draw.polygon(poly, fill=pal.accent_dim)
            draw.line((bx0, sy1, bx1, sy1), fill=pal.border, width=1)
            draw.line(pts, fill=bar_color, width=2)
        else:
            # Segmented bar
            by0, by1 = y + 25, y + 36
            seg_w = 6
            gap = 2
            count = max(1, (bx1 - bx0 + gap) // (seg_w + gap))
            filled = int(round((max(0.0, min(100.0, pct)) / 100.0) * count))
            for i in range(count):
                sx = bx0 + i * (seg_w + gap)
                draw.rectangle((sx, by0, sx + seg_w - 1, by1), fill=bar_color if i < filled else pal.accent_dim)

    def render_snapshot(self, snap: TelemetrySnapshot) -> Image.Image:
        pal = self._palette
        img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), pal.bg)
        draw = ImageDraw.Draw(img)

        self._draw_row_bar(
            draw,
            12,
            "CPU",
            snap.cpu_pct,
            "LOAD",
            pal,
            hot=snap.cpu_pct >= 85.0,
            sparkline=snap.cpu_history,
        )

        if snap.gpu is not None:
            meta = f"{self._fmt_temp(snap.gpu.temp_c)}  {snap.gpu.mem_used_gb:.1f}/{snap.gpu.mem_total_gb:.0f}G"
            self._draw_row_bar(
                draw,
                63,
                "GPU",
                snap.gpu.util_pct,
                meta,
                pal,
                hot=snap.gpu.util_pct >= 85.0 or snap.gpu.temp_c >= 80.0,
            )
        else:
            meta = f"{snap.disk_used_gb:.0f}/{snap.disk_total_gb:.0f}GB"
            self._draw_row_bar(
                draw,
                63,
                "DISK",
                snap.disk_pct,
                meta,
                pal,
                hot=snap.disk_pct >= 90.0,
            )

        ram_meta = f"{snap.ram_used_gb:.1f}/{snap.ram_total_gb:.0f}GB"
        self._draw_row_bar(
            draw,
            114,
            "RAM",
            snap.ram_pct,
            ram_meta,
            pal,
            hot=snap.ram_pct >= 88.0,
        )

        return img
