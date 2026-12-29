#!/usr/bin/env python3
"""
Local dependency checks: manifest agreement, security, and outdated packages.

This script checks for:
1. Manifest drift between `requirements.txt` and `pyproject.toml` (runtime deps)
2. Security vulnerabilities (pip-audit, npm audit)
3. Outdated packages (pip-review, npm outdated)

Security enforcement for pushes and PRs is OSV-Scanner's job (pre-commit and
GitHub Actions); the audit commands here are for ad hoc use. The manifest check
is the exception: it runs in `scripts/verify-all.sh` and the CI hygiene job
because CI installs from `pyproject.toml` while release builds install from
`requirements.txt`, so divergence silently ships a different dependency set.

Usage:
    python scripts/check-dependencies.py [--manifests] [--security] [--outdated]

Options:
    --manifests             Check only that the two manifests agree
    --security              Check only for security vulnerabilities
    --outdated              Check only for outdated packages
    --pip-audit-ignore-args Print active pip-audit --ignore-vuln arguments
    (none)                  Run all checks
"""

import argparse
import re
import shlex
import subprocess  # nosec: B404 - subprocess is needed for security scanning
import sys
import tomllib
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

REPO_ROOT = Path(__file__).resolve().parent.parent

#: Canonical manifest filenames, referenced in messages and defaults.
REQUIREMENTS_FILE = "requirements.txt"
PYPROJECT_FILE = "pyproject.toml"

#: Packages that are intentionally declared in only one manifest, mapped to
#: ``(expected_file, reason)``. Anything not listed here must appear in both
#: with the same extras and specifier, and the direction is enforced so an
#: allowlisted entry cannot quietly migrate to the other manifest.
MANIFEST_ALLOWLIST: dict[str, tuple[str, str]] = {
    # build-only tool: `build.yml` bundles the app and needs PyInstaller, but it
    # is not a runtime dependency, so it stays out of the packaged metadata.
    "pyinstaller": (
        REQUIREMENTS_FILE,
        "build-only tool, pinned in requirements.txt for build.yml",
    ),
}

#: Root OSV-Scanner config whose time-boxed suppressions also gate pip-audit.
OSV_SUPPRESSIONS_FILE = "osv-scanner.toml"

#: Advisory IDs allowed through the shell-split --pip-audit-ignore-args channel.
_ADVISORY_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")

#: Characters allowed in a PEP 508 distribution name. Used by the linear
#: splitter below; no regex, so there is no backtracking to exploit.
_NAME_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
)


def run_command(cmd, cwd=None, description=None):
    """Run a shell command and return success status."""
    if description:
        print(f"\n{'=' * 60}")
        print(f"🔍 {description}")
        print("=" * 60)

    try:
        if isinstance(cmd, str):
            cmd = shlex.split(cmd)

        result = subprocess.run(  # nosec: B603 - using shell=False with validated input
            cmd, cwd=cwd, shell=False, capture_output=False, text=True
        )
        return result.returncode == 0
    except FileNotFoundError:
        cmd_name = cmd.split()[0] if isinstance(cmd, str) else cmd[0]
        print(f"❌ Command not found: {cmd_name}")
        print(f"   Install with: pip install {cmd_name}")
        return False


def normalize_name(name: str) -> str:
    """Normalize a distribution name per PEP 503 (case and separators)."""
    return re.sub(r"[-_.]+", "-", name).lower()


class Requirement(NamedTuple):
    """The parts of a requirement that change what gets installed."""

    extras: tuple[str, ...]
    spec: str

    def __str__(self) -> str:
        extras = f"[{','.join(self.extras)}]" if self.extras else ""
        return f"{extras}{self.spec}"


def _strip_comment(line: str) -> str:
    """Drop a pip-style comment without eating URL fragments.

    pip only treats ``#`` as a comment when it starts the line or follows
    whitespace, so ``name @ https://host/path#sha256=...`` keeps its fragment.
    """
    if line.lstrip().startswith("#"):
        return ""
    marker = re.search(r"\s#", line)
    if marker is not None:
        line = line[: marker.start()]
    return line.strip()


