"""Project provider activity reads over the real audit and Node Attempt tables."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from http import HTTPStatus
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, select

import api
from models.core import Project
from models.enums import WorkflowEventType
from models.events import WorkflowEvent
from models.workflow import WorkflowNodeAttemptOwnership
from repositories.provider_attempts import ProviderAttemptAuditRepository
from repositories.workflow import WorkflowFactRepository
from services.application import AgileForgeApplication
from services.contracts.provider_retry import (
    ProviderRetryConfig,
    ProviderTryAuditRecord,
)
from tests.adapters.test_provider_retry_audit import _finish, _start
from tests.workflow.planning_fixtures import (
    record_and_accept_roadmap,
    record_and_accept_story,
    seed_accepted_backlog,
)
from tests.workflow.test_agentic_node_lifecycle import (
    CatalogRecipeRegistry,
    MutableClock,
)
from tests.workflow.test_attempt_ownership import (
    EVALUATED_AT,
    LEASE_SECONDS,
    NODE,
    _fail,
    _start_request,
    _system,
)
from workflow.attempt_ownership import bind_attempt_ownership
from workflow.definitions.planning import planning_graph
from workflow.domain import WorkflowDomain

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine

    from workflow.attempt_ownership import AttemptOwnershipGuard

_KEY = "owned-start"
_CANARY = "private-canary-from-event"
_LEASE_RENEWAL_INTERVAL_SECONDS = 40
_RETRY_DELAY_SECONDS = 4.0


@dataclass(frozen=True)
class _ActivitySystem:
    domain: WorkflowDomain
    app: AgileForgeApplication
    clock: MutableClock
    audit: ProviderAttemptAuditRepository
    guard: AttemptOwnershipGuard
    instance_key: str | None

    def start(
        self, *, call_id: str = "first-call", **overrides: object
    ) -> ProviderTryAuditRecord:
        """Capture the real host identity with a controlled audit clock."""
        return _start(
            self.guard.project_id,
            **(
                {
                    "action_id": f"node-attempt:{self.guard.attempt_id}",
                    "call_id": call_id,
                    "workflow_node_attempt_id": self.guard.attempt_id,
                    "attempt_fingerprint": self.guard.attempt_fingerprint,
                    "node_id": NODE,
                    "instance_key": self.instance_key,
                    "idempotency_key_digest": sha256(_KEY.encode()).hexdigest(),
                    "model_id": f"openrouter/{_CANARY}",
                    "max_attempts": 2,
                    "retry_config": ProviderRetryConfig(max_attempts=2),
                    "started_at": self.clock.now(),
                }
                | overrides
            ),
        )


@pytest.fixture
def activity(engine: Engine) -> _ActivitySystem:
    """Set up a real claimed Node Attempt without starting a provider."""
    domain, clock, _, request, _, guard = _system(engine)
    return _ActivitySystem(
        domain,
        AgileForgeApplication(workflow_domain=domain),
        clock,
        ProviderAttemptAuditRepository(engine),
        guard,
        request.target_instance_key,
    )


def test_parallel_story_commit_ends_live_send_and_backoff_authority(
    engine: Engine,
) -> None:
    """A different Story's commit invalidates the still-owned provider action."""
    requirements = ("Generate the first Story", "Generate the second Story")
    project_id = seed_accepted_backlog(engine, requirements=requirements)
    graph = planning_graph()
    clock = MutableClock(EVALUATED_AT)
    domain = WorkflowDomain(
        engine=engine,
        graph=graph,
        clock=clock,
        adk_recipe_registry=CatalogRecipeRegistry(graph.agentic_node_ids),
    )
    record_and_accept_roadmap(domain, project_id, requirements=requirements)
    node = "planning.story.generate"
    request = _start_request(
        domain,
        project_id,
        node,
        instance_key="backlog_item:PBI-000001",
        idempotency_key=_KEY,
    )
    started = domain.transition(request)
    assert started.ok, started
    attempt_id = started.output["attempt_id"]
    fingerprint = started.output["attempt_fingerprint"]
    assert isinstance(attempt_id, int)
    assert isinstance(fingerprint, str)
    guard = domain.claim_provider_attempt(
        project_id=project_id, attempt_id=attempt_id, attempt_fingerprint=fingerprint
    )
    app = AgileForgeApplication(workflow_domain=domain)
    audit = ProviderAttemptAuditRepository(engine)
    system = _ActivitySystem(
        domain, app, clock, audit, guard, request.target_instance_key
    )
    audit.append_started(system.start(node_id=node))
    waiting = system.start(call_id="backoff", node_id=node)
    audit.append_started(waiting)
    audit.append_finished(
        _finish(
            waiting,
            disposition="retry_scheduled",
            termination_reason=None,
            selected_delay_seconds=_RETRY_DELAY_SECONDS,
            next_eligible_retry_at=EVALUATED_AT + timedelta(seconds=5),
        )
    )
    clock.now_value += timedelta(seconds=2)
    before = app.provider_activity(project_id=project_id, idempotency_key=_KEY)
    assert before is not None
    assert [call.state for call in before.calls] == ["sending", "retry_scheduled"]
    record_and_accept_story(
        engine,
        domain,
        project_id,
        requirement=requirements[1],
        backlog_item_id="PBI-000002",
        spec_item_id="REQ.planning-2",
    )
    after = app.provider_activity(project_id=project_id, idempotency_key=_KEY)
    assert after is not None
    assert not after.settled
    assert [call.state for call in after.calls] == ["unknown", "unknown"]


