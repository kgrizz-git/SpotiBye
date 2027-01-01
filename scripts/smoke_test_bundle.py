#!/usr/bin/env python3
"""Launch a packaged SpotiBye build and check that its UI starts.

Usage: python scripts/smoke_test_bundle.py <path-to-executable> [--timeout N]

The app does the checking (src/frontend/utils/smoke_check.py) and writes "ok" or
a list of problems to a result file. A crash, hang, or missing result fails.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path


def _kill_tree(proc: subprocess.Popen[bytes]) -> None:
    """Kill the one-file bootloader and the app process it spawned."""
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            check=False,
            capture_output=True,
        )
    else:
        # The app may exit between the timeout and this call.
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
    proc.wait(timeout=30)


def run_smoke_test(command: list[str], timeout: float) -> list[str]:
    """Launch ``command`` and return the problems found; empty means it passed."""
    # An isolated home keeps the check away from real saved settings and tokens.
    # Windows can hold log files open briefly after exit, so ignore cleanup errors.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        home = Path(tmp)
        result = home / "smoke-result.txt"
        kivy_home = home / "kivy"
        kivy_home.mkdir()
        env = {
            **os.environ,
            "HOME": tmp,
            "USERPROFILE": tmp,
            "KIVY_HOME": str(kivy_home),
            "SPOTIBYE_SMOKE_RESULT": str(result),
        }
        problems: list[str] = []
        proc = subprocess.Popen(command, env=env, start_new_session=True)
        try:
            code = proc.wait(timeout=timeout)
            if code != 0:
                problems.append(f"app exited with code {code}")
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            problems.append(f"app did not finish within {timeout:g}s")

        if not result.is_file():
            problems.append("app never reported a result")
        elif (text := result.read_text(encoding="utf-8").strip()) != "ok":
            problems.append(text or "app wrote an empty result")

        if problems:
            for log in sorted(kivy_home.glob("logs/*.txt")):
                print(f"--- {log.name}")
                print(log.read_text(encoding="utf-8", errors="replace"))
        return problems


def main() -> int:
    """Run the smoke test from the command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--timeout", type=float, default=120)
    args = parser.parse_args()

    executable = args.executable.resolve()
    if not executable.is_file():
        print(f"Smoke test failed: {executable} does not exist", file=sys.stderr)
        return 1
    problems = run_smoke_test([str(executable)], args.timeout)
    for problem in problems:
        print(f"Smoke test failed: {problem}", file=sys.stderr)
    if not problems:
        print("Smoke test passed: the packaged app started and showed its UI.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
