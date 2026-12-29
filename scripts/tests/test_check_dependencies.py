"""Tests for scripts/check-dependencies.py."""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "check_dependencies", SCRIPTS_DIR / "check-dependencies.py"
)
assert _spec is not None
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _run_main(*argv: str, all_pass: bool = True) -> int:
    """Call main() with all check functions mocked and sys.argv controlled."""
    check_mocks = {
        "check_manifest_drift": mock.Mock(return_value=all_pass),
        "check_python_security": mock.Mock(return_value=all_pass),
        "check_python_outdated": mock.Mock(return_value=all_pass),
        "check_node_security": mock.Mock(return_value=all_pass),
        "check_node_outdated": mock.Mock(return_value=all_pass),
    }
    with mock.patch.multiple(_mod, **check_mocks):
        with mock.patch("sys.argv", ["check-dependencies.py", *argv]):
            return _mod.main()


# ---------------------------------------------------------------------------
# main() return value
# ---------------------------------------------------------------------------


class TestMainReturnValue:
    def test_returns_zero_when_all_checks_pass(self) -> None:
        assert _run_main(all_pass=True) == 0

    def test_returns_zero_even_when_checks_fail(self) -> None:
        # Non-CI mode must always return 0; exit code is informational only.
        assert _run_main(all_pass=False) == 0

    def test_ci_mode_returns_zero_when_all_pass(self) -> None:
        assert _run_main("--ci", all_pass=True) == 0

    def test_ci_mode_returns_one_when_checks_fail(self) -> None:
        assert _run_main("--ci", all_pass=False) == 1


# ---------------------------------------------------------------------------
# --security / --outdated flag routing
# ---------------------------------------------------------------------------


class TestFlagRouting:
    def test_security_flag_skips_outdated_checks(self) -> None:
        outdated_mock = mock.Mock(return_value=True)
        with mock.patch.multiple(
            _mod,
            check_python_security=mock.Mock(return_value=True),
            check_node_security=mock.Mock(return_value=True),
            check_python_outdated=outdated_mock,
            check_node_outdated=outdated_mock,
        ):
            with mock.patch("sys.argv", ["check-dependencies.py", "--security"]):
                _mod.main()
        outdated_mock.assert_not_called()

    def test_outdated_flag_skips_security_checks(self) -> None:
        security_mock = mock.Mock(return_value=True)
        with mock.patch.multiple(
            _mod,
            check_python_security=security_mock,
            check_node_security=security_mock,
            check_python_outdated=mock.Mock(return_value=True),
            check_node_outdated=mock.Mock(return_value=True),
        ):
            with mock.patch("sys.argv", ["check-dependencies.py", "--outdated"]):
                _mod.main()
        security_mock.assert_not_called()

    def test_no_flags_runs_all_five_checks(self) -> None:
        check_mocks = {
            k: mock.Mock(return_value=True)
            for k in [
                "check_manifest_drift",
                "check_python_security",
                "check_python_outdated",
                "check_node_security",
                "check_node_outdated",
            ]
        }
        with mock.patch.multiple(_mod, **check_mocks):
            with mock.patch("sys.argv", ["check-dependencies.py"]):
                _mod.main()
        for m in check_mocks.values():
            m.assert_called_once()


# ---------------------------------------------------------------------------
# run_command
# ---------------------------------------------------------------------------


class TestRunCommand:
    def test_returns_true_on_zero_exit(self) -> None:
        with mock.patch("subprocess.run", return_value=mock.Mock(returncode=0)):
            assert _mod.run_command(["echo", "hi"]) is True

    def test_returns_false_on_nonzero_exit(self) -> None:
        with mock.patch("subprocess.run", return_value=mock.Mock(returncode=1)):
            assert _mod.run_command(["false"]) is False

    def test_returns_false_when_command_not_found(self) -> None:
        with mock.patch("subprocess.run", side_effect=FileNotFoundError):
            assert _mod.run_command(["nonexistent-tool"]) is False

    def test_splits_string_command_before_passing_to_subprocess(self) -> None:
        with mock.patch(
            "subprocess.run", return_value=mock.Mock(returncode=0)
        ) as run_mock:
            _mod.run_command("echo hello world")
        passed_cmd = run_mock.call_args[0][0]
        assert passed_cmd == ["echo", "hello", "world"]


