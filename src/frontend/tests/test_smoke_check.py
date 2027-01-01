"""Tests for the packaged-build startup self-check."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from src.frontend.utils import smoke_check


class _FakeScreenManager:
    def __init__(self, *names: str) -> None:
        self.screen_names = list(names)
        self.current = names[0]
        self.current_screen = SimpleNamespace(children=[object()])


@pytest.fixture(autouse=True)
def _fake_ui(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(smoke_check, "ScreenManager", _FakeScreenManager)
    monkeypatch.setattr(smoke_check, "ENABLE_BACKEND_SELECTOR", True)


def _problems(root: object, popup: object | None) -> list[str]:
    app = SimpleNamespace(root=root, backend_selector_popup=popup)
    return smoke_check.find_startup_problems(app)  # pyright: ignore[reportArgumentType]


def test_healthy_app_has_no_problems() -> None:
    assert _problems(_FakeScreenManager("login", "main"), object()) == []


def test_error_label_fallback_is_a_problem() -> None:
    label = SimpleNamespace(text="Error starting app: boom")
    assert "Error starting app: boom" in _problems(label, object())[0]


def test_wrong_or_empty_active_screen_is_a_problem() -> None:
    root = _FakeScreenManager("login", "main")
    root.current_screen.children = []
    assert _problems(root, object()) == ["login screen is empty"]
    root.current = "main"
    assert _problems(root, object()) == ["active screen is 'main', not 'login'"]


def test_missing_screen_and_popup_are_problems() -> None:
    problems = _problems(_FakeScreenManager("login"), None)
    assert problems == [
        "missing screens: ['main']",
        "backend selector popup did not open",
    ]


def test_result_path_is_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(smoke_check.SMOKE_RESULT_ENV, raising=False)
    assert smoke_check.smoke_result_path() is None
