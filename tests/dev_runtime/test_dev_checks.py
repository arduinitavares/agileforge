"""Tests for the ordered repository quality gate."""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404
import sys
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import pytest

from cli.dev_checks import (
    MAX_SUMMARY_CHARACTERS,
    CheckCommandResult,
    SubprocessCheckRunner,
    run_repository_checks,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

_real_capture = pytest.mark.skipif(
    sys.platform != "linux",
    reason="the Linux check runner selects on subprocess pipes",
)


_EXPECTED_COMMANDS = (
    ("uv", "lock", "--check"),
    ("pyrepo-check", "--python", "3.13.15", "--all"),
    (
        "node",
        "--test",
        "tests/test_workflow_position_display.mjs",
        "tests/test_lifecycle_workspace.mjs",
        "tests/test_sprint_retry_dashboard.mjs",
        "tests/test_dashboard_review_safety.mjs",
        "tests/test_dashboard_bundle.mjs",
        "tests/test_cockpit_action_synchronization.mjs",
        "tests/test_provider_retry_ui.mjs",
        "tests/test_create_project_modal_required_fields.mjs",
        "tests/test_vision_interview_ui.mjs",
    ),
    ("git", "diff", "--check"),
    ("uv", "run", "--locked", "python", "scripts/verify_distribution.py"),
)
_FRONTEND_FAILURE = 7
_QUALITY_FAILURE = 9


@dataclass(slots=True)
class FixedRunner:
    """Record fixed argv calls and return configured statuses."""

    exit_codes: tuple[int, ...] = ()
    output_size: int = 0
    calls: list[tuple[tuple[str, ...], Path, bool]] = field(default_factory=list)

    def run(
        self,
        arguments: tuple[str, ...],
        *,
        cwd: Path,
        capture_output: bool,
        env: Mapping[str, str] | None = None,
    ) -> CheckCommandResult:
        """Return one deterministic command result."""
        assert env is None
        self.calls.append((arguments, cwd, capture_output))
        index = len(self.calls) - 1
        exit_code = self.exit_codes[index] if index < len(self.exit_codes) else 0
        output = "x" * self.output_size
        return CheckCommandResult(
            command=arguments,
            exit_code=exit_code,
            stdout=output,
            stderr=output,
        )


def test_repository_checks_run_in_fixed_fail_fast_order(tmp_path: Path) -> None:
    """Run only the immutable argv stages and stop at the first failure."""
    runner = FixedRunner(exit_codes=(0, 0, _FRONTEND_FAILURE, 0, 0))

    result = run_repository_checks(tmp_path, runner=runner, json_output=False)

    assert [call[0] for call in runner.calls] == list(_EXPECTED_COMMANDS[:3])
    assert all(call[1] == tmp_path for call in runner.calls)
    assert all(call[2] is False for call in runner.calls)
    assert result.command == "check"
    assert result.exit_code == _FRONTEND_FAILURE
    assert result.failed_stage == "frontend-tests"
    assert result.elapsed_seconds >= 0
    assert [stage.command for stage in result.stages] == list(_EXPECTED_COMMANDS[:3])


def test_repository_checks_capture_bounded_json_summaries(tmp_path: Path) -> None:
    """Capture bounded diagnostics in JSON mode without changing status."""
    runner = FixedRunner(
        exit_codes=(0, _QUALITY_FAILURE),
        output_size=MAX_SUMMARY_CHARACTERS + 50,
    )

    result = run_repository_checks(tmp_path, runner=runner, json_output=True)
    payload = result.to_json_object()

    assert result.exit_code == _QUALITY_FAILURE
    assert result.failed_stage == "python-quality"
    assert all(call[2] is True for call in runner.calls)
    quality_stage = result.stages[1]
    assert len(quality_stage.stdout_summary) == MAX_SUMMARY_CHARACTERS
    assert len(quality_stage.stderr_summary) == MAX_SUMMARY_CHARACTERS
    assert json.loads(json.dumps(payload))["exit_code"] == _QUALITY_FAILURE


def test_repository_checks_report_distribution_artifact_paths(tmp_path: Path) -> None:
    """Identify the source paths owned by the distribution verification stage."""
    result = run_repository_checks(tmp_path, runner=FixedRunner(), json_output=True)

    assert result.exit_code == 0
    assert result.failed_stage is None
    assert [stage.command for stage in result.stages] == list(_EXPECTED_COMMANDS)
    assert result.stages[-1].artifact_paths == ("scripts/verify_distribution.py",)


def _capture_in_locale(
    directory: Path, code: str, *, utf8: bool
) -> tuple[int, str, str]:
    """Choose the runner's text encoding independently of the pytest process."""
    driver = """
import json, sys
from pathlib import Path
from cli.dev_checks import SubprocessCheckRunner

result = SubprocessCheckRunner().run(
    (sys.executable, "-c", json.loads(sys.argv[2])),
    cwd=Path(sys.argv[1]),
    capture_output=True,
)
print(json.dumps([result.exit_code, result.stdout, result.stderr]))
"""
    completed = subprocess.run(  # noqa: S603  # nosec B603
        (sys.executable, "-c", driver, str(directory), json.dumps(code)),
        env={
            **os.environ,
            "LC_ALL": "C",
            "PYTHONUTF8": "1" if utf8 else "0",
            "PYTHONCOERCECLOCALE": "0",
        },
        capture_output=True,
        check=True,
        timeout=15,
    )
    exit_code, stdout, stderr = json.loads(completed.stdout)
    return exit_code, stdout, stderr


@_real_capture
def test_check_runner_keeps_only_both_decoded_tails(tmp_path: Path) -> None:
    """Large unbroken output on either pipe must not block the other one."""
    code = (
        "import sys\n"
        "for _ in range(8):\n"
        "    sys.stderr.buffer.write(b'x' * 131072)\n"
        "    sys.stdout.buffer.write(b'y' * 131072)\n"
        "sys.stdout.buffer.write('🐍'.encode() * 5000 + b'\\r\\nend')\n"
        "sys.stderr.buffer.write(b'\\xffwarning')\n"
        f"sys.exit({_QUALITY_FAILURE})\n"
    )
    exit_code, stdout, stderr = _capture_in_locale(tmp_path, code, utf8=True)
    assert exit_code == _QUALITY_FAILURE
    assert stdout == ("🐍" * 5000 + "\nend")[-MAX_SUMMARY_CHARACTERS:]
    assert stderr == ("x" * 5000 + "\ufffdwarning")[-MAX_SUMMARY_CHARACTERS:]


def test_uncaptured_checks_keep_inherited_output(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """Plain check mode still streams to the invoking terminal."""
    result = SubprocessCheckRunner().run(
        (sys.executable, "-c", "print('visible')"), cwd=tmp_path, capture_output=False
    )
    assert result.exit_code == 0
    assert result.stdout == result.stderr == ""
    assert capfd.readouterr().out in {"visible\n", "visible\r\n"}


@_real_capture
def test_interrupted_check_does_not_wait_for_inherited_pipes(tmp_path: Path) -> None:
    """A worker can outlive the interrupted check and keep both pipes open."""
    worker = """
import os, signal, sys, time
from pathlib import Path

released = Path("released")
os.kill(int(sys.argv[1]), signal.SIGINT)
deadline = time.monotonic() + 5
while not released.exists() and time.monotonic() < deadline:
    time.sleep(0.02)
if not released.exists():
    Path("blocked").touch()
"""
    check = """
import subprocess, sys
subprocess.run([sys.executable, "-c", *sys.argv[1:]], check=True)
"""
    driver = """
import os, sys
from pathlib import Path
from cli.dev_checks import SubprocessCheckRunner

directory = Path(sys.argv[1])
try:
    SubprocessCheckRunner().run(
        (sys.executable, "-c", sys.argv[2], sys.argv[3], str(os.getpid())),
        cwd=directory, capture_output=True,
    )
except KeyboardInterrupt:
    (directory / "released").touch()
"""
    subprocess.run(  # noqa: S603  # nosec B603
        (sys.executable, "-c", driver, str(tmp_path), check, worker),
        check=True,
        timeout=15,
    )
    assert (tmp_path / "released").exists()
    assert not (tmp_path / "blocked").exists()


@_real_capture
def test_captured_output_respects_the_process_text_encoding(tmp_path: Path) -> None:
    """A C-locale check should decode diagnostics like other text subprocesses."""
    emit = "import sys; sys.stdout.buffer.write(bytes([195, 169]))"
    exit_code, stdout, stderr = _capture_in_locale(tmp_path, emit, utf8=False)
    assert exit_code == 0
    assert stdout == "\ufffd\ufffd"
    assert stderr == ""