class TestActivePipAuditIgnores:
    def _write(self, tmp_path: Path, body: str) -> Path:
        path = tmp_path / "osv-scanner.toml"
        path.write_text(body, encoding="utf-8")
        return path

    @staticmethod
    def _suppression(
        vuln_id: str,
        expiry: str | None = "2027-01-27",
        field: str = "effectiveUntil",
    ) -> str:
        entry = f'[[IgnoredVulns]]\nid = "{vuln_id}"\nreason = "test"\n'
        if expiry is not None:
            entry += f"{field} = {expiry}\n"
        return entry

    def _active(self, path: Path, now: datetime) -> list[str]:
        return _mod.active_pip_audit_ignores(path, now=now)

    def test_unexpired_suppression_returns_pip_audit_flag(self, tmp_path: Path) -> None:
        path = self._write(tmp_path, self._suppression("GHSA-rr9w-vmjp-9cg9"))
        boundary = datetime(2027, 1, 27).astimezone(UTC)
        assert self._active(path, boundary - timedelta(seconds=1)) == [
            "--ignore-vuln",
            "GHSA-rr9w-vmjp-9cg9",
        ]
        # OSV's effectiveUntil.After(now) means the boundary instant is expired.
        assert self._active(path, boundary) == []

    def test_legacy_ignore_until_still_supported(self, tmp_path: Path) -> None:
        path = self._write(
            tmp_path,
            self._suppression("GHSA-rr9w-vmjp-9cg9", field="ignoreUntil"),
        )
        boundary = datetime(2027, 1, 27).astimezone(UTC)
        assert self._active(path, boundary - timedelta(seconds=1)) == [
            "--ignore-vuln",
            "GHSA-rr9w-vmjp-9cg9",
        ]
        assert self._active(path, boundary) == []

    def test_effective_until_takes_precedence_over_ignore_until(
        self, tmp_path: Path
    ) -> None:
        active_effective = self._write(
            tmp_path,
            '[[IgnoredVulns]]\nid = "GHSA-rr9w-vmjp-9cg9"\nreason = "test"\n'
            "effectiveUntil = 2099-01-01\nignoreUntil = 2000-01-01\n",
        )
        assert self._active(active_effective, datetime(2027, 1, 1, tzinfo=UTC))
        expired_effective = self._write(
            tmp_path,
            '[[IgnoredVulns]]\nid = "GHSA-rr9w-vmjp-9cg9"\nreason = "test"\n'
            "effectiveUntil = 2000-01-01\nignoreUntil = 2099-01-01\n",
        )
        assert self._active(expired_effective, datetime(2027, 1, 1, tzinfo=UTC)) == []

    def test_go_zero_effective_until_falls_back_to_ignore_until(
        self, tmp_path: Path
    ) -> None:
        path = self._write(
            tmp_path,
            '[[IgnoredVulns]]\nid = "GHSA-rr9w-vmjp-9cg9"\nreason = "test"\n'
            "effectiveUntil = 0001-01-01T00:00:00Z\nignoreUntil = 2099-01-01\n",
        )
        assert self._active(path, datetime(2027, 1, 1, tzinfo=UTC)) == [
            "--ignore-vuln",
            "GHSA-rr9w-vmjp-9cg9",
        ]
        zero_only = self._write(
            tmp_path,
            '[[IgnoredVulns]]\nid = "GHSA-rr9w-vmjp-9cg9"\nreason = "test"\n'
            "effectiveUntil = 0001-01-01T00:00:00Z\n",
        )
        assert self._active(zero_only, datetime(2099, 1, 1, tzinfo=UTC)) == [
            "--ignore-vuln",
            "GHSA-rr9w-vmjp-9cg9",
        ]

    def test_zero_date_under_utc_falls_back_and_does_not_crash(
        self, tmp_path: Path
    ) -> None:
        path = self._write(
            tmp_path,
            '[[IgnoredVulns]]\nid = "GHSA-rr9w-vmjp-9cg9"\nreason = "test"\n'
            "effectiveUntil = 0001-01-01\nignoreUntil = 2099-01-01\n",
        )
        with mock.patch.object(_mod, "_local_utc_offset", return_value=timedelta(0)):
            assert self._active(path, datetime(2027, 1, 1, tzinfo=UTC)) == [
                "--ignore-vuln",
                "GHSA-rr9w-vmjp-9cg9",
            ]
            zero_only = self._write(
                tmp_path,
                '[[IgnoredVulns]]\nid = "GHSA-rr9w-vmjp-9cg9"\nreason = "test"\n'
                "effectiveUntil = 0001-01-01\n",
            )
            assert self._active(zero_only, datetime(2099, 1, 1, tzinfo=UTC)) == [
                "--ignore-vuln",
                "GHSA-rr9w-vmjp-9cg9",
            ]

    def test_zero_date_in_non_utc_zone_is_expired_not_a_crash(
        self, tmp_path: Path
    ) -> None:
        path = self._write(
            tmp_path,
            '[[IgnoredVulns]]\nid = "GHSA-rr9w-vmjp-9cg9"\nreason = "test"\n'
            "effectiveUntil = 0001-01-01T00:00:00\nignoreUntil = 2099-01-01\n",
        )
        with mock.patch.object(
            _mod, "_local_utc_offset", return_value=timedelta(hours=-5)
        ):
            assert self._active(path, datetime(2027, 1, 1, tzinfo=UTC)) == []

    def test_case_insensitive_keys_match_osv_decoder(self, tmp_path: Path) -> None:
        future = self._write(
            tmp_path,
            '[[ignoredvulns]]\nID = "GHSA-rr9w-vmjp-9cg9"\nreason = "test"\n'
            "EffectiveUntil = 2099-01-01\n",
        )
        assert self._active(future, datetime(2027, 1, 1, tzinfo=UTC)) == [
            "--ignore-vuln",
            "GHSA-rr9w-vmjp-9cg9",
        ]
        expired = self._write(
            tmp_path,
            '[[ignoredvulns]]\nID = "GHSA-rr9w-vmjp-9cg9"\nreason = "test"\n'
            "EffectiveUntil = 2000-01-01\n",
        )
        assert self._active(expired, datetime(2027, 1, 1, tzinfo=UTC)) == []

    def test_case_colliding_entry_keys_reject_config(self, tmp_path: Path) -> None:
        colliding = self._write(
            tmp_path,
            '[[IgnoredVulns]]\nid = "GHSA-rr9w-vmjp-9cg9"\nreason = "test"\n'
            "effectiveUntil = 2099-01-01\nEffectiveUntil = 2099-01-01\n",
        )
        assert self._active(colliding, datetime(2027, 1, 1, tzinfo=UTC)) == []

        id_collision = self._write(
            tmp_path,
            '[[IgnoredVulns]]\nID = "GHSA-rr9w-vmjp-9cg9"\nid = "GHSA-rr9w-vmjp-9cg9"\n'
            "reason = \"test\"\neffectiveUntil = 2099-01-01\n",
        )
        assert self._active(id_collision, datetime(2027, 1, 1, tzinfo=UTC)) == []

    def test_colliding_first_entry_cannot_fall_through_to_active_duplicate(
        self, tmp_path: Path
    ) -> None:
        path = self._write(
            tmp_path,
            '[[IgnoredVulns]]\nid = "GHSA-rr9w-vmjp-9cg9"\nreason = "test"\n'
            "effectiveUntil = 2000-01-01\nEffectiveUntil = 2000-01-01\n"
            '[[IgnoredVulns]]\nid = "GHSA-rr9w-vmjp-9cg9"\nreason = "test"\n'
            "effectiveUntil = 2099-01-01\n",
        )
        assert self._active(path, datetime(2027, 1, 1, tzinfo=UTC)) == []

    def test_case_colliding_root_tables_reject_config(self, tmp_path: Path) -> None:
        colliding = self._write(
            tmp_path,
            '[[IgnoredVulns]]\nid = "GHSA-rr9w-vmjp-9cg9"\nreason = "test"\n'
            "effectiveUntil = 2099-01-01\n"
            '[[ignoredvulns]]\nid = "GHSA-other-0000-0000"\nreason = "test"\n'
            "effectiveUntil = 2099-01-01\n",
        )
        assert self._active(colliding, datetime(2027, 1, 1, tzinfo=UTC)) == []

    def test_any_suppression_id_is_forwarded_directly(self, tmp_path: Path) -> None:
        path = self._write(tmp_path, self._suppression("GHSA-other-0000-0000"))
        assert self._active(path, datetime(2027, 1, 1, tzinfo=UTC)) == [
            "--ignore-vuln",
            "GHSA-other-0000-0000",
        ]

    def test_datetime_expiry_compares_instants(self, tmp_path: Path) -> None:
        path = self._write(
            tmp_path,
            self._suppression("GHSA-rr9w-vmjp-9cg9", "2027-01-27T12:30:00-05:00"),
        )
        boundary = datetime(2027, 1, 27, 17, 30, tzinfo=UTC)
        assert self._active(path, boundary - timedelta(seconds=1)) == [
            "--ignore-vuln",
            "GHSA-rr9w-vmjp-9cg9",
        ]
        assert self._active(path, boundary) == []

    def test_local_datetime_expiry_uses_process_timezone(self, tmp_path: Path) -> None:
        path = self._write(
            tmp_path,
            self._suppression("GHSA-rr9w-vmjp-9cg9", "2027-01-27T12:30:00"),
        )
        boundary = datetime(2027, 1, 27, 12, 30).astimezone(UTC)
        assert self._active(path, boundary - timedelta(seconds=1)) == [
            "--ignore-vuln",
            "GHSA-rr9w-vmjp-9cg9",
        ]
        assert self._active(path, boundary) == []

    def test_missing_expiry_is_non_expiring_like_osv(self, tmp_path: Path) -> None:
        path = self._write(
            tmp_path, self._suppression("GHSA-rr9w-vmjp-9cg9", expiry=None)
        )
        assert self._active(path, datetime(2099, 1, 1, tzinfo=UTC)) == [
            "--ignore-vuln",
            "GHSA-rr9w-vmjp-9cg9",
        ]

    def test_duplicate_ids_follow_first_entry_wins(self, tmp_path: Path) -> None:
        path = self._write(
            tmp_path,
            self._suppression("GHSA-rr9w-vmjp-9cg9", "2000-01-01")
            + self._suppression("GHSA-rr9w-vmjp-9cg9", "2099-01-01"),
        )
        assert self._active(path, datetime(2027, 1, 1, tzinfo=UTC)) == []

        reverse = self._write(
            tmp_path,
            self._suppression("GHSA-rr9w-vmjp-9cg9", "2099-01-01")
            + self._suppression("GHSA-rr9w-vmjp-9cg9", "2000-01-01"),
        )
        assert self._active(reverse, datetime(2027, 1, 1, tzinfo=UTC)) == [
            "--ignore-vuln",
            "GHSA-rr9w-vmjp-9cg9",
        ]

    def test_entries_without_id_or_invalid_id_are_skipped(self, tmp_path: Path) -> None:
        path = self._write(
            tmp_path,
            '[[IgnoredVulns]]\nreason = "no id"\neffectiveUntil = 2099-01-01\n'
            '[[IgnoredVulns]]\nid = "GHSA-ok --output /tmp/x"\nreason = "bad"\n'
            "effectiveUntil = 2099-01-01\n",
        )
        assert self._active(path, datetime(2027, 1, 1, tzinfo=UTC)) == []

    def test_invalid_expiry_is_skipped(self, tmp_path: Path) -> None:
        path = self._write(
            tmp_path, self._suppression("GHSA-rr9w-vmjp-9cg9", '"not-a-date"')
        )
        assert self._active(path, datetime(2027, 1, 1, tzinfo=UTC)) == []

    def test_missing_file_returns_no_flag(self, tmp_path: Path) -> None:
        assert (
            self._active(
                tmp_path / "missing.toml", datetime(2027, 1, 1, tzinfo=UTC)
            )
            == []
        )

    def test_check_python_security_passes_active_ignores(self) -> None:
        with (
            mock.patch.object(
                _mod,
                "active_pip_audit_ignores",
                return_value=["--ignore-vuln", "GHSA-rr9w-vmjp-9cg9"],
            ),
            mock.patch.object(_mod, "run_command", return_value=True) as run_mock,
        ):
            assert _mod.check_python_security() is True
        command = run_mock.call_args[0][0]
        assert command == [
            "pip-audit",
            "--requirement=requirements.txt",
            "--desc",
            "--ignore-vuln",
            "GHSA-rr9w-vmjp-9cg9",
        ]

    def test_pip_audit_ignore_args_cli_prints_active_flags(self, capsys) -> None:
        with (
            mock.patch.object(
                _mod,
                "active_pip_audit_ignores",
                return_value=["--ignore-vuln", "GHSA-rr9w-vmjp-9cg9"],
            ),
            mock.patch(
                "sys.argv", ["check-dependencies.py", "--pip-audit-ignore-args"]
            ),
        ):
            assert _mod.main() == 0
        assert capsys.readouterr().out == "--ignore-vuln GHSA-rr9w-vmjp-9cg9\n"


