"""Provider-free progress checks at the real CLI and launch boundaries."""

from __future__ import annotations

import io
import json
import sys
from contextlib import closing
from pathlib import Path
from threading import Condition
from typing import TYPE_CHECKING

import pytest
from sqlmodel import SQLModel, create_engine

from adapters.adk.runner import AdkRunGuards
from cli.container_runtime import run_product_cli
from cli.dev_main import SubprocessCommandRunner
from cli.main import main
from services.application import AgileForgeApplication, DeliveryActionRequest
from tests.adapters.test_adk_workflow_runner import (
    ProviderGraphClock,
    _backlog_recipe_input,
    _decision,
    _provider_graph_system,
)
from tests.container_runtime.test_container_runtime import _build, _state

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.engine import Engine

    from services.contracts.provider_activity import ProviderActivitySnapshot
    from workflow.contracts import TransitionResult

_SENDING = "Provider attempt 1 of 3. Waiting for provider."
_SCHEDULED = "Provider attempt 1 of 3. Waiting for provider retry."
_TIMEOUT = 6.0
_CANARY = "private-provider-progress-canary"
_EXPECTED_RETRY_SENDS = 2
_READS_FOR_DEDUPLICATION = 3
_CHILD_EXIT = 7


class _ObservedStderr(io.StringIO):
    """Expose CLI stderr as it is written, including from a background poll."""

    def __init__(self) -> None:
        super().__init__()
        self.condition = Condition()

    def write(self, value: str) -> int:
        with self.condition:
            size = super().write(value)
            self.condition.notify_all()
            return size

    def wait_for(self, message: str) -> bool:
        """Wait for a particular line while the command is still in progress."""
        with self.condition:
            return self.condition.wait_for(lambda: message in self.getvalue(), _TIMEOUT)


class _WaitingClock(ProviderGraphClock):
    check_waiting: Callable[[], None]

    async def sleep(self, seconds: float) -> None:
        self.check_waiting()
        await super().sleep(seconds)


@pytest.mark.parametrize("exhausted", [False, True], ids=["success", "exhaustion"])
def test_cli_reports_deduplicated_live_progress_and_keeps_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    exhausted: bool,
) -> None:
    """The real audit, polling CLI, and fake send share only durable Project facts."""
    monkeypatch.setattr("cli.provider_progress._POLL_SECONDS", 0.05)
    with closing(_ObservedStderr()) as stderr:
        monkeypatch.setattr(sys, "stderr", stderr)
        clock = _WaitingClock()
        clock.check_waiting = lambda: None
        engine = create_engine(f"sqlite:///{tmp_path / 'cli.sqlite'}")
        try:
            SQLModel.metadata.create_all(engine)
            _exercise_cli_progress(engine, clock, stderr, exhausted=exhausted)
        finally:
            engine.dispose()
        captured = capsys.readouterr()
        payload = json.loads(captured.out)
        assert payload["ok"] is not exhausted
        assert _CANARY not in (captured.out + stderr.getvalue())
        assert "Waiting for provider" not in captured.out


def _exercise_cli_progress(
    engine: Engine,
    clock: _WaitingClock,
    stderr: _ObservedStderr,
    *,
    exhausted: bool,
) -> None:
    observation = Condition()
    scans = 0

    def before_send() -> None:
        if not sends:
            assert stderr.wait_for(_SENDING), "First send had no live CLI progress."
            with observation:
                assert observation.wait_for(
                    lambda: scans >= _READS_FOR_DEDUPLICATION, _TIMEOUT
                )

    def before_wait() -> None:
        assert stderr.wait_for(_SCHEDULED), "Backoff had no live CLI progress."

    clock.check_waiting = before_wait
    runner, domain, lineage, sends = _provider_graph_system(
        engine,
        statuses=[429, 429, 429] if exhausted else [429],
        clock=clock,
        before_send=before_send,
    )
    position = domain.position(lineage.project_id)
    decision = _decision(domain, lineage.project_id)

    class ProviderApplication(AgileForgeApplication):
        def generate_backlog(self, request: DeliveryActionRequest) -> TransitionResult:
            return runner.run(
                decision,
                _backlog_recipe_input(lineage),
                guards=AdkRunGuards(
                    position=position,
                    idempotency_key=request.idempotency_key,
                    actor=request.actor,
                ),
            )

        def provider_activity(
            self,
            *,
            project_id: int,
            idempotency_key: str,
        ) -> ProviderActivitySnapshot | None:
            nonlocal scans
            snapshot = super().provider_activity(
                project_id=project_id,
                idempotency_key=idempotency_key,
            )
            with observation:
                scans += 1
                observation.notify_all()
            return snapshot

    arguments = [
        "backlog",
        "generate",
        "--project-id",
        str(lineage.project_id),
        "--idempotency-key",
        _CANARY,
        "--actor",
        "operator",
    ]
    assert main(
        arguments, application=ProviderApplication(workflow_domain=domain)
    ) == int(exhausted)
    assert len(sends) == (3 if exhausted else _EXPECTED_RETRY_SENDS)
    lines = stderr.getvalue().splitlines()
    assert lines.count(_SENDING) == 1
    assert sum(line.startswith(_SCHEDULED) for line in lines) == 1
    assert lines[0] == _SENDING


@pytest.mark.parametrize("wrapper", ["development", "production"])
def test_launcher_relays_safe_progress_before_child_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    wrapper: str,
) -> None:
    """A launcher preserves its result stream and redaction while relaying progress."""
    marker = tmp_path / "seen-progress"
    script = (
        "import os, pathlib, sys, time\n"
        "from cli.provider_progress import write_provider_progress\n"
        f"write_provider_progress({_SENDING!r})\n"
        "secret = os.environ['OPEN_ROUTER_API_KEY']\n"
        "sys.stderr.write(secret + '\\n')\n"
        f"marker = pathlib.Path({str(marker)!r})\n"
        "deadline = time.monotonic() + 4\n"
        "while not marker.exists() and time.monotonic() < deadline: time.sleep(.01)\n"
        "print('{\"ok\": false}')\n"
        "raise SystemExit(7 if marker.exists() else 8)\n"
    )
    args = (sys.executable, "-c", script)
    environment = {"OPEN_ROUTER_API_KEY": _CANARY, "PYTHONPATH": str(Path.cwd())}

    class SignallingStderr(io.StringIO):
        def write(self, value: str) -> int:
            if _SENDING in value:
                marker.touch()
            return super().write(value)

    with closing(SignallingStderr()) as stderr:
        monkeypatch.setattr(sys, "stderr", stderr)
        if wrapper == "development":
            child = SubprocessCommandRunner().run_product_cli(
                args,
                cwd=Path.cwd(),
                env=environment,
                secret_values=(_CANARY,),
            )
            assert child.exit_code == _CHILD_EXIT
            assert json.loads(child.stdout) == {"ok": False}
        else:
            monkeypatch.setattr(
                "cli.container_runtime.production_environment",
                lambda *_args, **_kwargs: environment,
            )
            assert (
                run_product_cli(
                    _state(tmp_path),
                    _build(),
                    forwarded=("--", "status"),
                    secrets={"OPEN_ROUTER_API_KEY": _CANARY},
                    child_arguments=args,
                )
                == _CHILD_EXIT
            )
            assert json.loads(capsys.readouterr().out) == {"ok": False}
        assert stderr.getvalue().splitlines().count(_SENDING) == 1
        assert _CANARY not in stderr.getvalue()
