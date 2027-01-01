"""Tests for shared logging setup."""

from __future__ import annotations

import io
import logging

import pytest

from src.shared import logging_config


def _configured_handlers(monkeypatch: pytest.MonkeyPatch) -> list[type]:
    """Run configure_logging() against an empty root logger, then restore it."""
    root = logging.getLogger()
    # Done here, not in a fixture: pytest adds its own root handlers between
    # fixture setup and the test body, and basicConfig() skips a non-empty root.
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "level", root.level)
    logging_config.configure_logging()
    return [type(handler) for handler in root.handlers]


def test_no_stream_handler_without_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    # PyInstaller's windowed bootloader sets sys.stderr to None.
    monkeypatch.setattr("sys.stderr", None)
    assert _configured_handlers(monkeypatch) == [logging.NullHandler]


def test_no_stream_handler_when_kivy_wrapped_missing_stderr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Kivy replaces sys.stderr with a wrapper even when there is no console.
    monkeypatch.setattr("sys.stderr", io.StringIO())
    monkeypatch.setattr("sys.__stderr__", None)
    assert _configured_handlers(monkeypatch) == [logging.NullHandler]


def test_logs_to_stderr_when_available(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _configured_handlers(monkeypatch) == [logging.StreamHandler]