# ---------------------------------------------------------------------------
# Manifest parsing (requirements.txt ↔ pyproject.toml)
# ---------------------------------------------------------------------------


class TestParseRequirementsFile:
    def test_parses_names_specifiers_and_extras(self, tmp_path: Path) -> None:
        req = tmp_path / "requirements.txt"
        req.write_text(
            "kivy==2.3.1\n"
            "bandit[toml]>=1.7.8\n"
            "urllib3==2.8.0  # inline comment\n"
        )
        parsed = _mod.parse_requirements_file(req)
        assert parsed == {
            "kivy": _mod.Requirement((), "==2.3.1"),
            "bandit": _mod.Requirement(("toml",), ">=1.7.8"),
            "urllib3": _mod.Requirement((), "==2.8.0"),
        }

    def test_skips_comments_blank_lines_and_index_options(self, tmp_path: Path) -> None:
        req = tmp_path / "requirements.txt"
        req.write_text(
            "# a comment\n\n--index-url https://example.invalid\n"
            "--extra-index-url=https://example.invalid\n"
            "--trusted-host example.invalid\n"
            "-i https://example.invalid/simple\n"
            "-ihttps://example.invalid/glued\n"
            "--index-url https://a.example.invalid"
            " --extra-index-url=https://b.example.invalid"
            " --trusted-host c.example.invalid\n"
            "pillow==13.0.0\n"
        )
        assert _mod.parse_requirements_file(req) == {
            "pillow": _mod.Requirement((), "==13.0.0")
        }

    @pytest.mark.parametrize(
        "line",
        [
            "-r other.txt",
            "-rother.txt",
            "--requirement=other.txt",
            "-c constraints.txt",
            "--constraint constraints.txt",
            "-e .",
            "--editable git+https://example.invalid/widget.git#egg=widget",
            "--pre",
            "--find-links https://example.invalid",
            "-f https://example.invalid",
            "--prefer-binary",
            "--no-cache-dir",
            "--index-url https://example.invalid -r other.txt",
            "--index-url=https://example.invalid --pre",
            "--trusted-host example.invalid --find-links https://example.invalid",
            "-ihttps://example.invalid -r other.txt",
        ],
    )
    def test_rejects_options_that_hide_dependencies(
        self, tmp_path: Path, line: str
    ) -> None:
        # Any unlisted option could change resolution or pull in packages
        # outside the drift comparison, so it is rejected rather than skipped.
        req = tmp_path / "requirements.txt"
        req.write_text(f"pillow==13.0.0\n{line}\n")
        with pytest.raises(ValueError, match="unsupported option"):
            _mod.parse_requirements_file(req)

    def test_rejects_duplicate_normalized_names(self, tmp_path: Path) -> None:
        req = tmp_path / "requirements.txt"
        req.write_text("pillow==12.3.0\nPillow==13.0.0\n")
        with pytest.raises(ValueError, match="duplicate"):
            _mod.parse_requirements_file(req)

    def test_rejects_unnamed_requirement(self, tmp_path: Path) -> None:
        req = tmp_path / "requirements.txt"
        req.write_text("./vendor/widget-1.0.whl\n")
        with pytest.raises(ValueError, match="cannot parse requirement"):
            _mod.parse_requirements_file(req)

    @pytest.mark.parametrize("line", ["widget[toml", "widget[a,b", "widget["])
    def test_rejects_unclosed_extras(self, tmp_path: Path, line: str) -> None:
        """Unclosed extras must fail, not be folded into the specifier.

        The earlier regex implementation parsed ``widget[toml`` as a name plus
        the spec ``'[toml'``, which let a malformed line into the comparison.
        The linear splitter rejects it; this pins that behaviour.
        """
        req = tmp_path / "requirements.txt"
        req.write_text(f"{line}\n")
        with pytest.raises(ValueError, match="cannot parse requirement"):
            _mod.parse_requirements_file(req)

    def test_normalizes_separators_and_case(self, tmp_path: Path) -> None:
        req = tmp_path / "requirements.txt"
        req.write_text("Kivy_Deps.SDL2==0.8.0\n")
        assert _mod.parse_requirements_file(req) == {
            "kivy-deps-sdl2": _mod.Requirement((), "==0.8.0")
        }


