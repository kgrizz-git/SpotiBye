"""Tests for shared logging setup."""

from __future__ import annotations

import logging

import pytest

from src.shared import logging_config


@pytest.fixture
def bare_root_logger(monkeypatch: pytest.MonkeyPatch) -> logging.Logger:
    """Give basicConfig a root logger with no handlers, restored afterwards."""
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "level", root.level)
    return root


def test_no_stream_handler_without_stderr(
    bare_root_logger: logging.Logger, monkeypatch: pytest.MonkeyPatch
) -> None:
    # PyInstaller's windowed bootloader sets sys.stderr to None.
    monkeypatch.setattr("sys.stderr", None)
    logging_config.configure_logging()
    assert [type(h) for h in bare_root_logger.handlers] == [logging.NullHandler]


def test_logs_to_stderr_when_available(bare_root_logger: logging.Logger) -> None:
    logging_config.configure_logging()
    assert [type(h) for h in bare_root_logger.handlers] == [logging.StreamHandler]
