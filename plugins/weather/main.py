"""Live Weather plugin for the QK80 MK2 'Live' theme.

Queries the keyless Open-Meteo Geocoding + Forecast APIs on a background
daemon thread (every 10 minutes or immediately when ``city`` changes), never
blocking ``render()``. Renders a crisp 320x172 weather card with custom vector
icons, multilingual city header, H/L/humidity/wind stats, and a 3-slot forecast.
"""

from __future__ import annotations

import json
import math
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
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
    text_main: tuple[int, int, int]
    text_dim: tuple[int, int, int]


THEMES: dict[str, ThemePalette] = {
    "obsidian": ThemePalette(
        bg=(10, 11, 13),
        card_bg=(18, 20, 24),
        border=(46, 50, 58),
        accent=(255, 75, 62),
        text_main=(244, 246, 248),
        text_dim=(140, 148, 164),
    ),
    "midnight": ThemePalette(
        bg=(8, 12, 18),
        card_bg=(14, 22, 32),
        border=(46, 68, 92),
        accent=(56, 200, 255),
        text_main=(238, 246, 255),
        text_dim=(126, 152, 178),
    ),
    "emerald": ThemePalette(
        bg=(8, 13, 11),
        card_bg=(14, 24, 20),
        border=(46, 74, 62),
        accent=(46, 224, 138),
        text_main=(238, 250, 244),
        text_dim=(126, 164, 146),
    ),
    "amber": ThemePalette(
        bg=(13, 11, 8),
        card_bg=(24, 20, 14),
        border=(78, 62, 42),
        accent=(255, 176, 46),
        text_main=(252, 245, 232),
        text_dim=(172, 148, 118),
    ),
}

_REFRESH_INTERVAL_S = 600.0


def _wmo_condition(code: int) -> tuple[str, str]:
    """Map WMO weather code to (label, icon_kind)."""
    if code == 0:
        return "CLEAR", "sun"
    if code in (1, 2):
        return "PARTLY CLOUDY", "partly"
    if code == 3:
        return "OVERCAST", "cloud"
    if code in (45, 48):
        return "FOG", "fog"
    if code in (51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82):
        return "RAIN", "rain"
    if code in (71, 73, 75, 77, 85, 86):
        return "SNOW", "snow"
    if code in (95, 96, 99):
        return "STORM", "storm"
    return "CLOUDY", "cloud"


def _c_to_f(c: float) -> float:
    return c * 9.0 / 5.0 + 32.0


@dataclass
class ForecastSlot:
    label: str
    temp_c: float
    icon: str


@dataclass
class WeatherData:
    city: str
    temp_c: float
    high_c: float
    low_c: float
    humidity: int
    wind_kmh: float
    condition: str
    icon: str
    slots: tuple[ForecastSlot, ForecastSlot, ForecastSlot]
    stale: bool = False