def _parse_requirement(line: str) -> tuple[str, Requirement] | None:
    """Split ``name[extras]specifier`` without a backtracking-prone regex."""
    text = line.strip()
    end = 0
    while end < len(text) and text[end] in _NAME_CHARS:
        end += 1
    name = text[:end]
    if not name or not name[0].isalnum():
        return None

    rest = text[end:]
    extras: tuple[str, ...] = ()
    if rest.startswith("["):
        close = rest.find("]")
        if close == -1:
            return None
        extras = tuple(
            sorted(
                normalize_name(extra.strip())
                for extra in rest[1:close].split(",")
                if extra.strip()
            )
        )
        rest = rest[close + 1 :]

    return normalize_name(name), Requirement(extras, rest.strip())


#: The only requirements-file options accepted. Each one selects where packages
#: come from, never which packages or versions are installed. Every option
#: token on a line is validated, so an allowed option cannot be paired with a
#: resolution-changing one (``--pre``, ``--find-links``, ``--requirement``,
#: ``--constraint``, ``--editable``, ...) to smuggle dependencies past the drift
#: comparison. ``--no-cache-dir`` is an install-time flag, not a requirements
#: file option, so it is rejected too.
_ALLOWED_LONG_OPTIONS = (
    "--index-url",
    "--extra-index-url",
    "--trusted-host",
)
_ALLOWED_SHORT_OPTIONS = ("-i",)


def _is_allowed_option(line: str) -> bool:
    """Return True only when every option token on ``line`` is allow-listed."""
    try:
        tokens = shlex.split(line)
    except ValueError:
        return False
    for token in tokens:
        option = token.split("=", maxsplit=1)[0]
        if not option.startswith("-"):
            # This token is the value of the preceding option.
            continue
        if option.startswith("--"):
            if option not in _ALLOWED_LONG_OPTIONS:
                return False
        elif option[:2] not in _ALLOWED_SHORT_OPTIONS:
            # Short options may be glued to their value, e.g. ``-ihttps://host``.
            return False
    return True


def parse_requirements_file(path: Path) -> dict[str, Requirement]:
    """Return ``{normalized_name: Requirement}`` for a requirements.txt file.

    Every option token on a line must be allow-listed; any other option, a
    duplicate normalized name, or a line that is not a named requirement raises
    ``ValueError`` so nothing escapes the comparison.
    """
    requirements: dict[str, Requirement] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = _strip_comment(raw_line)
        if not line:
            continue
        if line.startswith("-"):
            if not _is_allowed_option(line):
                raise ValueError(f"{path.name}: unsupported option '{line}'")
            continue
        parsed = _parse_requirement(line)
        if parsed is None:
            raise ValueError(f"{path.name}: cannot parse requirement '{line}'")
        if parsed[0] in requirements:
            raise ValueError(f"{path.name}: duplicate requirement for '{parsed[0]}'")
        requirements[parsed[0]] = parsed[1]
    return requirements


def parse_pyproject_dependencies(path: Path) -> dict[str, Requirement]:
    """Return ``{normalized_name: Requirement}`` for ``[project].dependencies``.

    ``[project.optional-dependencies]`` is deliberately excluded: developer
    tooling (ruff, black, bandit, pytest, ...) legitimately exists only there
    and is never bundled into the released application. A duplicate normalized
    name raises ``ValueError`` rather than silently overwriting an earlier pin.
    """
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    dependencies: dict[str, Requirement] = {}
    for entry in data.get("project", {}).get("dependencies", []):
        parsed = _parse_requirement(entry.strip())
        if parsed is None:
            raise ValueError(f"{path.name}: cannot parse dependency '{entry}'")
        if parsed[0] in dependencies:
            raise ValueError(f"{path.name}: duplicate dependency for '{parsed[0]}'")
        dependencies[parsed[0]] = parsed[1]
    return dependencies


def _compare_manifests(
    requirements: dict[str, Requirement], pyproject: dict[str, Requirement]
) -> list[str]:
    """Return one human-readable problem per disagreeing package."""
    problems: list[str] = []
    for name in sorted(requirements.keys() | pyproject.keys()):
        in_requirements = name in requirements
        in_pyproject = name in pyproject
        allowed = MANIFEST_ALLOWLIST.get(name)
        if in_requirements and in_pyproject:
            if allowed is not None:
                # Declaring a single-manifest package in both is the migration
                # the allowlist exists to catch (e.g. pyinstaller as runtime).
                problems.append(
                    f"{name}: allowlisted for {allowed[0]} only but declared in both"
                )
            elif requirements[name] != pyproject[name]:
                problems.append(
                    f"{name}: {REQUIREMENTS_FILE} has '{requirements[name]}' but "
                    f"{PYPROJECT_FILE} has '{pyproject[name]}'"
                )
            continue
        present_in = REQUIREMENTS_FILE if in_requirements else PYPROJECT_FILE
        if allowed is None:
            problems.append(f"{name}: declared only in {present_in}")
        elif allowed[0] != present_in:
            problems.append(
                f"{name}: allowlisted for {allowed[0]} but declared in {present_in}"
            )
    return problems