class TestParsePyprojectDependencies:
    def test_reads_runtime_dependencies_only(self, tmp_path: Path) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(
            '[project]\n'
            'dependencies = ["kivy==2.3.1", "urllib3==2.8.0"]\n'
            '[project.optional-dependencies]\n'
            'development = ["black", "ruff==0.15.20"]\n'
        )
        assert _mod.parse_pyproject_dependencies(pyproject) == {
            "kivy": _mod.Requirement((), "==2.3.1"),
            "urllib3": _mod.Requirement((), "==2.8.0"),
        }

    def test_missing_dependencies_key_is_empty(self, tmp_path: Path) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text('[project]\nname = "spotibye"\n')
        assert _mod.parse_pyproject_dependencies(pyproject) == {}

    def test_rejects_duplicate_normalized_dependencies(self, tmp_path: Path) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text(
            '[project]\ndependencies = ["pillow==12.3.0", "Pillow==13.0.0"]\n'
        )
        with pytest.raises(ValueError, match="duplicate"):
            _mod.parse_pyproject_dependencies(pyproject)

    def test_rejects_unparseable_dependency(self, tmp_path: Path) -> None:
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text('[project]\ndependencies = ["./vendor/widget-1.0.whl"]\n')
        with pytest.raises(ValueError, match="cannot parse dependency"):
            _mod.parse_pyproject_dependencies(pyproject)