def _draw_weather_icon(
    draw: ImageDraw.ImageDraw,
    kind: str,
    cx: int,
    cy: int,
    scale: float,
    pal: ThemePalette,
) -> None:
    s = scale
    sun_color = (255, 198, 66)
    cloud_color = pal.text_main
    rain_color = (90, 196, 255)

    def draw_sun(ox: int, oy: int, r: int) -> None:
        draw.ellipse((ox - r, oy - r, ox + r, oy + r), fill=sun_color)
        for i in range(8):
            ang = i * math.pi / 4.0
            x0 = ox + int(math.cos(ang) * (r + 3 * s))
            y0 = oy + int(math.sin(ang) * (r + 3 * s))
            x1 = ox + int(math.cos(ang) * (r + 7 * s))
            y1 = oy + int(math.sin(ang) * (r + 7 * s))
            draw.line((x0, y0, x1, y1), fill=sun_color, width=max(1, int(2 * s)))

    def draw_cloud(ox: int, oy: int) -> None:
        r1, r2, r3 = int(11 * s), int(14 * s), int(10 * s)
        draw.ellipse((ox - 20 * s, oy - r1 + 4 * s, ox - 20 * s + 2 * r1, oy + r1 + 4 * s), fill=cloud_color)
        draw.ellipse((ox - 10 * s, oy - r2, ox - 10 * s + 2 * r2, oy + r2), fill=cloud_color)
        draw.ellipse((ox + 2 * s, oy - r3 + 5 * s, ox + 2 * s + 2 * r3, oy + r3 + 5 * s), fill=cloud_color)
        draw.rectangle((ox - 14 * s, oy + 2 * s, ox + 15 * s, oy + 12 * s), fill=cloud_color)

    if kind == "sun":
        draw_sun(cx, cy, int(13 * s))
    elif kind == "partly":
        draw_sun(cx - int(8 * s), cy - int(8 * s), int(9 * s))
        draw_cloud(cx + int(3 * s), cy + int(4 * s))
    elif kind == "cloud":
        draw_cloud(cx, cy + int(2 * s))
    elif kind == "fog":
        draw_cloud(cx, cy - int(2 * s))
        for dy in (14, 19):
            draw.line((cx - int(15 * s), cy + int(dy * s), cx + int(15 * s), cy + int(dy * s)), fill=pal.text_dim, width=max(1, int(2 * s)))
    elif kind == "rain":
        draw_cloud(cx, cy - int(4 * s))
        for dx in (-10, 0, 10):
            x0 = cx + int(dx * s)
            draw.line((x0, cy + int(11 * s), x0 - int(3 * s), cy + int(19 * s)), fill=rain_color, width=max(1, int(2 * s)))
    elif kind == "snow":
        draw_cloud(cx, cy - int(4 * s))
        for dx in (-10, 0, 10):
            x0 = cx + int(dx * s)
            y0 = cy + int(15 * s)
            r = max(1, int(2.2 * s))
            draw.ellipse((x0 - r, y0 - r, x0 + r, y0 + r), fill=pal.text_main)
    elif kind == "storm":
        draw_cloud(cx, cy - int(4 * s))
        pts = [
            (cx + int(2 * s), cy + int(8 * s)),
            (cx - int(6 * s), cy + int(16 * s)),
            (cx + int(1 * s), cy + int(16 * s)),
            (cx - int(4 * s), cy + int(24 * s)),
        ]
        draw.line(pts, fill=sun_color, width=max(1, int(2 * s)))


def _fetch_open_meteo(city: str) -> WeatherData | None:
    try:
        q = urllib.parse.urlencode({"name": city, "count": 1, "language": "en", "format": "json"})
        geo_url = f"https://geocoding-api.open-meteo.com/v1/search?{q}"
        with urllib.request.urlopen(urllib.request.Request(geo_url, headers={"User-Agent": "qk80-live/0.2"}), timeout=6.0) as resp:
            geo = json.loads(resp.read().decode("utf-8"))
        results = geo.get("results") or []
        if not results:
            return None
        loc = results[0]
        lat, lon = loc["latitude"], loc["longitude"]
        resolved_name = str(loc.get("name", city))

        fq = urllib.parse.urlencode(
            {
                "latitude": lat,
                "longitude": lon,
                "current": "temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m",
                "hourly": "temperature_2m,weather_code",
                "daily": "temperature_2m_max,temperature_2m_min",
                "forecast_days": 2,
                "timezone": "auto",
            }
        )
        fc_url = f"https://api.open-meteo.com/v1/forecast?{fq}"
        with urllib.request.urlopen(urllib.request.Request(fc_url, headers={"User-Agent": "qk80-live/0.2"}), timeout=6.0) as resp:
            fc = json.loads(resp.read().decode("utf-8"))

        cur = fc["current"]
        daily = fc["daily"]
        hourly = fc["hourly"]
        cond, icon = _wmo_condition(int(cur.get("weather_code", 0)))

        temps_h = hourly.get("temperature_2m") or []
        codes_h = hourly.get("weather_code") or []
        cur_hour_idx = min(max(0, time.localtime().tm_hour), max(0, len(temps_h) - 1))

        slots_list: list[ForecastSlot] = []
        for delta in (3, 6, 9):
            idx = min(len(temps_h) - 1, cur_hour_idx + delta)
            _, s_icon = _wmo_condition(int(codes_h[idx])) if idx < len(codes_h) else ("", "cloud")
            t_val = float(temps_h[idx]) if idx < len(temps_h) else float(cur["temperature_2m"])
            slots_list.append(ForecastSlot(f"+{delta}H", t_val, s_icon))

        return WeatherData(
            city=resolved_name,
            temp_c=float(cur["temperature_2m"]),
            high_c=float(daily["temperature_2m_max"][0]),
            low_c=float(daily["temperature_2m_min"][0]),
            humidity=int(cur.get("relative_humidity_2m", 0)),
            wind_kmh=float(cur.get("wind_speed_10m", 0.0)),
            condition=cond,
            icon=icon,
            slots=(slots_list[0], slots_list[1], slots_list[2]),
            stale=False,
        )
    except Exception:
        return None