def check_manifest_drift(
    requirements_path: Path | None = None, pyproject_path: Path | None = None
) -> bool:
    """Fail when the runtime dependency manifests disagree."""
    requirements_path = requirements_path or REPO_ROOT / REQUIREMENTS_FILE
    pyproject_path = pyproject_path or REPO_ROOT / PYPROJECT_FILE

    print(
        f"\n📦 Python Manifest Agreement ({REQUIREMENTS_FILE} ↔ {PYPROJECT_FILE})"
    )
    try:
        requirements = parse_requirements_file(requirements_path)
        pyproject = parse_pyproject_dependencies(pyproject_path)
    except ValueError as error:
        print(f"❌ {error}")
        return False

    problems = _compare_manifests(requirements, pyproject)
    if problems:
        print(f"❌ {len(problems)} mismatch(es):")
        for problem in problems:
            print(f"   - {problem}")
        print(
            "\n   Fix by making the specifiers identical in both files, or add the"
            " package to MANIFEST_ALLOWLIST in scripts/check-dependencies.py with the"
            " expected file and a reason if it is intentionally single-manifest."
        )
        return False

    shared = len(requirements.keys() & pyproject.keys())
    print(f"✅ {shared} runtime dependencies agree across both manifests")
    return True


def _local_utc_offset() -> timedelta:
    """Return the process local timezone's offset (for year-1 edge cases)."""
    return datetime.now().astimezone().utcoffset() or timedelta(0)


def _local_to_utc(naive: datetime) -> datetime:
    """Convert a naive local datetime to UTC, tolerating year-1 boundaries."""
    try:
        return naive.astimezone(UTC)
    except (OverflowError, ValueError):
        # Python's naive astimezone overflows at year 1 on some platforms.
        try:
            return (naive - _local_utc_offset()).replace(tzinfo=UTC)
        except OverflowError:
            if naive.year <= 2:
                return datetime(1, 1, 1, tzinfo=UTC)
            return datetime(9999, 12, 31, 23, 59, 59, 999999, tzinfo=UTC)


def _expiry_instant(value: object) -> datetime | None:
    """Convert a TOML date/datetime to an aware UTC instant.

    Matches go-toml decoding into Go's ``time.Time``: dates and naive
    datetimes use the process local timezone; offset datetimes keep their
    instant (converted to UTC here).
    """
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return _local_to_utc(value)
        try:
            return value.astimezone(UTC)
        except (OverflowError, ValueError):
            if value.year <= 2:
                return datetime(1, 1, 1, tzinfo=UTC)
            return datetime(9999, 12, 31, 23, 59, 59, 999999, tzinfo=UTC)
    if isinstance(value, date):
        naive = datetime(value.year, value.month, value.day)  # noqa: DTZ001
        return _local_to_utc(naive)
    return None


def _is_go_zero_time(value: object) -> bool:
    """Return True for Go's zero ``time.Time`` (treated as unset by OSV).

    Checked before conversion: year-1 local dates can raise in ``astimezone``.
    """
    if isinstance(value, datetime):
        if value.tzinfo is None:
            naive_zero = datetime(1, 1, 1)  # noqa: DTZ001
            return value == naive_zero and _local_utc_offset() == timedelta(0)
        try:
            return value.astimezone(UTC) == datetime(1, 1, 1, tzinfo=UTC)
        except (OverflowError, ValueError):
            return False
    if isinstance(value, date):
        return value == date(1, 1, 1) and _local_utc_offset() == timedelta(0)
    return False