class TestManifestDrift:
    def _write(
        self, tmp_path: Path, requirements: str, pyproject_deps: str
    ) -> tuple[Path, Path]:
        req = tmp_path / "requirements.txt"
        pyproject = tmp_path / "pyproject.toml"
        req.write_text(requirements)
        pyproject.write_text(f"[project]\ndependencies = {pyproject_deps}\n")
        return req, pyproject

    def test_agreeing_manifests_pass(self, tmp_path: Path) -> None:
        req, pyproject = self._write(
            tmp_path,
            "pillow==13.0.0\nurllib3==2.8.0\n",
            '["pillow==13.0.0", "urllib3==2.8.0"]',
        )
        assert _mod.check_manifest_drift(req, pyproject) is True

    def test_specifier_mismatch_fails(self, tmp_path: Path) -> None:
        req, pyproject = self._write(
            tmp_path, "pillow==13.0.0\n", '["pillow>=13.0.0"]'
        )
        assert _mod.check_manifest_drift(req, pyproject) is False

    def test_package_declared_only_in_pyproject_fails(self, tmp_path: Path) -> None:
        req, pyproject = self._write(
            tmp_path, "pillow==13.0.0\n", '["pillow==13.0.0", "spotipy>=2.25.2"]'
        )
        assert _mod.check_manifest_drift(req, pyproject) is False

    def test_package_declared_only_in_requirements_fails(self, tmp_path: Path) -> None:
        req, pyproject = self._write(
            tmp_path, "pillow==13.0.0\ncharset-normalizer==3.4.0\n", '["pillow==13.0.0"]'
        )
        assert _mod.check_manifest_drift(req, pyproject) is False

    def test_allowlisted_single_manifest_package_passes(self, tmp_path: Path) -> None:
        # pyinstaller is intentionally build-only, pinned in requirements.txt.
        req, pyproject = self._write(
            tmp_path, "pillow==13.0.0\npyinstaller==6.22.3\n", '["pillow==13.0.0"]'
        )
        assert _mod.check_manifest_drift(req, pyproject) is True

    def test_name_differences_are_normalized(self, tmp_path: Path) -> None:
        req, pyproject = self._write(
            tmp_path, "Kivy_Deps.SDL2==0.8.0\n", '["kivy-deps-sdl2==0.8.0"]'
        )
        assert _mod.check_manifest_drift(req, pyproject) is True

    def test_extras_differences_fail(self, tmp_path: Path) -> None:
        # Extras change what actually gets installed, so they must match.
        req, pyproject = self._write(
            tmp_path, "requests[security]==2.34.2\n", '["requests==2.34.2"]'
        )
        assert _mod.check_manifest_drift(req, pyproject) is False

    def test_extras_order_does_not_matter(self, tmp_path: Path) -> None:
        req, pyproject = self._write(
            tmp_path, "requests[security,socks]==2.34.2\n", '["requests[socks,security]==2.34.2"]'
        )
        assert _mod.check_manifest_drift(req, pyproject) is True

    def test_allowlisted_package_in_wrong_manifest_fails(self, tmp_path: Path) -> None:
        # pyinstaller is allowlisted for requirements.txt only; in pyproject it
        # is real drift, not a permitted difference.
        req, pyproject = self._write(
            tmp_path, "pillow==13.0.0\n", '["pillow==13.0.0", "pyinstaller==6.22.3"]'
        )
        assert _mod.check_manifest_drift(req, pyproject) is False

    def test_allowlisted_package_in_both_manifests_fails(self, tmp_path: Path) -> None:
        # Identical pins in both still mean pyinstaller became a runtime
        # dependency, which is exactly the migration the allowlist forbids.
        req, pyproject = self._write(
            tmp_path,
            "pillow==13.0.0\npyinstaller==6.22.3\n",
            '["pillow==13.0.0", "pyinstaller==6.22.3"]',
        )
        assert _mod.check_manifest_drift(req, pyproject) is False

    def test_hidden_include_fails_instead_of_passing(self, tmp_path: Path) -> None:
        req, pyproject = self._write(
            tmp_path, "pillow==13.0.0\n-r extra.txt\n", '["pillow==13.0.0"]'
        )
        assert _mod.check_manifest_drift(req, pyproject) is False

    def test_url_fragment_is_not_treated_as_a_comment(self, tmp_path: Path) -> None:
        req, pyproject = self._write(
            tmp_path,
            "widget @ https://example.invalid/widget-1.0.whl#sha256=abc\n",
            '["widget @ https://example.invalid/widget-1.0.whl#sha256=abc"]',
        )
        assert _mod.check_manifest_drift(req, pyproject) is True


