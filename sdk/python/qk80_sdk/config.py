"""Manifest loading and schema-driven config validation for QK80 MK2 plugins."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

VALID_FIELD_TYPES: frozenset[str] = frozenset(
    {"select", "boolean", "integer", "number", "string", "secret", "color"}
)
VALID_RUNTIMES: frozenset[str] = frozenset({"python", "executable"})
_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")


def parse_hex_color(value: str) -> tuple[int, int, int]:
    """Parse ``#RRGGBB`` into an ``(r, g, b)`` tuple."""
    s = value.strip()
    if not _HEX_COLOR_RE.match(s):
        raise ValueError(f"Expected hex color '#RRGGBB', got {value!r}")
    return (int(s[1:3], 16), int(s[3:5], 16), int(s[5:7], 16))


def _normalize_select_options(field: dict[str, Any]) -> list[tuple[str, str]]:
    raw_opts = field.get("options") or []
    out: list[tuple[str, str]] = []
    for opt in raw_opts:
        if isinstance(opt, str):
            out.append((opt, opt))
        elif isinstance(opt, dict) and "value" in opt:
            val = str(opt["value"])
            lbl = str(opt.get("label", val))
            out.append((val, lbl))
        else:
            raise ValueError(f"Invalid select option {opt!r} in field {field.get('key')!r}")
    return out


def validate_manifest(manifest: dict[str, Any], source: str = "plugin.json") -> dict[str, Any]:
    """Validate a parsed ``plugin.json`` dict and raise ``ValueError`` on errors."""
    if not isinstance(manifest, dict):
        raise ValueError(f"{source}: manifest must be a JSON object")

    required_str = ("id", "name", "version", "author", "description", "runtime", "entry")
    for key in required_str:
        val = manifest.get(key)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"{source}: missing or empty string field {key!r}")

    pid = manifest["id"]
    if not _PLUGIN_ID_RE.match(pid):
        raise ValueError(
            f"{source}: invalid plugin id {pid!r} (lowercase alphanumeric, '-', '_', max 48 chars)"
        )

    runtime = manifest["runtime"]
    if runtime not in VALID_RUNTIMES:
        raise ValueError(f"{source}: runtime must be one of {sorted(VALID_RUNTIMES)}, got {runtime!r}")

    fps = manifest.get("default_fps", 2.0)
    if isinstance(fps, bool) or not isinstance(fps, (int, float)) or not (0.05 <= float(fps) <= 30.0):
        raise ValueError(f"{source}: default_fps must be between 0.05 and 30.0, got {fps!r}")

    standby_text = manifest.get("standby_text", "Live paused")
    if not isinstance(standby_text, str):
        raise ValueError(f"{source}: standby_text must be a string")
    if len(standby_text.encode("ascii", errors="strict")) > 62:
        raise ValueError(f"{source}: standby_text must be ASCII and <= 62 bytes")

    timeout_s = manifest.get("standby_timeout_s", 10)
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, int) or not (1 <= timeout_s <= 3600):
        raise ValueError(f"{source}: standby_timeout_s must be an integer in 1..3600, got {timeout_s!r}")

    schema = manifest.get("config_schema", [])
    if not isinstance(schema, list):
        raise ValueError(f"{source}: config_schema must be a list")

    seen_keys: set[str] = set()
    for idx, field in enumerate(schema):
        if not isinstance(field, dict):
            raise ValueError(f"{source}: config_schema[{idx}] must be an object")
        fkey = field.get("key")
        ftype = field.get("type")
        flabel = field.get("label")
        if not isinstance(fkey, str) or not fkey.strip():
            raise ValueError(f"{source}: config_schema[{idx}] missing 'key'")
        if fkey in seen_keys:
            raise ValueError(f"{source}: duplicate config_schema key {fkey!r}")
        seen_keys.add(fkey)
        if ftype not in VALID_FIELD_TYPES:
            raise ValueError(
                f"{source}: config_schema[{fkey!r}] invalid type {ftype!r}; "
                f"expected one of {sorted(VALID_FIELD_TYPES)}"
            )
        if not isinstance(flabel, str) or not flabel.strip():
            raise ValueError(f"{source}: config_schema[{fkey!r}] missing 'label'")
        if "default" not in field:
            raise ValueError(f"{source}: config_schema[{fkey!r}] missing 'default'")

        if ftype == "select":
            opts = _normalize_select_options(field)
            if not opts:
                raise ValueError(f"{source}: select field {fkey!r} must have non-empty 'options'")
            valid_vals = {v for v, _ in opts}
            if str(field["default"]) not in valid_vals:
                raise ValueError(
                    f"{source}: select field {fkey!r} default {field['default']!r} "
                    f"not in options {sorted(valid_vals)}"
                )
        elif ftype == "boolean":
            if not isinstance(field["default"], bool):
                raise ValueError(f"{source}: boolean field {fkey!r} default must be a bool")
        elif ftype == "integer":
            d = field["default"]
            if isinstance(d, bool) or not isinstance(d, int):
                raise ValueError(f"{source}: integer field {fkey!r} default must be an int")
        elif ftype == "number":
            d = field["default"]
            if isinstance(d, bool) or not isinstance(d, (int, float)):
                raise ValueError(f"{source}: number field {fkey!r} default must be numeric")
        elif ftype == "color":
            if not isinstance(field["default"], str) or not _HEX_COLOR_RE.match(field["default"]):
                raise ValueError(f"{source}: color field {fkey!r} default must be '#RRGGBB'")
        elif ftype in ("string", "secret"):
            if not isinstance(field["default"], str):
                raise ValueError(f"{source}: {ftype} field {fkey!r} default must be a string")

        # Validate min/max ordering if numeric
        if ftype in ("integer", "number"):
            lo = field.get("min")
            hi = field.get("max")
            if lo is not None and hi is not None and lo > hi:
                raise ValueError(f"{source}: field {fkey!r} has min > max ({lo} > {hi})")
            if lo is not None and field["default"] < lo:
                raise ValueError(f"{source}: field {fkey!r} default {field['default']} < min {lo}")
            if hi is not None and field["default"] > hi:
                raise ValueError(f"{source}: field {fkey!r} default {field['default']} > max {hi}")

    return manifest


