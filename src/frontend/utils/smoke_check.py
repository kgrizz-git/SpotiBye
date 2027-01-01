"""Opt-in startup self-check for packaged builds.

CI sets ``SPOTIBYE_SMOKE_RESULT`` to a file path and launches the PyInstaller
bundle. The app starts normally, checks that the real UI came up, writes the
result to that path, and quits. Release bundles are windowed, so a result file
is the only output channel that works on every platform.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import certifi
from kivy.clock import Clock
from kivy.uix.screenmanager import ScreenManager

from ..config.backend_config import ENABLE_BACKEND_SELECTOR

if TYPE_CHECKING:
    from ..app.backend_app import BackendSpotifyExporterApp

SMOKE_RESULT_ENV = "SPOTIBYE_SMOKE_RESULT"
SMOKE_OK = "ok"
# Long enough for the first frames and the backend selector popup to appear.
_CHECK_DELAY_SECONDS = 3.0


def smoke_result_path() -> Path | None:
    """Return the requested result path, or None for a normal launch."""
    raw = os.environ.get(SMOKE_RESULT_ENV, "").strip()
    return Path(raw) if raw else None


def find_startup_problems(app: BackendSpotifyExporterApp) -> list[str]:
    """Describe what is wrong with the started app; empty means healthy."""
    problems: list[str] = []
    root = app.root
    # build() catches exceptions and returns an error Label instead of raising.
    if not isinstance(root, ScreenManager):
        text = getattr(root, "text", "")
        problems.append(f"root is {type(root).__name__}, not ScreenManager: {text}")
    else:
        missing = {"login", "main"} - set(root.screen_names)
        if missing:
            problems.append(f"missing screens: {sorted(missing)}")
        elif root.current != "login":
            problems.append(f"active screen is {root.current!r}, not 'login'")
        elif not root.current_screen.children:
            problems.append("login screen is empty")
    if ENABLE_BACKEND_SELECTOR and app.backend_selector_popup is None:
        problems.append("backend selector popup did not open")
    if not Path(certifi.where()).is_file():
        problems.append("certifi CA bundle is missing")
    return problems


def install_smoke_check(app: BackendSpotifyExporterApp, result_path: Path) -> None:
    """Check the app shortly after startup, record the result, then quit."""

    def _check(_dt: float) -> None:
        try:
            problems = find_startup_problems(app)
            result_path.write_text("\n".join(problems) or SMOKE_OK, encoding="utf-8")
        finally:
            app.stop()

    app.bind(on_start=lambda _app: Clock.schedule_once(_check, _CHECK_DELAY_SECONDS))
