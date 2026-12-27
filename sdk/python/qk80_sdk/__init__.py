"""Shared Python SDK for QK80 MK2 'Live' display plugins."""

from __future__ import annotations

from .base import LivePlugin
from .config import (
    VALID_FIELD_TYPES,
    format_config_value,
    load_manifest,
    parse_cli_value,
    validate_and_merge_config,
    validate_manifest,
)
from .fonts import (
    DEFAULT_ARTIST_FONT_SPECS,
    DEFAULT_TITLE_FONT_SPECS,
    FontChain,
    MarqueeRenderer,
    load_font,
    parse_hex_color,
    read_ttf_cmap,
)

LCD_WIDTH = 320
LCD_HEIGHT = 172

__all__ = [
    "DEFAULT_ARTIST_FONT_SPECS",
    "DEFAULT_TITLE_FONT_SPECS",
    "FontChain",
    "LCD_HEIGHT",
    "LCD_WIDTH",
    "LivePlugin",
    "MarqueeRenderer",
    "VALID_FIELD_TYPES",
    "format_config_value",
    "load_font",
    "load_manifest",
    "parse_cli_value",
    "parse_hex_color",
    "read_ttf_cmap",
    "validate_and_merge_config",
    "validate_manifest",
]