def _sample_weather(city: str) -> WeatherData:
    return WeatherData(
        city=city or "Tokyo",
        temp_c=22.0,
        high_c=25.0,
        low_c=16.0,
        humidity=58,
        wind_kmh=12.4,
        condition="PARTLY CLOUDY",
        icon="partly",
        slots=(
            ForecastSlot("+3H", 24.0, "sun"),
            ForecastSlot("+6H", 21.0, "partly"),
            ForecastSlot("+9H", 18.0, "rain"),
        ),
        stale=False,
    )


class WeatherPlugin(LivePlugin):
    """Keyless Open-Meteo live weather & 9-hour forecast plugin."""

    name = "weather"
    description = "Current temp, conditions, vector icon & 9-hour forecast via Open-Meteo"
    default_fps = 0.5
    standby_text = "Weather offline"

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        super().__init__(config)
        self._font_city = FontChain(DEFAULT_TITLE_FONT_SPECS, 14)
        self._font_temp = load_font(42)
        self._font_cond = load_font(12)
        self._font_small = load_font(11)
        self._font_slot_temp = load_font(13)
        self._lock = threading.Lock()
        self._city = "Tokyo"
        self._units = "C"
        self._theme_name = "midnight"
        self._palette = THEMES["midnight"]
        self._data: WeatherData | None = None
        self._last_fetch_t = 0.0
        self._fetching = False
        if config:
            self.on_config_change(config)

    def on_config_change(self, config: dict[str, Any]) -> None:
        super().on_config_change(config)
        new_city = str(config.get("city", "Tokyo")).strip() or "Tokyo"
        new_units = str(config.get("units", "C")).strip().upper()
        if new_units not in ("C", "F"):
            new_units = "C"
        req_theme = str(config.get("theme", "midnight")).strip().lower()
        new_theme = req_theme if req_theme in THEMES else "midnight"

        city_changed = new_city.lower() != self._city.lower()
        self._city = new_city
        self._units = new_units
        self._theme_name = new_theme
        self._palette = THEMES[new_theme]
        if city_changed:
            with self._lock:
                self._last_fetch_t = 0.0

    def _trigger_fetch(self) -> None:
        with self._lock:
            if self._fetching:
                return
            self._fetching = True
            target_city = self._city

        def worker() -> None:
            res = _fetch_open_meteo(target_city)
            with self._lock:
                if res is not None:
                    self._data = res
                elif self._data is not None:
                    self._data.stale = True
                self._last_fetch_t = time.monotonic()
                self._fetching = False

        threading.Thread(target=worker, daemon=True, name="qk80-weather-fetch").start()

    def on_start(self) -> None:
        self._trigger_fetch()

    def _fmt_temp(self, temp_c: float, *, unit_suffix: bool = False) -> str:
        val = _c_to_f(temp_c) if self._units == "F" else temp_c
        return f"{int(round(val))}°{self._units}" if unit_suffix else f"{int(round(val))}°"

    def render(self, elapsed_s: float) -> Image.Image | None:
        now = time.monotonic()
        with self._lock:
            need_fetch = (self._data is None or (now - self._last_fetch_t) >= _REFRESH_INTERVAL_S) and not self._fetching
            data = self._data
        if need_fetch:
            self._trigger_fetch()
        if data is None:
            # Show clean loading placeholder without blocking or flashing screensaver
            return self.render_loading()
        return self.render_weather(data)

    def render_loading(self) -> Image.Image:
        pal = self._palette
        img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), pal.bg)
        draw = ImageDraw.Draw(img)
        ribbon, _ = self._font_city.render_ribbon(self._city.upper(), pal.accent, 22, bg_color=pal.bg)
        img.paste(ribbon.crop((0, 0, min(ribbon.width, 200), 22)), (18, 16))
        draw.text((18, 72), "Fetching weather...", font=self._font_cond, fill=pal.text_dim)
        return img

    def render_preview(self, elapsed_s: float) -> Image.Image:
        return self.render_weather(_sample_weather(self._city))

    def render_weather(self, data: WeatherData) -> Image.Image:
        pal = self._palette
        img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), pal.bg)
        draw = ImageDraw.Draw(img)

        # Top bar: City + condition
        ribbon, _ = self._font_city.render_ribbon(data.city.upper(), pal.accent, 22, bg_color=pal.bg)
        img.paste(ribbon.crop((0, 0, min(ribbon.width, 180), 22)), (16, 12))

        cond_bb = draw.textbbox((0, 0), data.condition, font=self._font_small)
        cond_w = cond_bb[2] - cond_bb[0]
        draw.text((LCD_WIDTH - 16 - cond_w, 16), data.condition, font=self._font_small, fill=pal.text_dim)

        # Left vector weather icon
        _draw_weather_icon(draw, data.icon, 58, 66, 1.0, pal)

        # Big temperature + H/L/Humidity/Wind
        draw.text((104, 38), self._fmt_temp(data.temp_c, unit_suffix=True), font=self._font_temp, fill=pal.text_main)

        meta_x = 222
        draw.text((meta_x, 42), f"H {self._fmt_temp(data.high_c)}  L {self._fmt_temp(data.low_c)}", font=self._font_small, fill=pal.text_main)
        draw.text((meta_x, 60), f"HUM  {data.humidity}%", font=self._font_small, fill=pal.text_dim)
        wind_val = f"{data.wind_kmh * 0.621371:.0f} mph" if self._units == "F" else f"{data.wind_kmh:.0f} km/h"
        draw.text((meta_x, 78), f"WND  {wind_val}", font=self._font_small, fill=pal.text_dim)

        # Bottom 3-slot mini forecast strip
        strip_y = 104
        slot_w = 92
        gap = 6
        start_x = 16
        for idx, slot in enumerate(data.slots):
            sx = start_x + idx * (slot_w + gap)
            draw.rectangle((sx, strip_y, sx + slot_w, strip_y + 52), fill=pal.card_bg, outline=pal.border, width=1)
            draw.text((sx + 8, strip_y + 6), slot.label, font=self._font_small, fill=pal.text_dim)
            _draw_weather_icon(draw, slot.icon, sx + 26, strip_y + 34, 0.52, pal)
            t_txt = self._fmt_temp(slot.temp_c, unit_suffix=False)
            t_bb = draw.textbbox((0, 0), t_txt, font=self._font_slot_temp)
            t_w = t_bb[2] - t_bb[0]
            draw.text((sx + slot_w - 10 - t_w, strip_y + 24), t_txt, font=self._font_slot_temp, fill=pal.text_main)

        if data.stale:
            draw.text((LCD_WIDTH - 46, 158), "STALE", font=self._font_small, fill=pal.accent)

        return img