def _normalize_keys(
    mapping: dict[str, object], context: str
) -> tuple[dict[str, object], bool]:
    """Lowercase keys like OSV's TOML decoder and flag case collisions."""
    normalized: dict[str, object] = {}
    originals: dict[str, str] = {}
    has_collision = False
    for key, value in mapping.items():
        lowered = key.lower()
        if lowered in originals:
            print(
                f"⚠️  {context}: case-colliding keys "
                f"{originals[lowered]!r} and {key!r}; skipping",
                file=sys.stderr,
            )
            has_collision = True
            continue
        originals[lowered] = key
        normalized[lowered] = value
    return normalized, has_collision


def _read_suppressions(path: Path) -> list[dict[str, object]]:
    """Return case-normalized ``IgnoredVulns`` entries from an OSV config.

    Case-colliding key variants reject the whole config rather than picking an
    arbitrary precedence: OSV's BurntSushi/toml decoder does not guarantee
    which wins, and skipping a colliding first entry could let a later active
    duplicate bypass first-entry-wins semantics.
    """
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        print(f"⚠️  Could not read {path.name}: {error}", file=sys.stderr)
        return []
    normalized_data, root_collision = _normalize_keys(data, "osv-scanner.toml root")
    if root_collision:
        return []
    entries = normalized_data.get("ignoredvulns", [])
    if not isinstance(entries, list):
        return []
    result: list[dict[str, object]] = []
    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            continue
        normalized_entry, entry_collision = _normalize_keys(
            entry, f"IgnoredVulns entry #{index}"
        )
        if entry_collision:
            return []
        result.append(normalized_entry)
    return result


def _valid_entry_id(entry: dict[str, object]) -> str | None:
    """Return a shell-safe advisory ID or warn and return None."""
    entry_id = entry.get("id")
    if isinstance(entry_id, str) and _ADVISORY_ID_RE.fullmatch(entry_id):
        return entry_id
    if entry_id:
        print(
            f"⚠️  Skipping OSV suppression with invalid id: {entry_id!r}",
            file=sys.stderr,
        )
    return None


def _expiry_value(entry: dict[str, object]) -> object | None:
    """Pick the OSV-effective expiry: effectiveUntil, else legacy ignoreUntil."""
    effective_until = entry.get("effectiveuntil")
    ignore_until = entry.get("ignoreuntil")
    if effective_until is not None and not _is_go_zero_time(effective_until):
        return effective_until
    if ignore_until is not None and not _is_go_zero_time(ignore_until):
        return ignore_until
    return None


def _entry_is_active(
    entry_id: str, entry: dict[str, object], current_time: datetime
) -> bool:
    """Return True while the entry is in effect (or has no expiry)."""
    expiry_value = _expiry_value(entry)
    if expiry_value is None:
        return True
    expiry = _expiry_instant(expiry_value)
    if expiry is None:
        print(
            f"⚠️  {entry_id} has invalid expiry {expiry_value!r}; skipping",
            file=sys.stderr,
        )
        return False
    if expiry <= current_time:
        print(
            f"⚠️  {entry_id} suppression expired "
            f"({expiry.isoformat()}); pip-audit will report it",
            file=sys.stderr,
        )
        return False
    return True


def active_pip_audit_ignores(
    suppressions_path: Path | None = None, now: datetime | None = None
) -> list[str]:
    """Return pip-audit args for unexpired root OSV suppressions.

    Mirrors OSV-Scanner's ignore semantics: only the first entry for a given
    advisory ID counts, ``effectiveUntil`` takes precedence over the
    deprecated ``ignoreUntil`` (Go zero times count as unset), expiry is an
    instant comparison (active only while strictly after now), and a missing
    expiry is non-expiring. Each entry's advisory ID is forwarded directly
    (pip-audit accepts OSV/GHSA aliases), so pip-audit ignores expire and
    disappear with the OSV entry.
    """
    path = suppressions_path or REPO_ROOT / OSV_SUPPRESSIONS_FILE
    current_time = (now or datetime.now(UTC)).astimezone(UTC)
    args: list[str] = []
    seen_ids: set[str] = set()
    for entry in _read_suppressions(path):
        entry_id = _valid_entry_id(entry)
        if entry_id is None:
            continue
        if entry_id in seen_ids:
            # OSV-Scanner only honors the first ignore entry for a given ID.
            continue
        seen_ids.add(entry_id)
        if _entry_is_active(entry_id, entry, current_time):
            args.extend(["--ignore-vuln", entry_id])
    return args


