"""Structural contract tests for the repository GitHub Actions workflow."""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import cast

import pytest
import yaml

WORKFLOW_PATH = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml"
FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
BOOLEAN_TAG = "tag:yaml.org,2002:bool"
PYREPO_CHECK_REVISION = "ac41bbe8e8588b8f4232979c47d26be37d78d413"
PYREPO_CHECK_SOURCE = (
    f"git+https://github.com/arduinitavares/pyrepo-check.git@{PYREPO_CHECK_REVISION}"
)
CANONICAL_PYTHON = "3.13.15"
CI_UV_VERSION = "0.12.8"
LINUX_FULL_GATE_TIMEOUT_MINUTES: int = 180
CONTAINER_FULL_GATE_TIMEOUT_MINUTES: int = 180


class WorkflowLoader(yaml.SafeLoader):
    """Load workflow YAML without treating the literal key ``on`` as a boolean."""


WorkflowLoader.yaml_implicit_resolvers = {
    key: [(tag, pattern) for tag, pattern in resolvers if tag != BOOLEAN_TAG]
    for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
WorkflowLoader.add_implicit_resolver(
    BOOLEAN_TAG,
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
    list("tTfF"),
)


def _mapping(value: object) -> dict[str, object]:
    assert isinstance(value, dict)
    assert all(isinstance(key, str) for key in value)
    return cast("dict[str, object]", value)


def _sequence(value: object) -> list[object]:
    assert isinstance(value, list)
    return cast("list[object]", value)


@pytest.fixture(scope="module")
def workflow() -> dict[str, object]:
    """Load the workflow with GitHub's literal trigger key preserved."""
    if not WORKFLOW_PATH.is_file():
        pytest.skip(
            "workflow is absent until the Task 6 implementation"  # ty: ignore[too-many-positional-arguments]
        )
    # WorkflowLoader only changes SafeLoader's boolean resolver for GitHub's `on` key.
    loaded = yaml.load(  # nosec B506
        WORKFLOW_PATH.read_text(encoding="utf-8"),
        Loader=WorkflowLoader,  # noqa: S506
    )
    return _mapping(loaded)


def _job(workflow: dict[str, object], name: str) -> dict[str, object]:
    return _mapping(_mapping(workflow["jobs"])[name])


def _steps(job: dict[str, object]) -> list[dict[str, object]]:
    return [_mapping(step) for step in _sequence(job["steps"])]


def _runs(job: dict[str, object]) -> str:
    return "\n".join(
        run for step in _steps(job) if isinstance((run := step.get("run")), str)
    )


def test_ci_workflow_exists() -> None:
    """Require the Task 6 workflow at the repository-owned path."""
    assert WORKFLOW_PATH.is_file(), f"missing workflow: {WORKFLOW_PATH}"


def test_workflow_triggers_default_branch_and_manual_runs(
    workflow: dict[str, object],
) -> None:
    """Run for pull requests, default-branch pushes, and manual dispatches."""
    triggers = _mapping(workflow["on"])

    assert set(_sequence(_mapping(triggers["pull_request"])["types"])) == {
        "opened",
        "synchronize",
        "reopened",
        "ready_for_review",
    }
    assert "workflow_dispatch" in triggers
    assert _mapping(triggers["push"])["branches"] == ["master"]


def test_workflow_has_read_only_permissions_and_cancellation(
    workflow: dict[str, object],
) -> None:
    """Grant read-only contents access and cancel superseded ref runs."""
    assert workflow["permissions"] == {"contents": "read"}
    concurrency = _mapping(workflow["concurrency"])
    group = concurrency["group"]

    assert isinstance(group, str)
    assert "${{ github.workflow }}" in group
    assert "${{ github.ref }}" in group
    assert concurrency["cancel-in-progress"] is True


def test_workflow_has_required_runtimes(workflow: dict[str, object]) -> None:
    """Pin every Python CI job to the canonical repository runtime."""
    expected = {
        "python-313": ("ubuntu-24.04", CANONICAL_PYTHON),
        "linux-container": ("ubuntu-latest", CANONICAL_PYTHON),
        "linux-arm64-production": ("ubuntu-24.04-arm", CANONICAL_PYTHON),
    }
    assert set(_mapping(workflow["jobs"])) == {*expected, "frontend"}
    for name, (runner, python_version) in expected.items():
        job = _job(workflow, name)
        assert job["runs-on"] == runner
        setup_uv = next(
            step
            for step in _steps(job)
            if str(step.get("uses", "")).startswith("astral-sh/setup-uv@")
        )
        assert _mapping(setup_uv["with"])["python-version"] == python_version

    assert _job(workflow, "frontend")["runs-on"] == "ubuntu-latest"


def test_python_jobs_install_canonical_python_before_use(
    workflow: dict[str, object],
) -> None:
    """Provision the exact Python before controller or repository execution."""
    first_consumers = {
        "python-313": "Install pyrepo-check controller",
        "linux-container": "Build pinned Linux test image",
        "linux-arm64-production": "Build native ARM64 production image",
    }
    install_command = f"uv python install {CANONICAL_PYTHON}"

    for job_name, consumer_name in first_consumers.items():
        steps = _steps(_job(workflow, job_name))
        setup_index = next(
            index
            for index, step in enumerate(steps)
            if str(step.get("uses", "")).startswith("astral-sh/setup-uv@")
        )
        install_indices = [
            index
            for index, step in enumerate(steps)
            if step.get("run") == install_command
        ]
        consumer_index = next(
            index
            for index, step in enumerate(steps)
            if step.get("name") == consumer_name
        )

        assert setup_index < consumer_index
        if job_name == "python-313":
            assert len(install_indices) == 1
            assert setup_index < install_indices[0] < consumer_index
        else:
            assert str(steps[consumer_index]["run"]).startswith(
                f"uv run --no-project --python {CANONICAL_PYTHON} python "
            )


def test_native_arm64_job_rehearses_the_built_platform(
    workflow: dict[str, object],
) -> None:
    """An ARM job must exercise its own image rather than defaulting to AMD64."""
    commands = [
        shlex.split(line)
        for line in _runs(_job(workflow, "linux-arm64-production")).splitlines()
        if line.strip().startswith("uv run ")
    ]
    for script in (
        "scripts/container.py",
        "scripts/verify_container.py",
        "scripts/verify_compose.py",
    ):
        command = next(command for command in commands if script in command)
        assert command[:7] == [
            "uv",
            "run",
            "--no-project",
            "--python",
            CANONICAL_PYTHON,
            "python",
            script,
        ]
        assert command[command.index("--platform") + 1] == "linux/arm64"
        if script == "scripts/container.py":
            assert command[command.index("--target") + 1] == "production"
            assert (
                command[command.index("--tag") + 1] == "agileforge-production:arm64-ci"
            )
        else:
            assert (
                command[command.index("--image") + 1]
                == "agileforge-production:arm64-ci"
            )
            assert command[command.index("--expect-sha") + 1] == "$GITHUB_SHA"


def test_python_jobs_install_playwright_chromium_before_gate(
    workflow: dict[str, object],
) -> None:
    """Provision Chromium before running browser-bearing Python gates."""
    commands = [
        run
        for step in _steps(_job(workflow, "python-313"))
        if isinstance((run := step.get("run")), str)
    ]
    install_command = (
        "uv run --locked python -m playwright install --with-deps chromium"
    )

    assert install_command in commands
    assert commands.index(install_command) < commands.index("./agileforge-dev check")


def test_python_jobs_install_immutable_global_controller_before_gate(
    workflow: dict[str, object],
) -> None:
    """Keep the controller outside the locked Repository Environment."""
    steps = _steps(_job(workflow, "python-313"))
    install_index = next(
        index
        for index, step in enumerate(steps)
        if step.get("name") == "Install pyrepo-check controller"
    )
    install = steps[install_index]
    install_command = install.get("run")

    assert isinstance(install_command, str)
    normalized_install = " ".join(install_command.split())
    assert (
        f'uv tool install --python 3.13.15 "{PYREPO_CHECK_SOURCE}"'
        in normalized_install
    )
    assert 'echo "$(uv tool dir --bin)" >> "$GITHUB_PATH"' in install_command

    gate_index = next(
        index
        for index, step in enumerate(steps)
        if step.get("name")
        in {"Run repository quality gate", "Run canonical full gate"}
    )
    assert install_index < gate_index


def test_actions_and_uv_are_exactly_pinned(workflow: dict[str, object]) -> None:
    """Require immutable action revisions and the brief's uv version."""
    expected_actions = {
        "actions/checkout": "3d3c42e5aac5ba805825da76410c181273ba90b1",
        "astral-sh/setup-uv": "11f9893b081a58869d3b5fccaea48c9e9e46f990",
        "actions/setup-node": "249970729cb0ef3589644e2896645e5dc5ba9c38",
    }
    observed_actions: dict[str, set[str]] = {}
    for raw_job in _mapping(workflow["jobs"]).values():
        for step in _steps(_mapping(raw_job)):
            uses = step.get("uses")
            if not isinstance(uses, str):
                continue
            action, separator, revision = uses.partition("@")
            assert separator == "@"
            assert FULL_SHA.fullmatch(revision), uses
            observed_actions.setdefault(action, set()).add(revision)
            if action == "actions/checkout":
                assert _mapping(step["with"])["persist-credentials"] is False
            if action == "astral-sh/setup-uv":
                assert _mapping(step["with"])["version"] == CI_UV_VERSION

    assert observed_actions == {
        action: {revision} for action, revision in expected_actions.items()
    }


def test_jobs_invoke_locked_repository_surfaces(workflow: dict[str, object]) -> None:
    """Use uv lock checks and repository-owned quality/runtime entry points."""
    python_313 = _runs(_job(workflow, "python-313"))

    assert "uv lock --check" in python_313
    assert "./agileforge-dev check" in python_313
    assert "uv run --locked pyrepo-check" not in python_313
    assert "pyrepo-check --python" not in python_313
    assert "scripts/verify_distribution.py" not in python_313
    frontend_commands = [
        shlex.split(run)
        for step in _steps(_job(workflow, "frontend"))
        if isinstance((run := step.get("run")), str)
    ]
    frontend_tests = next(
        (
            arguments
            for arguments in frontend_commands
            if arguments[:2] == ["node", "--test"]
        ),
        None,
    )
    assert frontend_tests is not None
    assert frontend_tests[:2] == ["node", "--test"]
    required_suites = {
        "tests/test_workflow_position_display.mjs",
        "tests/test_lifecycle_workspace.mjs",
        "tests/test_sprint_retry_dashboard.mjs",
        "tests/test_dashboard_review_safety.mjs",
        "tests/test_dashboard_bundle.mjs",
        "tests/test_cockpit_action_synchronization.mjs",
        "tests/test_create_project_modal_required_fields.mjs",
        "tests/test_vision_interview_ui.mjs",
        "tests/test_product_goal_interview_ui.mjs",
        "tests/test_project_lifecycle_summary.mjs",
        "tests/test_issue_triage.mjs",
    }
    assert required_suites <= set(frontend_tests[2:])


def test_linux_container_smoke_delegates_to_exact_repository_command(
    workflow: dict[str, object],
) -> None:
    """Keep lifecycle policy in one tested repository command."""
    commands = [
        " ".join(run.split())
        for step in _steps(_job(workflow, "linux-container"))
        if isinstance((run := step.get("run")), str)
        and "scripts/ci_launcher_smoke.py" in run
    ]
    expected = (
        f"uv run --no-project --python {CANONICAL_PYTHON} python "
        "scripts/container.py --project-name agileforge-ci exec -- "
        "uv run --locked python scripts/ci_launcher_smoke.py "
        "--profile ci-linux-${{ github.run_id }}-${{ github.run_attempt }} "
        "--expect-sha ${{ github.sha }}"
    )

    assert commands == [expected]
    smoke = commands[0]
    for policy_token in (
        "./agileforge-dev",
        "kill",
        "trap",
        "sleep",
        "json",
        "urllib",
        "process_id",
        "ephemeral_profile",
        "reset",
        "--reload",
    ):
        assert policy_token not in smoke


def test_linux_container_prepares_workspace_before_smoke_and_full_gate(
    workflow: dict[str, object],
) -> None:
    """Run the real smoke and unchanged full gate on the imported Linux source."""
    job = _job(workflow, "linux-container")
    assert job["timeout-minutes"] == CONTAINER_FULL_GATE_TIMEOUT_MINUTES
    steps = _steps(job)
    names = [step.get("name") for step in steps]
    required_order = [
        "Build pinned Linux test image",
        "Copy the exact committed source into a named Linux workspace",
        "Exercise launcher lifecycle in the Linux container",
        "Run the canonical gate through the host transport",
    ]
    indices = [names.index(name) for name in required_order]
    assert indices == sorted(indices)
    controller = (
        f"uv run --no-project --python {CANONICAL_PYTHON} python scripts/container.py"
    )
    assert steps[indices[0]]["run"] == (
        f"{controller} build --target test --tag agileforge-test:ci"
    )
    source = " ".join(str(steps[indices[1]]["run"]).split())
    for required in (
        "docker volume create agileforge-ci-workspace",
        "docker volume create agileforge-ci-cache",
        "--name agileforge-ci-dev --platform linux/amd64",
        "--mount type=volume,src=agileforge-ci-workspace,dst=/workspace",
        "--mount type=volume,src=agileforge-ci-cache,dst=/cache",
        "agileforge-test:ci",
        f"{controller} --project-name agileforge-ci import-source",
        "docker exec -w /workspace/repos/agileforge agileforge-ci-dev uv sync --locked",
    ):
        assert required in source
    assert "type=bind" not in source
    assert steps[indices[3]]["run"] == (
        f"{controller} --project-name agileforge-ci exec -- ./agileforge-dev check"
    )


def test_linux_container_rehearses_production_and_compose_after_full_gate(
    workflow: dict[str, object],
) -> None:
    """Keep installed-image and persistent-state checks behind the canonical gate."""
    steps = _steps(_job(workflow, "linux-container"))
    names = [step.get("name") for step in steps]
    gate_index = names.index("Run the canonical gate through the host transport")
    production_index = names.index("Build and rehearse the installed production image")
    compose_index = names.index("Verify normal Compose startup and persistent state")
    assert gate_index < production_index < compose_index
    runner = f"uv run --no-project --python {CANONICAL_PYTHON} python"
    assert str(steps[production_index]["run"]).splitlines() == [
        f"{runner} scripts/container.py build --target production "
        "--tag agileforge-production:ci",
        f"{runner} scripts/verify_container.py --image agileforge-production:ci "
        '--expect-sha "$GITHUB_SHA"',
    ]
    assert steps[compose_index]["run"] == (
        f"{runner} scripts/verify_compose.py --image agileforge-production:ci "
        '--expect-sha "$GITHUB_SHA"'
    )
    for index in (gate_index, production_index, compose_index):
        assert "if" not in steps[index]
        assert not steps[index].get("continue-on-error", False)


def test_linux_full_gate_has_room_for_the_canonical_validation_budget(
    workflow: dict[str, object],
) -> None:
    """Reserve the proven full-gate budget without changing its command."""
    job = _job(workflow, "python-313")

    assert job["runs-on"] == "ubuntu-24.04"
    assert job["timeout-minutes"] == LINUX_FULL_GATE_TIMEOUT_MINUTES


def test_workflow_has_no_provider_secrets_or_live_markers() -> None:
    """Keep CI offline from provider credentials and live integrations."""
    source = WORKFLOW_PATH.read_text(encoding="utf-8").lower()

    assert "secrets." not in source
    assert "open_router" not in source
    assert "openrouter" not in source
    assert "--live" not in source
    assert "-m integration" not in source
    assert "integration test" not in source
