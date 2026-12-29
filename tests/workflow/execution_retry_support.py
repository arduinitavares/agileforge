# tests/workflow/execution_retry_support.py
"""Shared synthetic execution lifecycle setup for retry and scope tests."""

from __future__ import annotations

from datetime import UTC, datetime
from functools import cache
from typing import TYPE_CHECKING, TypedDict

from sqlmodel import Session, col, select

from models.core import Task
from tests.conftest import fresh_test_engine
from tests.workflow.execution_fixtures import (
    _accept_and_start_sprint,
    seed_started_execution,
)
from tests.workflow.execution_templates import (
    committed_bytes,
    new_file_engine,
    restore_memory,
)
from tests.workflow.test_planning_transitions import _domain as _planning_domain
from tests.workflow.test_planning_transitions import _record_sprint_plan_draft
from workflow.clock import FixedClock
from workflow.definitions.execution import execution_graph
from workflow.domain import WorkflowDomain
from workflow.requests import (
    CloseSprint,
    CloseStory,
    CompleteTask,
    RecordPostSprintTriage,
    ReviewSprint,
)

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.engine import Engine

    from workflow.contracts import NodeDecision


EVALUATED_AT = datetime(2026, 8, 2, 12, tzinfo=UTC)


class _PositionGuards(TypedDict):
    project_id: int
    graph_version: str
    fact_fingerprint: str
    decision_fingerprint: str
    actor: str


def _domain(engine: Engine) -> WorkflowDomain:
    return WorkflowDomain(
        engine=engine,
        graph=execution_graph(),
        clock=FixedClock(now_value=EVALUATED_AT),
    )


def _decision(
    domain: WorkflowDomain,
    project_id: int,
    node_id: str,
    instance_key: str | None = None,
) -> NodeDecision:
    return next(
        item
        for item in domain.position(project_id).decisions
        if item.node_id == node_id and item.instance_key == instance_key
    )


def _guards(
    domain: WorkflowDomain,
    project_id: int,
    node_id: str,
    instance_key: str | None = None,
) -> _PositionGuards:
    position = domain.position(project_id)
    decision = next(
        item
        for item in position.decisions
        if item.node_id == node_id and item.instance_key == instance_key
    )
    return {
        "project_id": project_id,
        "graph_version": position.graph_version,
        "fact_fingerprint": position.fact_fingerprint,
        "decision_fingerprint": decision.decision_fingerprint,
        "actor": "operator@example.com",
    }


def _complete_task(
    domain: WorkflowDomain,
    project_id: int,
    task_id: int,
    *,
    idempotency_key: str = "complete-task",
) -> CompleteTask:
    return CompleteTask(
        **_guards(domain, project_id, "execution.task.complete", f"task:{task_id}"),
        instance_key=f"task:{task_id}",
        idempotency_key=idempotency_key,
        task_id=task_id,
        outcome_summary="Implemented execution graph.",
        artifact_refs=("workflow/definitions/execution.py",),
        acceptance_result="fully_met",
        checklist_result={"Run focused tests": "passed"},
    )


def _close_execution_sprint(  # noqa: PLR0913
    domain: WorkflowDomain,
    *,
    project_id: int,
    sprint_id: int,
    story_id: int,
    task_id: int,
    idempotency_suffix: str = "",
) -> str:
    """Complete one normalized single-Story Sprint through explicit close."""
    assert (
        domain.transition(
            _complete_task(
                domain,
                project_id,
                task_id,
                idempotency_key=f"complete-task{idempotency_suffix}",
            )
        ).ok
        is True
    )
    assert (
        domain.transition(
            CloseStory(
                **_guards(
                    domain, project_id, "execution.story.close", f"story:{story_id}"
                ),
                instance_key=f"story:{story_id}",
                idempotency_key=f"close-story{idempotency_suffix}",
                story_id=story_id,
                resolution="Completed",
                delivered="Execution graph delivered.",
                evidence="Focused tests pass.",
                known_gaps="None.",
            )
        ).ok
        is True
    )
    review_decision = _decision(
        domain,
        project_id,
        "execution.sprint.review",
        f"sprint:{sprint_id}",
    )
    review_fingerprint = next(
        ref.fingerprint
        for ref in review_decision.fact_references
        if ref.fact_type == "sprint_review"
    )
    assert (
        domain.transition(
            ReviewSprint(
                **_guards(
                    domain,
                    project_id,
                    "execution.sprint.review",
                    f"sprint:{sprint_id}",
                ),
                instance_key=f"sprint:{sprint_id}",
                idempotency_key=f"review-sprint{idempotency_suffix}",
                sprint_id=sprint_id,
                review_fingerprint=review_fingerprint,
            )
        ).ok
        is True
    )
    assert (
        domain.transition(
            CloseSprint(
                **_guards(
                    domain,
                    project_id,
                    "execution.sprint.close",
                    f"sprint:{sprint_id}",
                ),
                instance_key=f"sprint:{sprint_id}",
                idempotency_key=f"close-sprint{idempotency_suffix}",
                sprint_id=sprint_id,
                review_fingerprint=review_fingerprint,
            )
        ).ok
        is True
    )
    return review_fingerprint


