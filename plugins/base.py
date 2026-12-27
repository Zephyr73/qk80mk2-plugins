"""Base contract for QK80 MK2 'Live' display plugins.

The companion desktop host (or ``runner.py`` CLI) activates **one plugin at a
time** and drives it through a predictable lifecycle:

1. ``plugin.on_start()`` — open any external feeds (SMTC, HTTP, WebSocket, etc.).
2. Repeatedly call ``plugin.render(elapsed_s)`` at ``default_fps``:
   - Return a ``320x172`` ``RGB`` ``PIL.Image.Image`` to push to the keyboard.
   - Return ``None`` when there is nothing active to display (the host sends
     ``set_standby(plugin.standby_message())`` and ``disconnect()`` so the
     keyboard shows its pure-black big-clock screensaver).
3. ``plugin.on_stop()`` — release external handles cleanly.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from PIL import Image


class LivePlugin(ABC):
    """Abstract base class implemented by every QK80 MK2 live-display plugin."""

    name: str = ""
    description: str = ""
    default_fps: float = 2.0
    standby_text: str = "Live paused"
    standby_timeout_s: int = 10

    def on_start(self) -> None:
        """Called once before the first ``render()`` call."""

    @abstractmethod
    def render(self, elapsed_s: float) -> Image.Image | None:
        """Render the current frame (320x172 RGB) or ``None`` for standby."""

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