class TestManifestsFlag:
    def test_manifests_flag_skips_other_checks(self) -> None:
        other = mock.Mock(return_value=True)
        drift = mock.Mock(return_value=True)
        with mock.patch.multiple(
            _mod,
            check_manifest_drift=drift,
            check_python_security=other,
            check_python_outdated=other,
            check_node_security=other,
            check_node_outdated=other,
        ):
            with mock.patch("sys.argv", ["check-dependencies.py", "--manifests"]):
                _mod.main()
        drift.assert_called_once()
        other.assert_not_called()

    def test_ci_mode_returns_one_on_drift(self) -> None:
        with mock.patch.multiple(
            _mod,
            check_manifest_drift=mock.Mock(return_value=False),
            check_python_security=mock.Mock(return_value=True),
            check_python_outdated=mock.Mock(return_value=True),
            check_node_security=mock.Mock(return_value=True),
            check_node_outdated=mock.Mock(return_value=True),
        ):
            with mock.patch(
                "sys.argv", ["check-dependencies.py", "--manifests", "--ci"]
            ):
                assert _mod.main() == 1

    def test_manifests_returns_one_on_drift_without_ci(self) -> None:
        """Regression: the wired callers pass no --ci, so drift must still gate."""
        with mock.patch.multiple(
            _mod,
            check_manifest_drift=mock.Mock(return_value=False),
            check_python_security=mock.Mock(return_value=True),
            check_python_outdated=mock.Mock(return_value=True),
            check_node_security=mock.Mock(return_value=True),
            check_node_outdated=mock.Mock(return_value=True),
        ):
            with mock.patch("sys.argv", ["check-dependencies.py", "--manifests"]):
                assert _mod.main() == 1

    def test_manifests_returns_zero_when_manifests_agree(self) -> None:
        with mock.patch.multiple(
            _mod,
            check_manifest_drift=mock.Mock(return_value=True),
            check_python_security=mock.Mock(return_value=True),
            check_python_outdated=mock.Mock(return_value=True),
            check_node_security=mock.Mock(return_value=True),
            check_node_outdated=mock.Mock(return_value=True),
        ):
            with mock.patch("sys.argv", ["check-dependencies.py", "--manifests"]):
                assert _mod.main() == 0


class TestRepoManifestsAgree:
    def test_real_repository_manifests_agree(self) -> None:
        """Guard the actual files, not just synthetic fixtures."""
        assert _mod.check_manifest_drift() is True

    def test_advisory_packages_stay_exactly_pinned(self) -> None:
        """Pillow and urllib3 carried PR #64's advisories.

        A floor makes them unscannable by OSV-Scanner and invisible to the
        GitHub dependency graph, so both manifests must pin them exactly.
        """
        requirements = _mod.parse_requirements_file(
            _mod.REPO_ROOT / "requirements.txt"
        )
        pyproject = _mod.parse_pyproject_dependencies(
            _mod.REPO_ROOT / "pyproject.toml"
        )
        for manifest_name, parsed in (
            ("requirements.txt", requirements),
            ("pyproject.toml", pyproject),
        ):
            for package in ("pillow", "urllib3"):
                assert package in parsed, f"{package} missing from {manifest_name}"
                assert parsed[package].spec.startswith("=="), (
                    f"{package} must be exactly pinned in {manifest_name}, "
                    f"found '{parsed[package].spec}'"
                )