def _complete_execution_sprint(
    engine: Engine,
) -> tuple[WorkflowDomain, int, int, int, int, str]:
    project_id, sprint_id, story_id, task_id = seed_started_execution(engine)
    domain = _domain(engine)
    review_fingerprint = _close_execution_sprint(
        domain,
        project_id=project_id,
        sprint_id=sprint_id,
        story_id=story_id,
        task_id=task_id,
    )
    return domain, project_id, sprint_id, story_id, task_id, review_fingerprint


@cache
def _closed_template() -> tuple[bytes, int, int, int, int, str]:
    """Build the shared closed history through the real transitions once."""
    with fresh_test_engine("sqlite:///:memory:") as source:
        _, project, sprint, story, task, review = _complete_execution_sprint(source)
        return committed_bytes(source), project, sprint, story, task, review


def copy_completed_sprint(
    engine: Engine,
) -> tuple[WorkflowDomain, int, int, int, int, str]:
    """Restore the committed close, leaving real triage and replay to the test."""
    data, project, sprint, story, task, review = _closed_template()
    restore_memory(engine, data)
    return _domain(engine), project, sprint, story, task, review


def completed_sprint_file(
    path: Path,
) -> tuple[Engine, WorkflowDomain, int, int, int, int, str]:
    """Give each retry its own new database, live domain and mutable state."""
    data, project, sprint, story, task, review = _closed_template()
    engine = new_file_engine(path, data)
    return engine, _domain(engine), project, sprint, story, task, review


def complete_fixture_story_sprint(
    engine: Engine, project_id: int, story_id: int
) -> int:
    """Retain a real accepted, started, closed and triaged Sprint for one Story."""
    domain = _planning_domain(engine)
    suffix = f"-completed-membership-{story_id}"
    binding = _record_sprint_plan_draft(
        engine,
        domain,
        project_id,
        story_id,
        team_name="Completed membership boundary team",
        idempotency_key=f"plan{suffix}",
        assert_empty_execution=False,
    )
    sprint_id = _accept_and_start_sprint(
        domain,
        project_id=project_id,
        plan_binding=binding,
        idempotency_suffix=suffix,
        engine=engine,
    )
    with Session(engine) as session:
        task_id = session.exec(
            select(col(Task.task_id)).where(Task.story_id == story_id)
        ).one()
        assert task_id is not None
    execution = _domain(engine)
    _close_execution_sprint(
        execution,
        project_id=project_id,
        sprint_id=sprint_id,
        story_id=story_id,
        task_id=task_id,
        idempotency_suffix=suffix,
    )
    _triage_execution_sprint(execution, project_id=project_id, sprint_id=sprint_id)
    return sprint_id


def _triage_execution_sprint(
    domain: WorkflowDomain,
    *,
    project_id: int,
    sprint_id: int,
) -> None:
    triaged = domain.transition(
        RecordPostSprintTriage(
            **_guards(
                domain,
                project_id,
                "execution.post_sprint_triage",
                f"sprint:{sprint_id}",
            ),
            instance_key=f"sprint:{sprint_id}",
            idempotency_key=f"triage-sprint-{sprint_id}",
            sprint_id=sprint_id,
            impact="none",
            canonical_payload={"summary": "No downstream change."},
        )
    )
    assert triaged.ok is True
