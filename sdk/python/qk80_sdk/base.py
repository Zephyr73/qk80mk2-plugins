"""Base contract for QK80 MK2 'Live' display plugins.

Both the native Rust host (``qk80`` / ``qk80-app``) and ``runner.py`` drive
one active plugin at a time through a predictable lifecycle:

1. ``plugin.config`` is populated with validated defaults merged with user
   overrides, then ``plugin.on_config_change(plugin.config)`` is called.
2. ``plugin.on_start()`` opens external resources (SMTC, sockets, caches).
3. ``plugin.render(elapsed_s)`` is called repeatedly at ``default_fps``:
   - Return a ``320x172`` ``RGB`` ``PIL.Image.Image`` to push to the keyboard.
   - Return ``None`` when there is nothing active to display (the host sends
     ``set_standby(plugin.standby_message())`` and ``disconnect()`` so the
     keyboard shows its pure-black big-clock screensaver).
4. Whenever the user edits a setting in the GUI or CLI,
   ``plugin.on_config_change(new_config)`` is called on the render thread.
5. ``plugin.on_stop()`` releases external handles cleanly.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from PIL import Image


class LivePlugin(ABC):
    """Abstract base class implemented by every QK80 MK2 live-display plugin."""

    name: str = ""
    description: str = ""
    default_fps: float = 2.0
    standby_text: str = "Live paused"
    standby_timeout_s: int = 10

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self.config: dict[str, Any] = dict(config) if config is not None else {}

    def on_start(self) -> None:
        """Called once before the first ``render()`` call."""

    def on_config_change(self, config: dict[str, Any]) -> None:
        """Called when initial config is applied or updated live by the host."""
        self.config = dict(config)

    @abstractmethod
    def render(self, elapsed_s: float) -> Image.Image | None:
        """Render the current frame (320x172 RGB) or ``None`` for standby."""

    def render_preview(self, elapsed_s: float) -> Image.Image | None:
        """Render a deterministic offline preview frame for marketplace/CLI previews.

        Override this when ``render()`` depends on live OS state (e.g. active
        media sessions) so ``--preview`` and registry checks always produce a
        meaningful 320x172 card without external prerequisites.
        """
        return self.render(elapsed_s)

    def standby_message(self) -> str:
        """ASCII status text (<= 62 bytes) shown under the screensaver clock."""
        return self.standby_text

    def on_stop(self) -> None:
        """Called once on exit, even if rendering raised an exception."""

    def __enter__(self) -> LivePlugin:
        self.on_start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> bool:
        self.on_stop()
        return False
