# services/contracts/provider_activity.py
"""Operator-safe read models for the physical calls of a Node Attempt."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 - Pydantic field type
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict

type ProviderActivityState = Literal[
    "sending", "retry_scheduled", "terminal", "unknown"
]
type ProviderCallOutcome = Literal["success", "exhausted", "non_retryable", "cancelled"]


class ProviderCallActivity(BaseModel):
    """Allowlisted progress for one call, with no provider or request payloads."""

    model_config = ConfigDict(frozen=True)

    activity_id: int | None = None
    state: ProviderActivityState = "unknown"
    try_ordinal: int | None = None
    max_attempts: int | None = None
    next_eligible_retry_at: datetime | None = None
    selected_delay_seconds: float | None = None
    outcome: ProviderCallOutcome | None = None
    message: str = "Provider activity is unavailable."


class ProviderActivitySnapshot(BaseModel):
    """Calls observed for an exact Project action and its settlement state."""

    model_config = ConfigDict(frozen=True)

    project_id: int
    settled: bool = False
    calls: tuple[ProviderCallActivity, ...] = ()


@runtime_checkable
class ProviderActivityReader(Protocol):
    """Read committed display facts without running or renewing an attempt."""

    def provider_activity(
        self, *, project_id: int, idempotency_key: str
    ) -> ProviderActivitySnapshot | None:
        """Return a point-in-time snapshot for the action."""
        ...
