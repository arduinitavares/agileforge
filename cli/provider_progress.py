# cli/provider_progress.py
"""Observe admitted provider calls and relay safe live stderr through launchers."""

from __future__ import annotations

import os
import re
import stat
import sys
from contextlib import contextmanager, suppress
from threading import Event, Thread
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from services.contracts.provider_retry import ProviderAuditError
from utils.cli_output import emit
from utils.secret_redaction import redact_text
from workflow.attempt_ownership import observe_attempt_admission

if TYPE_CHECKING:
    from collections.abc import Iterator

    from services.contracts.provider_activity import (
        ProviderActivitySnapshot,
        ProviderCallActivity,
    )

PROVIDER_PROGRESS_FD_ENV: str = "AGILEFORGE_PROVIDER_PROGRESS_FD"
_POLL_SECONDS: float = 1.0
_PROGRESS_LINE_LIMIT: int = 128
_PROGRESS_LINE: re.Pattern[str] = re.compile(
    r"Provider attempt (?:[1-9]|10) of (?:[1-9]|10)\. Waiting for provider"
    r"(?: retry\. Eligible at \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)?\.",
    re.ASCII,
)


@runtime_checkable
class ProviderActivityReader(Protocol):
    """Read committed display facts without running or renewing an attempt."""

    def provider_activity(
        self, *, project_id: int, idempotency_key: str
    ) -> ProviderActivitySnapshot | None:
        """Return a point-in-time snapshot for the action."""
        ...


@contextmanager
def watch_provider_progress(
    reader: ProviderActivityReader, *, project_id: int, idempotency_key: str
) -> Iterator[None]:
    """Poll on a separate connection after the command actually acquires ownership."""
    admitted, finished = Event(), Event()

    def poll() -> None:
        admitted.wait()
        seen: dict[int, str] = {}
        while not finished.wait(_POLL_SECONDS):
            try:
                snapshot = reader.provider_activity(
                    project_id=project_id, idempotency_key=idempotency_key
                )
            except ProviderAuditError:
                continue
            if snapshot is None or snapshot.settled or finished.is_set():
                return
            for call in snapshot.calls:
                line = _progress_line(call)
                if (
                    call.activity_id is not None
                    and line
                    and seen.get(call.activity_id) != line
                ):
                    seen[call.activity_id] = line
                    write_provider_progress(line)

    worker = Thread(target=poll, name="provider-progress", daemon=True)
    worker.start()
    try:
        with observe_attempt_admission(admitted):
            yield
    finally:
        finished.set()
        admitted.set()
        worker.join()


def _progress_line(call: ProviderCallActivity) -> str:
    attempt = f"Provider attempt {call.try_ordinal} of {call.max_attempts}."
    if call.state == "sending":
        return f"{attempt} Waiting for provider."
    if call.state == "retry_scheduled" and call.next_eligible_retry_at is not None:
        eligible = call.next_eligible_retry_at.isoformat(timespec="seconds").replace(
            "+00:00", "Z"
        )
        return f"{attempt} Waiting for provider retry. Eligible at {eligible}."
    return ""


def write_provider_progress(line: str) -> None:
    """Write only the progress grammar to stderr or the owned launcher pipe."""
    if _PROGRESS_LINE.fullmatch(line) is None:
        return
    descriptor = os.environ.get(PROVIDER_PROGRESS_FD_ENV, "")
    with suppress(OSError, ValueError):
        fd = int(descriptor)
        if fd > 2 and stat.S_ISFIFO(os.fstat(fd).st_mode):  # noqa: PLR2004
            os.write(fd, f"{line}\n".encode("ascii"))
            return
    with suppress(OSError):
        emit(line, file=sys.stderr, flush=True)


@contextmanager
def relay_provider_progress(secret_values: tuple[str, ...]) -> Iterator[int]:
    """Relay only complete progress lines, keeping stderr diagnostics buffered."""
    read_fd, write_fd = os.pipe()

    def relay() -> None:
        with os.fdopen(read_fd, "r", encoding="ascii", errors="replace") as pipe:
            while chunk := pipe.readline(_PROGRESS_LINE_LIMIT):
                if not chunk.endswith("\n"):
                    # Drain the rest of an unsupported line in bounded pieces.
                    while chunk and not chunk.endswith("\n"):
                        chunk = pipe.readline(_PROGRESS_LINE_LIMIT)
                    continue
                line = chunk.removesuffix("\n")
                if _PROGRESS_LINE.fullmatch(line):
                    with suppress(OSError):
                        emit(
                            redact_text(line, secret_values),
                            file=sys.stderr,
                            flush=True,
                        )

    worker = Thread(target=relay, name="provider-progress-relay", daemon=True)
    worker.start()
    try:
        yield write_fd
    finally:
        os.close(write_fd)
        worker.join()