def load_manifest(plugin_dir: str | Path) -> dict[str, Any]:
    """Read and validate ``<plugin_dir>/plugin.json``."""
    manifest_path = Path(plugin_dir) / "plugin.json"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    return validate_manifest(data, source=str(manifest_path))


def _coerce_field_value(field: dict[str, Any], value: Any) -> Any:
    fkey = field["key"]
    ftype = field["type"]

    if ftype == "select":
        opts = _normalize_select_options(field)
        valid_vals = {v for v, _ in opts}
        s = str(value)
        if s not in valid_vals:
            raise ValueError(f"Invalid value {value!r} for {fkey!r}; expected one of {sorted(valid_vals)}")
        return s

    if ftype == "boolean":
        if not isinstance(value, bool):
            raise ValueError(f"Invalid boolean value {value!r} for {fkey!r}")
        return value

    if ftype == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"Invalid integer value {value!r} for {fkey!r}")
        lo = field.get("min")
        hi = field.get("max")
        if lo is not None and value < lo:
            raise ValueError(f"Value {value} for {fkey!r} is below minimum {lo}")
        if hi is not None and value > hi:
            raise ValueError(f"Value {value} for {fkey!r} is above maximum {hi}")
        return value

    if ftype == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"Invalid numeric value {value!r} for {fkey!r}")
        num = float(value)
        lo = field.get("min")
        hi = field.get("max")
        if lo is not None and num < float(lo):
            raise ValueError(f"Value {num} for {fkey!r} is below minimum {lo}")
        if hi is not None and num > float(hi):
            raise ValueError(f"Value {num} for {fkey!r} is above maximum {hi}")
        return num

    if ftype == "color":
        if not isinstance(value, str) or not _HEX_COLOR_RE.match(value.strip()):
            raise ValueError(f"Invalid hex color {value!r} for {fkey!r}; expected '#RRGGBB'")
        return value.strip().upper()

    if ftype in ("string", "secret"):
        if not isinstance(value, str):
            raise ValueError(f"Invalid string value {value!r} for {fkey!r}")
        return value

    raise ValueError(f"Unsupported field type {ftype!r} for {fkey!r}")


def validate_and_merge_config(
    schema: list[dict[str, Any]],
    overrides: dict[str, Any] | None = None,
    *,
    strict_unknown: bool = False,
) -> dict[str, Any]:
    """Merge user overrides onto schema defaults and validate every field."""
    merged: dict[str, Any] = {}
    by_key: dict[str, dict[str, Any]] = {}
    for field in schema:
        key = field["key"]
        by_key[key] = field
        merged[key] = _coerce_field_value(field, field["default"])

    if not overrides:
        return merged

    for key, val in overrides.items():
        if key not in by_key:
            if strict_unknown:
                valid = ", ".join(sorted(by_key)) or "(none)"
                raise ValueError(f"Unknown config key {key!r}. Valid keys: {valid}")
            continue
        merged[key] = _coerce_field_value(by_key[key], val)
    return merged


def parse_cli_value(field: dict[str, Any], raw: str) -> Any:
    """Parse a CLI ``key=value`` raw string according to a schema field definition."""
    ftype = field["type"]
    fkey = field["key"]

    if ftype == "boolean":
        low = raw.strip().lower()
        if low in ("true", "1", "yes", "on"):
            return True
        if low in ("false", "0", "no", "off"):
            return False
        raise ValueError(f"Invalid boolean {raw!r} for {fkey!r} (use true/false)")

    if ftype == "integer":
        try:
            val = int(raw.strip())
        except ValueError as exc:
            raise ValueError(f"Invalid integer {raw!r} for {fkey!r}") from exc
        return _coerce_field_value(field, val)

    if ftype == "number":
        try:
            val = float(raw.strip())
        except ValueError as exc:
            raise ValueError(f"Invalid number {raw!r} for {fkey!r}") from exc
        return _coerce_field_value(field, val)

    return _coerce_field_value(field, raw)


def format_config_value(field: dict[str, Any], value: Any) -> str:
    """Format a config value safely for CLI display (redacting ``secret`` fields)."""
    if field.get("type") == "secret":
        return "********" if value else ""
    return str(value)
