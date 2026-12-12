# repositories/provider_attempts.py
"""Independently committed, serialized audit for physical provider tries."""

from __future__ import annotations

from dataclasses import dataclass, replace
from hashlib import sha256
from http import HTTPStatus
from typing import TYPE_CHECKING

from pydantic import ValidationError
from sqlalchemy import union_all
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, col, select

from models.core import Project
from models.enums import WorkflowEventType
from models.events import WorkflowEvent
from models.provider_audit_indexes import (
    provider_audit_indexes_present,
    provider_event_predicate,
    provider_identity,
    provider_invalid_predicate,
)
from models.workflow import WorkflowNodeAttempt, WorkflowNodeAttemptOutcome
from repositories.workflow import WorkflowFactLoadError
from services.contracts.provider_activity import (
    ProviderActivitySnapshot,
    ProviderCallActivity,
)
from services.contracts.provider_retry import (
    ProviderAuditError,
    ProviderFailureSummary,
    ProviderTryAuditRecord,
    node_attempt_action_id,
    provider_failure_message,
)
from workflow.attempt_ownership import (
    AttemptOwnershipLostError,
    as_utc,
    immutable_attempt_matches,
    load_attempt_ownership,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from sqlalchemy.engine import Connection, Engine
_CALL_IDENTITY_FIELDS: frozenset[str] = frozenset(
    {
        "project_id",
        "action_id",
        "call_id",
        "workflow_node_attempt_id",
        "attempt_fingerprint",
        "node_id",
        "instance_key",
        "idempotency_key_digest",
        "model_id",
        "request_fingerprint",
        "generation_allowance",
        "max_attempts",
        "retry_config",
    }
)
_MAX_CALL_EVENT_ROWS: int = 20
_MAX_ACTIVITY_EVENT_ROWS: int = 512
_ACTION_IDENTITY_FIELDS: frozenset[str] = _CALL_IDENTITY_FIELDS - {
    "call_id",
    "model_id",
    "request_fingerprint",
    "max_attempts",
    "retry_config",
}
_WRITE_BUSY_TIMEOUT_MS: int = 1000
_TRANSIENT_STATUSES: frozenset[int] = frozenset({429, 500, 502, 503, 504})


def _call_identity(record: ProviderTryAuditRecord) -> dict[str, object]:
    return record.model_dump(include=set(_CALL_IDENTITY_FIELDS))


def _start_identity(record: ProviderTryAuditRecord) -> dict[str, object]:
    return record.model_dump(
        include=set(_CALL_IDENTITY_FIELDS) | {"try_ordinal", "started_at"}
    )


@dataclass(frozen=True)
class _ActivityEvidence:
    attempt: WorkflowNodeAttempt
    events: tuple[WorkflowEvent, ...] | None
    owner_acquired_at: datetime | None
    settled: bool


class ProviderAttemptAuditRepository:
    """Store start/finish pairs in existing events without changing business facts."""

    def __init__(self, engine: Engine) -> None:
        """Use only the explicitly supplied business engine and owned sessions."""
        self._engine: Engine = engine
        self._indexes_ready: bool = False

    def _require_indexes(self, connection: Connection) -> None:
        if not self._indexes_ready:
            if not provider_audit_indexes_present(connection):
                raise ProviderAuditError
            self._indexes_ready = True

    def append_started(self, record: ProviderTryAuditRecord) -> None:
        """Commit the host's safe start record before any physical send."""
        self._append(record, finished=False)

    def append_finished(self, record: ProviderTryAuditRecord) -> None:
        """Commit truthful finish facts independently of the recipe transaction."""
        self._append(record, finished=True)

    def _append(self, record: ProviderTryAuditRecord, *, finished: bool) -> None:
        try:
            record = ProviderTryAuditRecord.model_validate(record.model_dump())
            if (record.finished_at is not None) != finished:
                raise ProviderAuditError
            if self._engine.dialect.name != "sqlite":
                raise ProviderAuditError
            with self._engine.connect() as connection:
                original_timeout = connection.exec_driver_sql(
                    "PRAGMA busy_timeout"
                ).scalar_one()
                try:
                    connection.exec_driver_sql(
                        f"PRAGMA busy_timeout={_WRITE_BUSY_TIMEOUT_MS}"
                    )
                    # Reserve SQLite's one writer before reading the identity.
                    connection.exec_driver_sql("BEGIN IMMEDIATE")
                    self._require_indexes(connection)
                    with Session(connection) as session:
                        self._append_in_transaction(session, record, finished=finished)
                        session.flush()
                        connection.commit()
                finally:
                    connection.rollback()
                    connection.exec_driver_sql(
                        f"PRAGMA busy_timeout={int(original_timeout)}"
                    )
        except (SQLAlchemyError, ValidationError, ValueError, TypeError):
            raise ProviderAuditError from None

    def _append_in_transaction(
        self, session: Session, record: ProviderTryAuditRecord, *, finished: bool
    ) -> None:
        _validate_host(session, record)
        _reject_invalid_metadata(session, record.project_id)
        _validate_action(session, record)
        records = _call_records(session, record.project_id, record.call_id)
        pairs = _paired_records(records)
        for existing in records:
            if _call_identity(existing) != _call_identity(record):
                raise ProviderAuditError
            if (
                existing.try_ordinal == record.try_ordinal
                and (existing.finished_at is not None) == finished
            ):
                if existing != record:
                    raise ProviderAuditError
                return
        if finished:
            if (
                not pairs
                or pairs[-1][1] is not None
                or _start_identity(pairs[-1][0]) != _start_identity(record)
            ):
                raise ProviderAuditError
        elif record.try_ordinal != len(pairs) + 1 or (
            pairs
            and (pairs[-1][1] is None or pairs[-1][1].disposition != "retry_scheduled")
        ):
            raise ProviderAuditError
        session.add(
            WorkflowEvent(
                event_type=(
                    WorkflowEventType.PROVIDER_TRY_FINISHED
                    if finished
                    else WorkflowEventType.PROVIDER_TRY_STARTED
                ),
                project_id=record.project_id,
                timestamp=record.finished_at if finished else record.started_at,
                duration_seconds=record.duration_seconds,
                event_metadata=record.model_dump_json(),
            )
        )

    def terminal_failure(
        self,
        *,
        project_id: int,
        action_id: str,
        call_id: str,
        expected_summary: ProviderFailureSummary | None = None,
    ) -> ProviderFailureSummary | None:
        """Verify every paired try and retain the last confirmed eligible status."""
        try:
            if self._engine.dialect.name != "sqlite":
                raise ProviderAuditError
            if expected_summary is not None:
                expected_summary = ProviderFailureSummary.model_validate(
                    expected_summary.model_dump()
                )
            with Session(self._engine) as session:
                self._require_indexes(session.connection())
                _reject_foreign_identity(
                    session, project_id=project_id, action_id=action_id, call_id=call_id
                )
                _reject_invalid_metadata(session, project_id)
                records = _call_records(session, project_id, call_id)
                if not records:
                    if expected_summary is not None:
                        raise ProviderAuditError
                    return None
                first = records[0]
                if first.project_id != project_id or first.action_id != action_id:
                    raise ProviderAuditError
                _validate_host(session, first)
                pairs = _paired_records(records)
                derived = _terminal_summary(pairs, expected_summary=expected_summary)
                if expected_summary is not None and derived != expected_summary:
                    raise ProviderAuditError
                return derived
        except (SQLAlchemyError, ValidationError, ValueError, TypeError):
            raise ProviderAuditError from None

    def activity(
        self,
        *,
        project_id: int,
        idempotency_key: str,
        evaluated_at: datetime,
        is_current: Callable[[Session, WorkflowNodeAttempt, datetime], bool],
    ) -> ProviderActivitySnapshot | None:
        """Read an action's bounded audit and authority facts in one short snapshot."""
        if self._engine.dialect.name != "sqlite":
            raise ProviderAuditError
        try:
            with Session(self._engine) as session:
                # A deferred BEGIN gives legacy sqlite3 SELECTs one read snapshot.
                session.connection().exec_driver_sql("BEGIN")
                if session.get(Project, project_id) is None:
                    return None
                evidence = self._activity_evidence(
                    session, project_id, idempotency_key, evaluated_at
                )
                if evidence is None:
                    return ProviderActivitySnapshot(project_id=project_id)
                calls = _project_calls(evidence, evaluated_at)
                if any(
                    call.state in {"sending", "retry_scheduled"} for call in calls
                ) and not is_current(session, evidence.attempt, evaluated_at):
                    calls = _project_calls(
                        replace(evidence, owner_acquired_at=None), evaluated_at
                    )
            return ProviderActivitySnapshot(
                project_id=project_id,
                settled=evidence.settled,
                calls=calls,
            )
        except SQLAlchemyError:
            raise ProviderAuditError from None
        except (ValidationError, ValueError, TypeError, WorkflowFactLoadError):
            return ProviderActivitySnapshot(
                project_id=project_id, calls=(ProviderCallActivity(),)
            )

    def _activity_evidence(
        self,
        session: Session,
        project_id: int,
        idempotency_key: str,
        evaluated_at: datetime,
    ) -> _ActivityEvidence | None:
        attempts = session.exec(
            select(WorkflowNodeAttempt)
            .where(
                col(WorkflowNodeAttempt.project_id) == project_id,
                col(WorkflowNodeAttempt.idempotency_key) == idempotency_key,
            )
            .limit(2)
        ).all()
        if not attempts:
            return None
        attempt = attempts[0]
        attempt_id = attempt.workflow_node_attempt_id
        if len(attempts) != 1 or attempt_id is None:
            return _ActivityEvidence(attempt, None, None, settled=False)
        settled = (
            session.exec(
                select(col(WorkflowNodeAttemptOutcome.status)).where(
                    col(WorkflowNodeAttemptOutcome.project_id) == project_id,
                    col(WorkflowNodeAttemptOutcome.workflow_node_attempt_id)
                    == attempt_id,
                )
            ).first()
            is not None
        )
        self._require_indexes(session.connection())
        try:
            _reject_invalid_metadata(session, project_id)
        except ProviderAuditError:
            return _ActivityEvidence(attempt, None, None, settled=settled)
        events = session.exec(
            select(WorkflowEvent)
            .where(
                provider_event_predicate(),
                col(WorkflowEvent.project_id) == project_id,
                provider_identity("action_id") == node_attempt_action_id(attempt_id),
            )
            .order_by(col(WorkflowEvent.event_id))
            .limit(_MAX_ACTIVITY_EVENT_ROWS + 1)
        ).all()
        return _ActivityEvidence(
            attempt=attempt,
            events=tuple(events),
            settled=settled,
            owner_acquired_at=(
                _live_owner_acquired_at(session, attempt, evaluated_at)
                if events and not settled
                else None
            ),
        )


def _live_owner_acquired_at(
    session: Session, attempt: WorkflowNodeAttempt, evaluated_at: datetime
) -> datetime | None:
    try:
        owner = load_attempt_ownership(session, attempt)
    except AttemptOwnershipLostError:
        return None
    if owner is None or not as_utc(owner.acquired_at) <= evaluated_at < as_utc(
        owner.expires_at
    ):
        return None
    return as_utc(owner.acquired_at)


def _project_calls(
    evidence: _ActivityEvidence, evaluated_at: datetime
) -> tuple[ProviderCallActivity, ...]:
    attempt = evidence.attempt
    attempt_id = attempt.workflow_node_attempt_id
    events = evidence.events
    if events == ():
        return ()
    if (
        events is None
        or len(events) > _MAX_ACTIVITY_EVENT_ROWS
        or attempt_id is None
        or not immutable_attempt_matches(attempt)
    ):
        return (ProviderCallActivity(),)
    grouped: dict[str, list[tuple[int, ProviderTryAuditRecord]]] = {}
    try:
        for event in events:
            record = _event_record(event)
            if (
                node_attempt_action_id(attempt_id) != record.action_id
                or event.event_id is None
            ):
                return (ProviderCallActivity(),)
            grouped.setdefault(record.call_id, []).append((event.event_id, record))
    except (ProviderAuditError, ValidationError, ValueError, TypeError):
        return (ProviderCallActivity(),)

    calls: list[ProviderCallActivity] = []
    for group in grouped.values():
        activity_id = group[0][0]
        records = [record for _, record in group]
        if not _attempt_matches_record(attempt, records[0]):
            calls.append(ProviderCallActivity(activity_id=activity_id))
            continue
        try:
            pairs = _paired_records(records)
            calls.append(
                _project_call(
                    activity_id,
                    pairs,
                    owner_acquired_at=evidence.owner_acquired_at,
                    evaluated_at=evaluated_at,
                )
            )
        except (ProviderAuditError, ValidationError):
            calls.append(ProviderCallActivity(activity_id=activity_id))
    return tuple(calls)


def _project_call(
    activity_id: int,
    pairs: list[tuple[ProviderTryAuditRecord, ProviderTryAuditRecord | None]],
    *,
    owner_acquired_at: datetime | None,
    evaluated_at: datetime,
) -> ProviderCallActivity:
    start, finish = pairs[-1]
    live = owner_acquired_at is not None and owner_acquired_at <= pairs[0][0].started_at
    entry = ProviderCallActivity(
        activity_id=activity_id,
        try_ordinal=start.try_ordinal,
        max_attempts=start.max_attempts,
    )
    if finish is None and live:
        return entry.model_copy(
            update={
                "state": "sending",
                "message": "Waiting for provider.",
            }
        )
    if finish is None:
        return entry
    if (eligible := finish.next_eligible_retry_at) is not None:
        waiting = live and evaluated_at < eligible
        return entry.model_copy(
            update={
                "state": "retry_scheduled" if waiting else "unknown",
                "message": "Waiting for provider retry." if waiting else entry.message,
                "next_eligible_retry_at": eligible,
                "selected_delay_seconds": finish.selected_delay_seconds,
            }
        )
    if finish.disposition in {"exhausted", "not_sent"}:
        summary = _terminal_summary(pairs)
        if summary is not None:
            return entry.model_copy(
                update={
                    "state": "terminal",
                    "outcome": "exhausted",
                    "try_ordinal": summary.attempts,
                    "message": provider_failure_message(summary),
                }
            )
    if finish.disposition in {"success", "cancelled", "non_retryable"}:
        return entry.model_copy(
            update={
                "state": "terminal",
                "outcome": finish.disposition,
                "message": {
                    "success": "Provider call completed.",
                    "cancelled": "Provider call cancelled.",
                    "non_retryable": "Provider call failed.",
                }[finish.disposition],
            }
        )
    return entry


def _validate_host(session: Session, record: ProviderTryAuditRecord) -> None:
    if session.get(Project, record.project_id) is None:
        raise ProviderAuditError
    if record.workflow_node_attempt_id is None:
        return
    attempt = session.get(WorkflowNodeAttempt, record.workflow_node_attempt_id)
    if attempt is None or not _attempt_matches_record(attempt, record):
        raise ProviderAuditError


def _attempt_matches_record(
    attempt: WorkflowNodeAttempt, record: ProviderTryAuditRecord
) -> bool:
    return (
        attempt.workflow_node_attempt_id == record.workflow_node_attempt_id
        and attempt.project_id == record.project_id
        and attempt.attempt_fingerprint == record.attempt_fingerprint
        and attempt.node_id == record.node_id
        and attempt.instance_key == record.instance_key
        and sha256(attempt.idempotency_key.encode()).hexdigest()
        == record.idempotency_key_digest
    )


def _validate_action(session: Session, record: ProviderTryAuditRecord) -> None:
    _reject_foreign_identity(
        session,
        project_id=record.project_id,
        action_id=record.action_id,
        call_id=record.call_id,
    )
    existing = session.exec(
        select(WorkflowEvent)
        .where(
            provider_event_predicate(),
            col(WorkflowEvent.project_id) == record.project_id,
            provider_identity("action_id") == record.action_id,
        )
        .order_by(col(WorkflowEvent.event_id))
        .limit(1)
    ).first()
    if existing is None:
        return
    if existing.event_metadata is None:
        raise ProviderAuditError
    previous = ProviderTryAuditRecord.model_validate_json(existing.event_metadata)
    if existing.project_id != previous.project_id or previous.model_dump(
        include=set(_ACTION_IDENTITY_FIELDS)
    ) != record.model_dump(include=set(_ACTION_IDENTITY_FIELDS)):
        raise ProviderAuditError


def _reject_invalid_metadata(session: Session, project_id: int) -> None:
    if (
        session.exec(
            select(col(WorkflowEvent.event_id))
            .where(
                provider_invalid_predicate(),
                col(WorkflowEvent.project_id) == project_id,
            )
            .limit(1)
        ).first()
        is not None
    ):
        raise ProviderAuditError


def _reject_foreign_identity(
    session: Session, *, project_id: int, action_id: str, call_id: str
) -> None:
    owner = col(WorkflowEvent.project_id)
    branches = [
        select(col(WorkflowEvent.event_id)).where(
            provider_event_predicate(),
            provider_identity(field) == identity,
            ownership,
        )
        for field, identity in (("action_id", action_id), ("call_id", call_id))
        for ownership in (owner < project_id, owner > project_id, owner.is_(None))
    ]
    collision = session.connection().execute(union_all(*branches).limit(1)).first()
    if collision is not None:
        raise ProviderAuditError


def _call_records(
    session: Session, project_id: int, call_id: str
) -> list[ProviderTryAuditRecord]:
    events = session.exec(
        select(WorkflowEvent)
        .where(
            provider_event_predicate(),
            col(WorkflowEvent.project_id) == project_id,
            provider_identity("call_id") == call_id,
        )
        .order_by(col(WorkflowEvent.event_id))
        .limit(_MAX_CALL_EVENT_ROWS + 1)
    ).all()
    if len(events) > _MAX_CALL_EVENT_ROWS:
        raise ProviderAuditError
    records: list[ProviderTryAuditRecord] = []
    for event in events:
        record = _event_record(event)
        if record.call_id != call_id:
            raise ProviderAuditError
        records.append(record)
    return records


def _event_record(event: WorkflowEvent) -> ProviderTryAuditRecord:
    if event.event_metadata is None:
        raise ProviderAuditError
    record = ProviderTryAuditRecord.model_validate_json(event.event_metadata)
    if event.project_id != record.project_id or (
        event.event_type == WorkflowEventType.PROVIDER_TRY_FINISHED
    ) != (record.finished_at is not None):
        raise ProviderAuditError
    return record


def _paired_records(
    records: list[ProviderTryAuditRecord],
) -> list[tuple[ProviderTryAuditRecord, ProviderTryAuditRecord | None]]:
    pairs: list[tuple[ProviderTryAuditRecord, ProviderTryAuditRecord | None]] = []
    for record in records:
        if _call_identity(record) != _call_identity(records[0]):
            raise ProviderAuditError
        if record.finished_at is None:
            if record.try_ordinal != len(pairs) + 1 or (
                pairs
                and (
                    pairs[-1][1] is None
                    or pairs[-1][1].disposition != "retry_scheduled"
                )
            ):
                raise ProviderAuditError
            pairs.append((record, None))
        else:
            if (
                not pairs
                or pairs[-1][1] is not None
                or _start_identity(pairs[-1][0]) != _start_identity(record)
            ):
                raise ProviderAuditError
            pairs[-1] = (pairs[-1][0], record)
    return pairs


def _terminal_summary(
    pairs: list[tuple[ProviderTryAuditRecord, ProviderTryAuditRecord | None]],
    *,
    expected_summary: ProviderFailureSummary | None = None,
) -> ProviderFailureSummary | None:
    if not pairs:
        return None
    first = pairs[0][0]
    terminal = pairs[-1][1]
    if terminal is None:
        return None
    sent_pairs = pairs
    if terminal.disposition == "not_sent":
        if len(pairs) <= 1:
            raise ProviderAuditError
        sent_pairs = pairs[:-1]
        termination_reason = terminal.termination_reason
    elif terminal.disposition == "exhausted":
        termination_reason = terminal.termination_reason
    elif (
        terminal.disposition == "retry_scheduled"
        and expected_summary is not None
        and expected_summary.termination_reason == "retry_budget_exhausted"
    ):
        termination_reason = expected_summary.termination_reason
    else:
        return None
    if termination_reason == "attempts_exhausted" and (
        len(sent_pairs) != first.max_attempts or terminal.http_status is None
    ):
        raise ProviderAuditError
    confirmed = [
        finish
        for _, finish in sent_pairs
        if finish is not None and finish.http_status in _TRANSIENT_STATUSES
    ]
    if not confirmed:
        raise ProviderAuditError
    status = confirmed[-1].http_status
    if status is None or termination_reason is None:
        raise ProviderAuditError
    return ProviderFailureSummary(
        reason="rate_limited"
        if status == HTTPStatus.TOO_MANY_REQUESTS
        else "unavailable",
        termination_reason=termination_reason,
        http_status=status,
        call_id=first.call_id,
        attempts=len(sent_pairs),
        max_attempts=first.max_attempts,
        retry_after_seconds=confirmed[-1].retry_after_seconds,
        manual_retry_requires_new_key=first.idempotency_key_digest is not None,
    )