def test_idle_and_terminal_polls_skip_workflow_fact_loading(
    activity: _ActivitySystem, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A projection with no live calls must not load the entire Project."""

    def unexpected_load(*_args: object, **_kwargs: object) -> None:
        message = "Inactive calls must not load the full Project."
        raise AssertionError(message)

    monkeypatch.setattr(WorkflowFactRepository, "load", unexpected_load)
    project_id = activity.guard.project_id
    idle = activity.app.provider_activity(project_id=project_id, idempotency_key=_KEY)
    assert idle is not None
    assert not idle.calls
    first = activity.start()
    activity.audit.append_started(first)
    activity.audit.append_finished(
        _finish(
            first,
            disposition="success",
            termination_reason=None,
            http_status=None,
            retry_classification=None,
        )
    )
    terminal = activity.app.provider_activity(
        project_id=project_id, idempotency_key=_KEY
    )
    assert terminal is not None
    assert terminal.calls[0].state == "terminal"


def test_activity_tracks_send_schedule_next_send_and_success(
    activity: _ActivitySystem,
) -> None:
    """A retry comes from a paired schedule, and its next send has its own ordinal."""
    project_id = activity.guard.project_id
    assert (
        snapshot := activity.app.provider_activity(
            project_id=project_id, idempotency_key=_KEY
        )
    )
    assert snapshot.calls == ()
    first = activity.start()
    activity.audit.append_started(first)
    snapshot = activity.app.provider_activity(
        project_id=project_id, idempotency_key=_KEY
    )
    assert snapshot is not None
    (entry,) = snapshot.calls
    assert (entry.state, entry.try_ordinal, entry.max_attempts) == ("sending", 1, 2)
    assert entry.next_eligible_retry_at is None

    eligible = EVALUATED_AT + timedelta(seconds=5)
    activity.audit.append_finished(
        _finish(
            first,
            disposition="retry_scheduled",
            termination_reason=None,
            selected_delay_seconds=_RETRY_DELAY_SECONDS,
            next_eligible_retry_at=eligible,
        )
    )
    activity.clock.now_value = EVALUATED_AT + timedelta(seconds=2)
    snapshot = activity.app.provider_activity(
        project_id=project_id, idempotency_key=_KEY
    )
    assert snapshot is not None
    (waiting,) = snapshot.calls
    assert waiting.state == "retry_scheduled"
    assert waiting.activity_id == entry.activity_id
    assert waiting.try_ordinal == 1
    assert waiting.selected_delay_seconds == _RETRY_DELAY_SECONDS
    assert waiting.next_eligible_retry_at == eligible

    activity.clock.now_value = eligible
    stale_schedule = activity.app.provider_activity(
        project_id=project_id, idempotency_key=_KEY
    )
    assert stale_schedule is not None
    assert stale_schedule.calls[0].state == "unknown"
    assert stale_schedule.calls[0].next_eligible_retry_at == eligible

    second = activity.start(try_ordinal=2)
    activity.audit.append_started(second)
    snapshot = activity.app.provider_activity(
        project_id=project_id, idempotency_key=_KEY
    )
    assert snapshot is not None
    assert [(call.state, call.try_ordinal) for call in snapshot.calls] == [
        ("sending", 2)
    ]

    activity.audit.append_finished(
        _finish(
            second,
            disposition="success",
            termination_reason=None,
            http_status=None,
            retry_classification=None,
        )
    )
    activity.clock.now_value += timedelta(seconds=1)
    snapshot = activity.app.provider_activity(
        project_id=project_id, idempotency_key=_KEY
    )
    assert snapshot is not None
    assert [(call.state, call.outcome) for call in snapshot.calls] == [
        ("terminal", "success")
    ]


@pytest.mark.parametrize(
    ("disposition", "classification", "status", "termination"),
    [
        ("exhausted", "rate_limited", 429, "attempts_exhausted"),
        ("cancelled", "cancelled", None, None),
        ("non_retryable", "non_retryable", 400, None),
    ],
)
def test_activity_preserves_paired_terminal_dispositions(
    activity: _ActivitySystem,
    disposition: str,
    classification: str,
    status: int | None,
    termination: str | None,
) -> None:
    """A completed physical call can be read before the agent action settles."""
    start = activity.start(
        max_attempts=1, retry_config=ProviderRetryConfig(max_attempts=1)
    )
    activity.audit.append_started(start)
    activity.audit.append_finished(
        _finish(
            start,
            disposition=disposition,
            retry_classification=classification,
            http_status=status,
            termination_reason=termination,
        )
    )
    activity.clock.now_value += timedelta(seconds=1)
    snapshot = activity.app.provider_activity(
        project_id=start.project_id, idempotency_key=_KEY
    )
    assert snapshot is not None
    (entry,) = snapshot.calls
    assert (entry.state, entry.outcome) == ("terminal", disposition)
    assert snapshot.settled is False
    if disposition == "exhausted":
        assert "Automatic retries stopped." in entry.message


def test_renewed_no_deadline_send_remains_active_then_expires(
    activity: _ActivitySystem,
) -> None:
    """Effective ownership keeps a long send truthful past its original lease."""
    start = activity.start()
    activity.audit.append_started(start)
    for _ in range(3):
        activity.clock.now_value += timedelta(seconds=_LEASE_RENEWAL_INTERVAL_SECONDS)
        activity.domain.renew_provider_attempt(activity.guard)
    snapshot = activity.app.provider_activity(
        project_id=start.project_id, idempotency_key=_KEY
    )
    assert snapshot is not None
    assert snapshot.calls[0].state == "sending"
    activity.clock.now_value += timedelta(seconds=LEASE_SECONDS)
    snapshot = activity.app.provider_activity(
        project_id=start.project_id, idempotency_key=_KEY
    )
    assert snapshot is not None
    assert snapshot.calls[0].state == "unknown"
    assert snapshot.calls[0].outcome is None

    replacement = activity.domain.transition(
        _start_request(
            activity.domain, start.project_id, NODE, idempotency_key="replacement"
        )
    )
    assert replacement.ok
    replacement_view = activity.app.provider_activity(
        project_id=start.project_id,
        idempotency_key="replacement",
    )
    assert replacement_view is not None
    assert replacement_view.calls == ()
    old_view = activity.app.provider_activity(
        project_id=start.project_id, idempotency_key=_KEY
    )
    assert old_view is not None
    assert old_view.settled
    assert old_view.calls[0].state == "unknown"


def test_missing_owner_does_not_keep_an_unfinished_call_active(
    activity: _ActivitySystem,
    engine: Engine,
) -> None:
    """An immutable lease alone cannot establish live send authority."""
    start = activity.start()
    activity.audit.append_started(start)
    with Session(engine) as session:
        owner = session.get(WorkflowNodeAttemptOwnership, activity.guard.attempt_id)
        assert owner is not None
        session.delete(owner)
        session.commit()
    snapshot = activity.app.provider_activity(
        project_id=start.project_id, idempotency_key=_KEY
    )
    assert snapshot is not None
    (entry,) = snapshot.calls
    assert (entry.state, entry.outcome) == ("unknown", None)


def test_settlement_ends_active_progress_even_with_incomplete_audit(
    activity: _ActivitySystem,
) -> None:
    """A settled action leaves its unmatched call outcome unknown."""
    start = activity.start()
    activity.audit.append_started(start)
    with bind_attempt_ownership(activity.guard):
        assert activity.domain.transition(_fail(start.project_id, activity.guard)).ok
    snapshot = activity.app.provider_activity(
        project_id=start.project_id, idempotency_key=_KEY
    )
    assert snapshot is not None
    assert snapshot.settled
    assert [(call.state, call.outcome) for call in snapshot.calls] == [
        ("unknown", None)
    ]


def test_http_activity_scopes_pairs_and_hides_audit_payload(
    activity: _ActivitySystem,
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Same-action pairs alone supply progress and audit strings stay private."""
    project_id = activity.guard.project_id
    with Session(engine) as session:
        foreign = Project(name="Separate activity Project")
        session.add(foreign)
        session.commit()
        assert foreign.project_id is not None
        foreign_project_id = foreign.project_id
    first = activity.start()
    second = activity.start(call_id="second-call")
    activity.audit.append_started(first)
    activity.audit.append_started(second)
    activity.audit.append_finished(
        _finish(
            second,
            disposition="success",
            termination_reason=None,
            http_status=None,
            retry_classification=None,
        )
    )
    # Foreign storage with the same call id cannot supply the first call's finish.
    with Session(engine) as session:
        session.add(
            WorkflowEvent(
                project_id=foreign_project_id,
                event_type=WorkflowEventType.PROVIDER_TRY_FINISHED,
                event_metadata=_finish(
                    first,
                    disposition="cancelled",
                    termination_reason=None,
                    http_status=None,
                    retry_classification="cancelled",
                ).model_dump_json(),
            )
        )
        session.commit()
    monkeypatch.setattr(api, "_application", lambda: activity.app)
    client = TestClient(api.app)
    headers = {"X-AgileForge-Activity-Key": _KEY}
    response = client.get(
        f"/api/projects/{project_id}/provider-activity", headers=headers
    )
    assert response.status_code == HTTPStatus.OK
    assert response.headers["Cache-Control"] == "no-store"
    calls = response.json()["data"]["calls"]
    assert [(item["state"], item["outcome"]) for item in calls] == [
        ("sending", None),
        ("terminal", "success"),
    ]
    assert _CANARY not in response.text
    assert _CANARY not in caplog.text
    assert "first-call" not in response.text
    assert first.request_fingerprint not in response.text

    foreign = client.get(
        f"/api/projects/{foreign_project_id}/provider-activity", headers=headers
    )
    assert foreign.status_code == HTTPStatus.OK
    assert foreign.json()["data"]["calls"] == []
    absent = client.get(
        f"/api/projects/{foreign_project_id + 999}/provider-activity", headers=headers
    )
    assert absent.status_code == HTTPStatus.NOT_FOUND


def test_activity_only_reads_and_releases_its_snapshot(
    activity: _ActivitySystem,
    engine: Engine,
) -> None:
    """A read releases its connection and leaves audit and ownership intact."""
    start = activity.start()
    activity.audit.append_started(start)
    checked_out: set[int] = set()

    def checkout(connection: object, *_args: object) -> None:
        checked_out.add(id(connection))

    def checkin(connection: object, *_args: object) -> None:
        checked_out.discard(id(connection))

    def facts() -> tuple[list[str], str]:
        with Session(engine) as session:
            rows = session.exec(select(WorkflowEvent)).all()
            owner = session.get(WorkflowNodeAttemptOwnership, activity.guard.attempt_id)
            assert owner is not None
            return [row.model_dump_json() for row in rows], owner.model_dump_json()

    before = facts()
    event.listen(engine, "checkout", checkout)
    event.listen(engine, "checkin", checkin)
    try:
        for _ in range(2):
            snapshot = activity.app.provider_activity(
                project_id=start.project_id, idempotency_key=_KEY
            )
            assert snapshot is not None
            assert snapshot.calls[0].state == "sending"
            assert checked_out == set()
        assert facts() == before
    finally:
        event.remove(engine, "checkout", checkout)
        event.remove(engine, "checkin", checkin)


def test_mismatched_attempt_finish_is_unknown(
    activity: _ActivitySystem,
    engine: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A same-call finish with conflicting identity never supplies an outcome."""
    start = activity.start()
    activity.audit.append_started(start)
    wrong_finish = _finish(
        start,
        disposition="success",
        termination_reason=None,
        http_status=None,
        retry_classification=None,
        attempt_fingerprint="b" * 64,
    )
    with Session(engine) as session:
        session.add(
            WorkflowEvent(
                project_id=start.project_id,
                event_type=WorkflowEventType.PROVIDER_TRY_FINISHED,
                event_metadata=wrong_finish.model_dump_json(),
            )
        )
        session.commit()
    snapshot = activity.app.provider_activity(
        project_id=start.project_id, idempotency_key=_KEY
    )
    assert snapshot is not None
    assert [(entry.state, entry.outcome) for entry in snapshot.calls] == [
        ("unknown", None)
    ]
    assert _CANARY not in snapshot.model_dump_json()
    assert _CANARY not in caplog.text
