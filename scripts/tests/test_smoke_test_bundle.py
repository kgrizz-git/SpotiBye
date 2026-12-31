"""Tests for scripts/smoke_test_bundle.py using stand-in apps."""

from __future__ import annotations

import sys

from scripts.smoke_test_bundle import run_smoke_test

_WRITE = "import os,pathlib;pathlib.Path(os.environ['SPOTIBYE_SMOKE_RESULT']).write_text({!r})"


def _run(code: str, timeout: float = 30) -> list[str]:
    return run_smoke_test([sys.executable, "-c", code], timeout)


def test_ok_result_passes() -> None:
    assert _run(_WRITE.format("ok")) == []


def test_reported_problem_fails() -> None:
    assert _run(_WRITE.format("popup missing")) == ["popup missing"]


def test_clean_exit_without_result_fails() -> None:
    assert _run("pass") == ["app never reported a result"]


def test_crash_after_ok_fails() -> None:
    problems = _run(_WRITE.format("ok") + ";raise SystemExit(3)")
    assert problems == ["app exited with code 3"]


def test_hang_is_killed_and_fails() -> None:
    problems = _run("import time;time.sleep(60)", timeout=1)
    assert problems[0] == "app did not finish within 1s"
