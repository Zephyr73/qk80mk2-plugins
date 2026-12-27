"""Stock & Crypto Market Ticker plugin for the QK80 MK2 'Live' theme.

Fetches 1-day intraday chart points and prices from Yahoo Finance's public
chart endpoint on a background daemon thread (every 60s and on config
updates), rotating cleanly across configured symbols. Never blocks ``render()``.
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
from qk80_sdk import LCD_HEIGHT, LCD_WIDTH, LivePlugin, load_font

BG = (10, 11, 13)
CARD_BG = (18, 20, 24)
BORDER = (46, 50, 58)
TEXT_MAIN = (244, 246, 248)
TEXT_DIM = (140, 148, 164)
UP_COLOR = (46, 224, 138)
UP_FILL = (20, 56, 38)
DOWN_COLOR = (255, 75, 62)
DOWN_FILL = (62, 24, 26)

_REFRESH_INTERVAL_S = 60.0


@dataclass
class QuoteData:
    symbol: str
    price: float
    prev_close: float
    high: float
    low: float
    series: list[float]

    @property
    def change_pct(self) -> float:
        if self.prev_close <= 0:
            return 0.0
        return ((self.price - self.prev_close) / self.prev_close) * 100.0


def _parse_symbols(raw: str) -> list[str]:
    out: list[str] = []
    for part in raw.split(","):
        sym = part.strip().upper()
        if sym and sym not in out:
            out.append(sym)
    return out or ["BTC-USD"]


def _fmt_price(val: float) -> str:
    if val >= 1000:
        return f"${val:,.2f}"
    if val >= 10:
        return f"${val:.2f}"
    return f"${val:.4f}"


def _fetch_yahoo_quote(symbol: str) -> QuoteData | None:
    enc = urllib.parse.quote(symbol, safe="")
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{enc}?range=1d&interval=15m"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 qk80-live/0.2"})
    try:
        with urllib.request.urlopen(req, timeout=6.0) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        result = payload["chart"]["result"][0]
        meta = result["meta"]
        price = float(meta.get("regularMarketPrice", 0.0))
        prev_close = float(meta.get("chartPreviousClose", meta.get("previousClose", price)))
        closes_raw = (result.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
        series = [float(x) for x in closes_raw if x is not None]
        if not series and price > 0:
            series = [prev_close, price]
        if price <= 0 and series:
            price = series[-1]
        hi = float(meta.get("regularMarketDayHigh") or max(series))
        lo = float(meta.get("regularMarketDayLow") or min(series))
        return QuoteData(symbol=symbol, price=price, prev_close=prev_close, high=hi, low=lo, series=series)
    except Exception:
        return None


def _sample_quote(symbol: str) -> QuoteData:
    pts = [
        91180 + 480 * math.sin(i * 0.42) + i * 95 + (280 if i % 5 == 0 else -120)
        for i in range(32)
    ]
    pts[-1] = 94280.50
    return QuoteData(
        symbol=symbol,
        price=94280.50,
        prev_close=91162.80,
        high=94890.00,
        low=90740.00,
        series=pts,
    )


class TickerPlugin(LivePlugin):
    """Rotating stock and crypto ticker with intraday sparklines."""

    name = "ticker"
    description = "Rotating stock & crypto ticker with intraday sparkline charts"
    default_fps = 1.0
    standby_text = "Ticker offline"

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        super().__init__(config)
        self._font_sym = load_font(18)
        self._font_price = load_font(30)
        self._font_badge = load_font(12)
        self._font_small = load_font(11)
        self._lock = threading.Lock()
        self._symbols = ["BTC-USD", "ETH-USD", "NVDA", "AAPL"]
        self._cycle_s = 8
        self._quotes: dict[str, QuoteData] = {}
        self._last_fetch_t = 0.0
        self._fetching = False
        if config:
            self.on_config_change(config)

    @property
    def symbols(self) -> list[str]:
        return list(self._symbols)

    def on_config_change(self, config: dict[str, Any]) -> None:
        super().on_config_change(config)
        new_syms = _parse_symbols(str(config.get("symbols", "BTC-USD, ETH-USD, NVDA, AAPL")))
        cycle_raw = config.get("cycle_seconds", 8)
        try:
            new_cycle = max(3, min(60, int(cycle_raw)))
        except (TypeError, ValueError):
            new_cycle = 8
        changed = new_syms != self._symbols
        self._symbols = new_syms
        self._cycle_s = new_cycle
        if changed:
            with self._lock:
                self._last_fetch_t = 0.0

    def _trigger_fetch(self) -> None:
        with self._lock:
            if self._fetching:
                return
            self._fetching = True
            targets = list(self._symbols)

        def worker() -> None:
            fetched: dict[str, QuoteData] = {}
            for sym in targets:
                q = _fetch_yahoo_quote(sym)
                if q is not None:
                    fetched[sym] = q
            with self._lock:
                self._quotes.update(fetched)
                self._last_fetch_t = time.monotonic()
                self._fetching = False

        threading.Thread(target=worker, daemon=True, name="qk80-ticker-fetch").start()

    def on_start(self) -> None:
        self._trigger_fetch()

    def render(self, elapsed_s: float) -> Image.Image | None:
        now = time.monotonic()
        with self._lock:
            need = (not self._quotes or (now - self._last_fetch_t) >= _REFRESH_INTERVAL_S) and not self._fetching
            quotes = dict(self._quotes)
        if need:
            self._trigger_fetch()

        syms = self._symbols
        idx = int(max(0.0, elapsed_s) // max(1, self._cycle_s)) % len(syms)
        sym = syms[idx]
        quote = quotes.get(sym)
        if quote is None:
            # Show any cached symbol while requested one fetches
            for fallback_sym in syms:
                if fallback_sym in quotes:
                    quote = quotes[fallback_sym]
                    break
        if quote is None:
            return self._render_loading(sym, idx, len(syms))
        return self.render_quote(quote, idx=idx, total=len(syms))

    def _render_loading(self, sym: str, idx: int, total: int) -> Image.Image:
        img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), BG)
        draw = ImageDraw.Draw(img)
        draw.text((18, 16), sym, font=self._font_sym, fill=TEXT_MAIN)
        draw.text((18, 72), "Fetching market data...", font=self._font_badge, fill=TEXT_DIM)
        self._draw_page_dots(draw, idx, total)
        return img

    def render_preview(self, elapsed_s: float) -> Image.Image:
        sym = self._symbols[0]
        return self.render_quote(_sample_quote(sym), idx=0, total=len(self._symbols))

    def _draw_page_dots(self, draw: ImageDraw.ImageDraw, idx: int, total: int) -> None:
        if total <= 1:
            return
        dot_w = 5
        gap = 5
        total_w = total * dot_w + (total - 1) * gap
        x0 = LCD_WIDTH - 16 - total_w
        for i in range(total):
            dx = x0 + i * (dot_w + gap)
            color = TEXT_MAIN if i == idx else BORDER
            draw.rectangle((dx, 22, dx + dot_w - 1, 26), fill=color)

    def render_quote(self, q: QuoteData, *, idx: int = 0, total: int = 1) -> Image.Image:
        img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), BG)
        draw = ImageDraw.Draw(img)

        is_up = q.change_pct >= 0.0
        accent = UP_COLOR if is_up else DOWN_COLOR
        fill_c = UP_FILL if is_up else DOWN_FILL

        # Header row: Symbol + change pill + page dots
        draw.text((16, 12), q.symbol, font=self._font_sym, fill=TEXT_MAIN)
        sign = "+" if is_up else ""
        pct_txt = f"{sign}{q.change_pct:.2f}%"
        pbb = draw.textbbox((0, 0), pct_txt, font=self._font_badge)
        pw = pbb[2] - pbb[0]
        sym_bb = draw.textbbox((0, 0), q.symbol, font=self._font_sym)
        bx = 16 + (sym_bb[2] - sym_bb[0]) + 10
        draw.rectangle((bx, 13, bx + pw + 12, 31), fill=fill_c, outline=accent, width=1)
        draw.text((bx + 6, 15), pct_txt, font=self._font_badge, fill=accent)
        self._draw_page_dots(draw, idx, total)

        # Big price + H/L range
        draw.text((16, 38), _fmt_price(q.price), font=self._font_price, fill=TEXT_MAIN)
        range_txt = f"H {_fmt_price(q.high)}   L {_fmt_price(q.low)}"
        draw.text((16, 76), range_txt, font=self._font_small, fill=TEXT_DIM)

        # Sparkline chart box
        cx0, cy0, cx1, cy1 = 16, 98, LCD_WIDTH - 16, 158
        draw.rectangle((cx0, cy0, cx1, cy1), fill=CARD_BG, outline=BORDER, width=1)

        pts = q.series
        if len(pts) >= 2:
            lo = min(min(pts), q.prev_close)
            hi = max(max(pts), q.prev_close)
            span = max(1e-9, hi - lo)
            pad_y = 6
            cw = (cx1 - cx0) - 8
            ch = (cy1 - cy0) - 2 * pad_y

            def to_xy(i: int, v: float) -> tuple[int, int]:
                x = cx0 + 4 + int(round((i / (len(pts) - 1)) * cw))
                y = cy1 - pad_y - int(round(((v - lo) / span) * ch))
                return x, y

            # Subtle dashed previous-close baseline
            base_y = cy1 - pad_y - int(round(((q.prev_close - lo) / span) * ch))
            for dx in range(cx0 + 4, cx1 - 4, 8):
                draw.line((dx, base_y, min(cx1 - 4, dx + 3), base_y), fill=BORDER, width=1)

            line_pts = [to_xy(i, v) for i, v in enumerate(pts)]
            poly = [(line_pts[0][0], cy1 - 1)] + line_pts + [(line_pts[-1][0], cy1 - 1)]
            draw.polygon(poly, fill=fill_c)
            draw.line(line_pts, fill=accent, width=2)

            lx, ly = line_pts[-1]
            draw.rectangle((lx - 2, ly - 2, lx + 2, ly + 2), fill=TEXT_MAIN)

        return img
