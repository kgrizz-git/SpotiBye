#!/usr/bin/env python3
"""Launcher for backend-integrated SpotiBye frontend."""

from __future__ import annotations

import sys
from pathlib import Path

_SRC_DIR = Path(__file__).parent.resolve() / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from src.frontend.app import SpotifyExporterApp  # noqa: E402
from src.frontend.utils.smoke_check import (  # noqa: E402
    install_smoke_check,
    smoke_result_path,
)


def main() -> None:
    """Launch the backend-integrated frontend app."""
    app = SpotifyExporterApp()
    result_path = smoke_result_path()
    if result_path is not None:
        install_smoke_check(app, result_path)
    app.run()


if __name__ == "__main__":
    main()
