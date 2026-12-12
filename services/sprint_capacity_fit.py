"""Typed Sprint capacity proposals and receipt-backed batch deferrals."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal, Self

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

    @model_validator(mode="after")
    def validate_deferrals(self) -> Self:
        if (
            self.preview.status != "fit"
            or not self.preview.recommended
            or not self.preview.deferred
            or len(self.preview.deferred) != len(self.previous_state_fingerprints)
        ):
            message = "Stored Sprint capacity fit has incomplete deferrals."
            raise ValueError(message)
        return self


def _receipt(
    session: Session, *, request_kind: str, key: str
) -> WorkflowTransitionReceipt | None:
    return session.exec(
        select(WorkflowTransitionReceipt).where(
            col(WorkflowTransitionReceipt.request_kind) == request_kind,
            col(WorkflowTransitionReceipt.idempotency_key) == key,
        )
    ).one_or_none()


def _deferral_request(
    request: SprintCapacityFitRequest, *, story_id: int, state_fingerprint: str
) -> StorySprintSelectionRequest:
    key = canonical_hash((request.idempotency_key, story_id))
    return StorySprintSelectionRequest(
        project_id=request.project_id,
        story_id=story_id,
        intent="defer",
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
        canonical_json(result.model_dump(mode="json")) != receipt.result_json
        or preview.project_id != request.project_id
        or preview.max_story_points != request.max_story_points
        or preview.fingerprint != request.expected_fingerprint
    ):
        message = "Stored Sprint capacity fit result does not match replay input."
        raise StorySprintSelectionIntegrityError(message)
    for story, previous in zip(
        preview.deferred, result.previous_state_fingerprints, strict=True
    ):
        deferral = _deferral_request(
            request, story_id=story.story_id, state_fingerprint=previous
        )
        child = _receipt(
            session,
            request_kind="apply_story_sprint_selection",
            key=deferral.idempotency_key,
        )
        if child is None:
            message = "Stored Sprint capacity fit deferral receipt is missing."
            raise StorySprintSelectionIntegrityError(message)
        require_story_sprint_selection_receipt_result_in_session(
            session, request=deferral, receipt=child
        )
    return preview


def record_sprint_capacity_fit(
    session: Session,
    *,
    request: SprintCapacityFitRequest,
    preview: SprintCapacityFitPreview,
    selection_fingerprints: dict[int, str],
) -> None:
    """Append all deferrals and the batch receipt in the writer's transaction."""
    started_at = datetime.now(tz=UTC)
    previous = tuple(
        selection_fingerprints[story.story_id] for story in preview.deferred
    )
    for story, state_fingerprint in zip(preview.deferred, previous, strict=True):
        deferral = _deferral_request(
            request, story_id=story.story_id, state_fingerprint=state_fingerprint
        )
        if _receipt(
            session,
            request_kind="apply_story_sprint_selection",
            key=deferral.idempotency_key,
        ):
            raise StorySprintSelectionMutationError(
                code="IDEMPOTENCY_CONFLICT",
                message="A capacity-fit deferral key was already used.",
            )
        apply_story_sprint_selection_with_receipt_in_session(session, deferral)
    result = _SprintCapacityFitReceipt(
        preview=preview, previous_state_fingerprints=previous
    )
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