def check_python_security():
    """Check Python dependencies for known vulnerabilities."""
    print("\n📦 Python Security Check (pip-audit)")
    # Time-boxed pip-audit ignores are derived from the root osv-scanner.toml
    # entries' IDs and expiry timestamps, so build.yml and this script match
    # OSV-Scanner's expiry semantics.
    command = ["pip-audit", "--requirement=requirements.txt", "--desc"]
    command.extend(active_pip_audit_ignores())
    return run_command(command, description="Scanning Python dependencies for CVEs")


def check_python_outdated():
    """Check for outdated Python packages."""
    print("\n📦 Python Outdated Packages (pip-review)")
    success = run_command(
        "pip-review --local", description="Checking for outdated Python packages"
    )
    if not success:
        print("\n💡 To update packages, run: pip-review --local --auto")
    return success


def check_node_security():
    """Check Node.js dependencies for known vulnerabilities."""
    backend_dir = Path("src/backend")
    if not backend_dir.exists():
        print("⚠️  Backend directory not found, skipping Node.js checks")
        return True

    print("\n📦 Node.js Security Check (npm audit)")
    return run_command(
        "npm audit",
        cwd=str(backend_dir),
        description="Scanning Node.js dependencies for CVEs",
    )


def check_node_outdated():
    """Check for outdated Node.js packages."""
    backend_dir = Path("src/backend")
    if not backend_dir.exists():
        print("⚠️  Backend directory not found, skipping Node.js checks")
        return True

    print("\n📦 Node.js Outdated Packages (npm outdated)")
    return run_command(
        "npm outdated",
        cwd=str(backend_dir),
        description="Checking for outdated Node.js packages",
    )


def _selected_checks(args: argparse.Namespace) -> list[tuple[str, bool]]:
    """Run the checks selected by the CLI mode flags."""
    explicit_mode = args.manifests or args.security or args.outdated
    results: list[tuple[str, bool]] = []
    if args.manifests or not explicit_mode:
        results.append(("Manifest drift", check_manifest_drift()))
    if args.security or not explicit_mode:
        results.append(("Python Security", check_python_security()))
        results.append(("Node.js Security", check_node_security()))
    if args.outdated or not explicit_mode:
        results.append(("Python Outdated", check_python_outdated()))
        results.append(("Node.js Outdated", check_node_outdated()))
    return results


def _print_summary(results: list[tuple[str, bool]]) -> bool:
    """Print the check summary and return whether every check passed."""
    print("\n" + "=" * 60)
    print("📋 SUMMARY")
    print("=" * 60)

    all_passed = True
    for name, passed in results:
        status = "✅ PASS" if passed else "❌ FAIL"
        print(f"  {status} - {name}")
        if not passed:
            all_passed = False

    print("\n💡 Tips:")
    print("  - Security issues should be fixed immediately")
    print("  - Outdated packages: review changelogs before updating")
    print("  - Use: pip-review --local --auto  (to auto-update Python)")
    print("  - Use: npm update  (to update Node.js packages)")
    print("  - Use: ncu -u && npm install  (for major Node.js updates)")
    return all_passed


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Check dependencies for manifest drift, security issues and updates"
    )
    parser.add_argument(
        "--manifests",
        action="store_true",
        help="Check only that requirements.txt and pyproject.toml agree",
    )
    parser.add_argument(
        "--security",
        action="store_true",
        help="Check only for security vulnerabilities",
    )
    parser.add_argument(
        "--outdated", action="store_true", help="Check only for outdated packages"
    )
    parser.add_argument(
        "--pip-audit-ignore-args",
        action="store_true",
        help="Print active pip-audit --ignore-vuln arguments and exit",
    )
    parser.add_argument(
        "--ci", action="store_true", help="CI mode - fail on any finding (exit code 1)"
    )

    args = parser.parse_args()

    if args.pip_audit_ignore_args:
        print(" ".join(active_pip_audit_ignores()))
        return 0

    all_passed = _print_summary(_selected_checks(args))
    # `--manifests` is a correctness gate: drift is always a bug, so it exits
    # non-zero whenever it was explicitly requested, with or without --ci.
    # Other modes stay informational locally and only gate under --ci.
    if not all_passed and (args.ci or args.manifests):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
