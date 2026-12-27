"""Registry of available QK80 MK2 'Live' display plugins."""

from __future__ import annotations

from .base import LivePlugin
from .hello_live import HelloLivePlugin
from .music_player import MusicPlayerPlugin

PLUGINS: dict[str, type[LivePlugin]] = {
    "hello": HelloLivePlugin,
    "music": MusicPlayerPlugin,
}


def create_plugin(name: str, **kwargs) -> LivePlugin:
    """Instantiate a registered plugin by name."""
    key = name.strip().lower()
    if key not in PLUGINS:
        available = ", ".join(sorted(PLUGINS))
        raise KeyError(f"Unknown plugin {name!r}. Available plugins: {available}")
    return PLUGINS[key](**kwargs)


__all__ = [
    "HelloLivePlugin",
    "LivePlugin",
    "MusicPlayerPlugin",
    "PLUGINS",
    "create_plugin",
]
