"""Dynamic plugin discovery registry for QK80 MK2 'Live' display plugins.

Every folder ``plugins/<id>/`` containing a valid ``plugin.json`` manifest is
discovered automatically — contributors do not need to edit this file when
adding a new plugin.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parent.parent
_SDK_DIR = _ROOT / "sdk" / "python"
if _SDK_DIR.is_dir() and str(_SDK_DIR) not in sys.path:
    sys.path.insert(0, str(_SDK_DIR))

from qk80_sdk.base import LivePlugin  # noqa: E402
from qk80_sdk.config import load_manifest, validate_and_merge_config  # noqa: E402

PLUGINS_ROOT = Path(__file__).resolve().parent
PLUGINS: dict[str, type[LivePlugin]] = {}
MANIFESTS: dict[str, dict[str, Any]] = {}
PLUGIN_DIRS: dict[str, Path] = {}


def _load_class(plugin_dir: Path, manifest: dict[str, Any]) -> type[LivePlugin]:
    entry = plugin_dir / manifest["entry"]
    if not entry.is_file():
        raise FileNotFoundError(f"Plugin entry not found: {entry}")

    mod_name = f"qk80_plugin_{manifest['id']}"
    if mod_name in sys.modules:
        mod = sys.modules[mod_name]
    else:
        spec = importlib.util.spec_from_file_location(mod_name, str(entry))
        if spec is None or spec.loader is None:
            raise ImportError(f"Cannot load plugin module {entry}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)

    cls_name = manifest.get("class")
    if cls_name:
        cls = getattr(mod, cls_name)
        if not (isinstance(cls, type) and issubclass(cls, LivePlugin)):
            raise TypeError(f"{cls_name!r} in {entry} is not a LivePlugin subclass")
        return cls

    candidates = [
        obj
        for obj in vars(mod).values()
        if isinstance(obj, type)
        and issubclass(obj, LivePlugin)
        and obj is not LivePlugin
        and obj.__module__ == mod.__name__
    ]
    if len(candidates) != 1:
        raise ValueError(
            f"Expected 1 LivePlugin subclass in {entry} (or set 'class' in plugin.json), "
            f"found {len(candidates)}"
        )
    return candidates[0]


def discover_plugins(root: Path = PLUGINS_ROOT) -> dict[str, type[LivePlugin]]:
    """Scan ``plugins/<id>/plugin.json`` folders and populate registry dicts."""
    PLUGINS.clear()
    MANIFESTS.clear()
    PLUGIN_DIRS.clear()

    if not root.is_dir():
        return PLUGINS

    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.startswith(("_", ".")):
            continue
        manifest_path = child / "plugin.json"
        if not manifest_path.is_file():
            continue
        manifest = load_manifest(child)
        pid = manifest["id"]
        if manifest.get("runtime") != "python":
            continue
        cls = _load_class(child, manifest)
        PLUGINS[pid] = cls
        MANIFESTS[pid] = manifest
        PLUGIN_DIRS[pid] = child

    return PLUGINS


def create_plugin(
    name: str,
    *,
    config: dict[str, Any] | None = None,
    **kwargs: Any,
) -> LivePlugin:
    """Instantiate a discovered plugin by id with validated config merged."""
    key = name.strip().lower()
    if key not in PLUGINS:
        available = ", ".join(sorted(PLUGINS))
        raise KeyError(f"Unknown plugin {name!r}. Available plugins: {available}")

    manifest = MANIFESTS[key]
    merged_cfg = validate_and_merge_config(manifest.get("config_schema", []), config)
    cls = PLUGINS[key]
    try:
        plugin = cls(config=merged_cfg, **kwargs)
    except TypeError:
        plugin = cls(**kwargs)
    plugin.config = dict(merged_cfg)
    plugin.on_config_change(dict(merged_cfg))
    return plugin


discover_plugins()

HelloLivePlugin = PLUGINS.get("hello")
MusicPlayerPlugin = PLUGINS.get("music")

__all__ = [
    "HelloLivePlugin",
    "LivePlugin",
    "MANIFESTS",
    "MusicPlayerPlugin",
    "PLUGINS",
    "PLUGIN_DIRS",
    "create_plugin",
    "discover_plugins",
]
