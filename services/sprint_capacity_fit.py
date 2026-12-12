"""Typed Sprint capacity proposals and receipt-backed selection decisions."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Literal, Self

from pydantic import Field, ValidationError, model_validator
from sqlmodel import Session, col, select

from models.workflow import WorkflowTransitionReceipt
from services.story_sprint_selection import (
    Sha256Fingerprint,
    StorySprintSelectionIntegrityError,
    StorySprintSelectionMutationError,
    StorySprintSelectionRequest,
    apply_story_sprint_selection_with_receipt_in_session,
    require_story_sprint_selection_receipt_result_in_session,
)
from workflow.contracts import FrozenModel, JsonObject
from workflow.fingerprints import canonical_hash, canonical_json

if TYPE_CHECKING:
    from collections.abc import Iterator

_FIT_KIND = "apply_sprint_capacity_fit"
_RATIONALE = "Operator applied the reviewed Sprint capacity fit."


class SprintCapacityFitRequest(FrozenModel):
    """Explicit consent to exactly one previously observed fit."""

    project_id: Annotated[int, Field(strict=True, gt=0)]
    max_story_points: Annotated[int, Field(strict=True, gt=0)]
    expected_fingerprint: Sha256Fingerprint
    actor: str = Field(min_length=1, max_length=200, pattern=r"\S")
    idempotency_key: str = Field(min_length=1, max_length=200)
    correlation_id: Annotated[str, Field(pattern=r"\S")] | None = None


class SprintCapacityFitStory(FrozenModel):
    """An exact Story identity, with its label and points for operator review."""

    story_id: Annotated[int, Field(gt=0)]
    story_item_id: str
    backlog_item_id: str
    title: str
    story_points: Annotated[int, Field(gt=0)]


class SprintCapacityFitPreview(FrozenModel):
    """Provider-free proposal for one capacity and its selected scope."""

    project_id: int
    max_story_points: int
    status: Literal["fit", "within_capacity", "empty", "unavailable"]
    selected_story_points: int | None = None
    recommended_story_points: int | None = None
    recommended: tuple[SprintCapacityFitStory, ...] = ()
    deferred: tuple[SprintCapacityFitStory, ...] = ()
    fingerprint: Sha256Fingerprint | None = None
    code: str | None = None
    message: str | None = None

    def response(self) -> JsonObject:
        """Serialize the shared CLI and API projection envelope."""
        return {"ok": True, "data": self.model_dump(mode="json"), "errors": []}


class _SprintCapacityFitReceipt(FrozenModel):
    preview: SprintCapacityFitPreview
    previous_state_fingerprints: tuple[Sha256Fingerprint, ...]
    retained_state_fingerprints: tuple[Sha256Fingerprint, ...] = ()

    @model_validator(mode="after")
    def validate_selection(self) -> Self:
        if (
            self.preview.status != "fit"
            or not self.preview.recommended
            or not self.preview.deferred
            or len(self.preview.deferred) != len(self.previous_state_fingerprints)
            or (
                "retained_state_fingerprints" in self.model_fields_set
                and len(self.preview.recommended)
                != len(self.retained_state_fingerprints)
            )
        ):
            message = "Stored Sprint capacity fit has incomplete selection decisions."
            raise ValueError(message)
        return self

    def selections(
        self, request: SprintCapacityFitRequest
    ) -> Iterator[StorySprintSelectionRequest]:
        """Replay earlier deferral-only receipts without inventing Keep events."""
        for story, previous in zip(
            self.preview.deferred, self.previous_state_fingerprints, strict=True
        ):
            yield _selection_request(request, story.story_id, previous, "defer")
        if self.retained_state_fingerprints:
            for story, previous in zip(
                self.preview.recommended, self.retained_state_fingerprints, strict=True
            ):
                yield _selection_request(request, story.story_id, previous, "retain")


def _receipt(
    session: Session, *, request_kind: str, key: str
) -> WorkflowTransitionReceipt | None:
    return session.exec(
        select(WorkflowTransitionReceipt).where(
            col(WorkflowTransitionReceipt.request_kind) == request_kind,
            col(WorkflowTransitionReceipt.idempotency_key) == key,
        )
    ).one_or_none()


def _selection_request(
    request: SprintCapacityFitRequest,
    story_id: int,
    state_fingerprint: str,
    intent: Literal["defer", "retain"],
) -> StorySprintSelectionRequest:
    key = canonical_hash((request.idempotency_key, story_id))
    return StorySprintSelectionRequest(
        project_id=request.project_id,
        story_id=story_id,
        intent=intent,
        expected_state_fingerprint=state_fingerprint,
        rationale=_RATIONALE,
        idempotency_key=f"capacity-fit:{key}",
        actor=request.actor,
        correlation_id=request.correlation_id,
    )


def replay_sprint_capacity_fit(
    session: Session, request: SprintCapacityFitRequest
) -> SprintCapacityFitPreview | None:
    """Validate and replay the original batch before checking current scope."""
    receipt = _receipt(session, request_kind=_FIT_KIND, key=request.idempotency_key)
    if receipt is None:
        return None
    payload = request.model_dump(mode="json")
    if receipt.request_fingerprint != canonical_hash(payload):
        raise StorySprintSelectionMutationError(
            code="IDEMPOTENCY_CONFLICT",
            message="The idempotency key was already used for different input.",
        )
    if (
        receipt.request_json != canonical_json(payload)
        or receipt.result_json is None
        or receipt.completed_at is None
    ):
        message = "Stored Sprint capacity fit receipt is incomplete or inconsistent."
        raise StorySprintSelectionIntegrityError(message)
    try:
        result = _SprintCapacityFitReceipt.model_validate_json(
            receipt.result_json, strict=True
        )
    except ValidationError as error:
        message = "Stored Sprint capacity fit receipt is malformed."
        raise StorySprintSelectionIntegrityError(message) from error
    preview = result.preview
    if (
        canonical_json(result.model_dump(mode="json", exclude_unset=True))
        != receipt.result_json
        or preview.project_id != request.project_id
        or preview.max_story_points != request.max_story_points
        or preview.fingerprint != request.expected_fingerprint
    ):
        message = "Stored Sprint capacity fit result does not match replay input."
        raise StorySprintSelectionIntegrityError(message)
    for selection in result.selections(request):
        child = _receipt(
            session,
            request_kind="apply_story_sprint_selection",
            key=selection.idempotency_key,
        )
        if child is None:
            message = "Stored Sprint capacity fit selection receipt is missing."
            raise StorySprintSelectionIntegrityError(message)
        require_story_sprint_selection_receipt_result_in_session(
            session, request=selection, receipt=child
        )
    return preview


def record_sprint_capacity_fit(
    session: Session,
    *,
    request: SprintCapacityFitRequest,
    preview: SprintCapacityFitPreview,
    selection_fingerprints: dict[int, str],
) -> None:
    """Append the exact Keep and Defer decisions in the writer's transaction."""
    started_at = datetime.now(tz=UTC)
    result = _SprintCapacityFitReceipt(
        preview=preview,
        previous_state_fingerprints=tuple(
            selection_fingerprints[story.story_id] for story in preview.deferred
        ),
        retained_state_fingerprints=tuple(
            selection_fingerprints[story.story_id] for story in preview.recommended
        ),
    )
    for selection in result.selections(request):
        if _receipt(
            session,
            request_kind="apply_story_sprint_selection",
            key=selection.idempotency_key,
        ):
            raise StorySprintSelectionMutationError(
                code="IDEMPOTENCY_CONFLICT",
                message="A capacity-fit selection key was already used.",
            )
        apply_story_sprint_selection_with_receipt_in_session(session, selection)
    payload = request.model_dump(mode="json")
    session.add(
        WorkflowTransitionReceipt(
            request_kind=_FIT_KIND,
            idempotency_key=request.idempotency_key,
            request_fingerprint=canonical_hash(payload),
            request_json=canonical_json(payload),
            result_json=canonical_json(result.model_dump(mode="json")),
            started_at=started_at,
            completed_at=datetime.now(tz=UTC),
        )
    )
