"""Provider-free capacity fitting through selection and transport boundaries."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from http import HTTPStatus
from typing import TYPE_CHECKING, Literal

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, col, select

import api
from cli.main import main
from models.core import UserStory, UserStoryDependency
from models.enums import StoryStatus, WorkflowEventType
from models.events import WorkflowEvent
from models.workflow import WorkflowTransitionReceipt
from repositories.workflow import WorkflowFactRepository
from services.contracts.sprint import SprintPlannerOutput
from services.story_sprint_selection import StorySprintSelectionRequest
from tests.services.test_story_sprint_selection import _build_application
from tests.workflow.planning_fixtures import (
    apply_current_dependencies,
    planning_decision,
    planning_guards,
    planning_output_int,
    record_and_accept_roadmap,
    record_and_accept_story,
    seed_accepted_backlog,
    select_for_sprint,
)
from tests.workflow.test_planning_transitions import _domain, _sprint_plan
from tests.workflow.test_superseded_story_dependencies import (
    _edge,
    _seed,
    _snapshot,
)
from workflow.contracts import NodeCategory
from workflow.definitions.product_discovery import accepted_current_spec
from workflow.fingerprints import canonical_hash
from workflow.requests import DecideSprintPlan, RecordSprintPlan

if TYPE_CHECKING:
    from sqlalchemy.engine import Engine

    from services.application import AgileForgeApplication

CAPACITY = 3
TOTAL_POINTS = 9


@pytest.fixture
def capacity_scope(engine: Engine) -> tuple[int, tuple[int, ...]]:
    """Three selected three-point Stories and a completed external prerequisite."""
    requirements = (
        "Plan the increment",
        "Validate the increment",
        "Deliver the increment",
        "Complete the prerequisite",
    )
    project_id = seed_accepted_backlog(engine, requirements=requirements)
    domain = _domain(engine)
    record_and_accept_roadmap(domain, project_id, requirements=requirements)
    story_ids = tuple(
        record_and_accept_story(
            engine,
            domain,
            project_id,
            requirement=requirement,
            spec_item_id=f"REQ.planning-{index}",
            idempotency_suffix=f"-fit-{index}",
        )[1]
        for index, requirement in enumerate(requirements, start=1)
    )
    first, second, third, external = story_ids
    for story_id in (first, second, third):
        select_for_sprint(engine, story_id)
    with Session(engine) as session:
        completed = session.get_one(UserStory, external)
        completed.status = StoryStatus.DONE
        session.add(completed)
        now = datetime.now(tz=UTC)
        session.add(
            UserStoryDependency(
                project_id=project_id,
                dependent_story_id=first,
                prerequisite_story_id=external,
                status="active",
                source="manual_review",
                confidence="reviewed",
                reason="First requires the completed external Story.",
                created_at=now,
                updated_at=now,
            )
        )
        session.commit()
    apply_current_dependencies(engine, domain, project_id, idempotency_key="fit-review")
    return project_id, story_ids


@pytest.fixture
def fit_application(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> AgileForgeApplication:
    """Use the same real application in API and CLI tests."""
    app = _build_application(engine)
    monkeypatch.setattr(api, "_application", lambda: app)
    return app


def _state(engine: Engine, project_id: int) -> dict[int, str]:
    with Session(engine) as session:
        snapshot = WorkflowFactRepository(session).load(project_id)
    return {story.story_id: story.sprint_selection_state for story in snapshot.stories}


def _counts(engine: Engine) -> tuple[int, int]:
    with Session(engine) as session:
        events = session.exec(
            select(WorkflowEvent).where(
                col(WorkflowEvent.event_type)
                == WorkflowEventType.STORY_SELECTION_CHANGED
            )
        ).all()
        receipts = session.exec(select(WorkflowTransitionReceipt)).all()
    return len(events), len(receipts)


@pytest.mark.usefixtures("fit_application")
def test_fit_keeps_reviewed_internal_prerequisite_before_its_dependent(
    engine: Engine,
) -> None:
    """Defer the higher-priority dependent when only its prerequisite fits."""
    scenario = _seed(engine, count=2)
    project_id = scenario.project_id
    dependent, prerequisite = scenario.story_ids
    _edge(engine, scenario, dependent, prerequisite)
    for story_id in scenario.story_ids:
        select_for_sprint(engine, story_id)
    apply_current_dependencies(
        engine, _domain(engine), project_id, idempotency_key="review-pair"
    )
    client = TestClient(api.app)
    path = f"/api/projects/{project_id}/sprint/capacity-fit"
    fit = client.get(path, params={"max_story_points": CAPACITY}).json()["data"]
    assert fit["status"] == "fit", fit
    assert [row["story_id"] for row in fit["recommended"]] == [prerequisite]
    assert [row["story_id"] for row in fit["deferred"]] == [dependent]
    applied = client.post(
        path,
        json={
            "max_story_points": CAPACITY,
            "expected_fingerprint": fit["fingerprint"],
            "actor": "operator",
            "idempotency_key": "fit-pair",
        },
    )
    assert applied.status_code == HTTPStatus.OK, applied.text
    assert _state(engine, project_id) == {
        prerequisite: "selected",
        dependent: "deferred",
    }


@pytest.mark.usefixtures("fit_application")
def test_fit_back_to_previously_reviewed_scope_requires_fresh_confirmation(
    engine: Engine,
) -> None:
    """Review A, review A+B, then fit back to A without reusing its review."""
    scenario = _seed(engine, count=2)
    project_id = scenario.project_id
    domain = _domain(engine)
    first, second = scenario.story_ids
    for story_id in scenario.story_ids:
        select_for_sprint(engine, story_id)
        apply_current_dependencies(
            engine, domain, project_id, idempotency_key=f"review-through-{story_id}"
        )
    reviewed = _snapshot(engine, scenario)
    prior = reviewed.story_dependency_reviews
    assert [review.selected_story_ids for review in prior] == [
        (first,),
        (first, second),
    ]
    client = TestClient(api.app)
    path = f"/api/projects/{project_id}/sprint/capacity-fit"
    fit = client.get(path, params={"max_story_points": CAPACITY}).json()["data"]
    assert [row["story_id"] for row in fit["recommended"]] == [first]
    body = {
        "max_story_points": CAPACITY,
        "expected_fingerprint": fit["fingerprint"],
        "actor": "operator",
        "idempotency_key": "fit-back",
    }
    assert client.post(path, json=body).status_code == HTTPStatus.OK
    current = _snapshot(engine, scenario)
    assert current.story_dependency_reviews == prior
    assert not any(story.sprint_candidate for story in current.stories)
    assert (
        current.stories[0].sprint_selection_event_id
        != reviewed.stories[0].sprint_selection_event_id
    )
    assert (
        planning_decision(
            domain.position(project_id), "planning.sprint.plan"
        ).reason_code
        == "STORY_DEPENDENCIES_UNREVIEWED"
    )
    apply_current_dependencies(
        engine, domain, project_id, idempotency_key="confirm-fit"
    )
    assert client.post(path, json=body).status_code == HTTPStatus.OK
    confirmed = _snapshot(engine, scenario)
    assert confirmed.story_dependency_reviews[:-1] == prior
    assert (
        confirmed.story_dependency_reviews[-1].source_fingerprint
        != prior[0].source_fingerprint
    )
    assert [
        story.story_id for story in confirmed.stories if story.sprint_candidate
    ] == [first]


@pytest.mark.usefixtures("fit_application")
@pytest.mark.parametrize("decision", [None, "feedback", "rejected"])
def test_open_sprint_draft_blocks_preview_and_previously_reviewed_apply(
    engine: Engine, decision: Literal["feedback", "rejected"] | None
) -> None:
    """A new draft must stay reviewable or revisable even after a stale Apply."""
    scenario = _seed(engine, count=2)
    project_id = scenario.project_id
    domain = _domain(engine)
    for story_id in scenario.story_ids:
        select_for_sprint(engine, story_id)
    apply_current_dependencies(
        engine, domain, project_id, idempotency_key="review-both"
    )
    client = TestClient(api.app)
    path = f"/api/projects/{project_id}/sprint/capacity-fit"
    params = {"max_story_points": CAPACITY}
    fit = client.get(path, params=params).json()["data"]
    assert fit["status"] == "fit"
    snapshot = _snapshot(engine, scenario)
    spec = accepted_current_spec(snapshot)
    assert spec is not None
    plan = SprintPlannerOutput.model_validate(
        {
            "sprint_goal": "Deliver the two reviewed Stories.",
            "selected_stories": [
                item
                for story in snapshot.stories
                for item in SprintPlannerOutput.model_validate(
                    _sprint_plan(story.story_id, spec_item_ids=story.spec_item_ids)
                ).selected_stories
            ],
        }
    )
    draft = domain.transition(
        RecordSprintPlan(
            **planning_guards(domain.position(project_id), "planning.sprint.plan"),
            idempotency_key="draft-after-preview",
            team_name="Capacity team",
            spec_version_id=spec.spec_version_id,
            spec_hash=spec.spec_hash,
            planner_output=plan,
        )
    )
    assert draft.ok, draft
    if decision:
        reviewed = domain.transition(
            DecideSprintPlan(
                **planning_guards(
                    domain.position(project_id), "planning.sprint.review"
                ),
                idempotency_key="review-draft",
                sprint_plan_artifact_id=planning_output_int(
                    draft, "sprint_plan_artifact_id"
                ),
                plan_fingerprint=str(draft.output["plan_fingerprint"]),
                decision=decision,
                rationale="Keep the reviewed scope and revise the plan.",
            )
        )
        assert reviewed.ok, reviewed
    before = _counts(engine)
    preview = client.get(path, params=params).json()["data"]
    applied = client.post(
        path,
        json={
            **params,
            "expected_fingerprint": fit["fingerprint"],
            "actor": "operator",
            "idempotency_key": "stale-after-draft",
        },
    )
    assert applied.status_code == HTTPStatus.CONFLICT, applied.text
    assert applied.json()["detail"]["errors"][0]["code"] == "SPRINT_CAPACITY_FIT_STALE"
    assert preview["status"] == "unavailable"
    assert _counts(engine) == before
    assert set(_state(engine, project_id).values()) == {"selected"}
    current = domain.position(project_id)
    if decision:
        assert (
            planning_decision(current, "planning.sprint.plan").reason_code
            == "SPRINT_PLAN_REVISION_REQUIRED"
        )
    else:
        assert (
            planning_decision(current, "planning.sprint.review").category
            is NodeCategory.WAITING
        )


def test_capacity_preview_and_explicit_apply_share_api_and_cli_authority(
    engine: Engine,
    capacity_scope: tuple[int, tuple[int, ...]],
    fit_application: AgileForgeApplication,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The read is inert, Apply defers the exact displayed IDs, and replay is inert."""
    project_id, (first, second, third, external) = capacity_scope
    client = TestClient(api.app)
    path = f"/api/projects/{project_id}/sprint/capacity-fit"
    original_counts = _counts(engine)
    response = client.get(path, params={"max_story_points": CAPACITY})
    assert response.status_code == HTTPStatus.OK, response.text
    fit = response.json()["data"]
    assert fit["status"] == "fit"
    assert fit["max_story_points"] == CAPACITY
    assert fit["selected_story_points"] == TOTAL_POINTS
    assert fit["recommended_story_points"] == CAPACITY
    assert [row["story_id"] for row in fit["recommended"]] == [first]
    assert [row["story_id"] for row in fit["deferred"]] == [second, third]
    empty = client.get(path, params={"max_story_points": 1}).json()["data"]
    assert (
        empty["status"],
        empty["recommended"],
        empty["recommended_story_points"],
    ) == (
        "empty",
        [],
        0,
    )
    assert [row["story_id"] for row in empty["deferred"]] == [first, second, third]
    assert (
        main(
            [
                "sprint",
                "capacity-fit",
                "--project-id",
                str(project_id),
                "--max-story-points",
                str(CAPACITY),
            ],
            application=fit_application,
        )
        == 0
    )
    captured = capsys.readouterr()
    assert json.loads(captured.out)["data"] == fit
    assert captured.err == ""
    assert _counts(engine) == original_counts

    fields = {
        "max_story_points": CAPACITY,
        "expected_fingerprint": fit["fingerprint"],
        "actor": "capacity-operator",
        "idempotency_key": "apply-exact-fit",
    }
    applied = client.post(path, json=fields)
    assert applied.status_code == HTTPStatus.OK, applied.text
    assert applied.json()["data"] == fit
    assert _state(engine, project_id) == {
        first: "selected",
        second: "deferred",
        third: "deferred",
        external: "unselected",
    }
    events, receipts = _counts(engine)
    # Each displayed Keep or Defer is one decision, plus the batch receipt.
    assert events == original_counts[0] + 3
    assert receipts == original_counts[1] + 4
    assert client.post(path, json=fields).json() == applied.json()
    assert (
        main(
            [
                "sprint",
                "apply-capacity-fit",
                "--project-id",
                str(project_id),
                "--max-story-points",
                str(CAPACITY),
                "--expected-fingerprint",
                fit["fingerprint"],
                "--actor",
                "capacity-operator",
                "--idempotency-key",
                "apply-exact-fit",
            ],
            application=fit_application,
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["data"] == fit
    conflicting = client.post(path, json={**fields, "actor": "someone-else"})
    assert conflicting.status_code == HTTPStatus.CONFLICT
    assert conflicting.json()["detail"]["errors"][0]["code"] == "IDEMPOTENCY_CONFLICT"
    assert _counts(engine) == (events, receipts)
    assert (
        client.get(path, params={"max_story_points": CAPACITY}).json()["data"]["status"]
        == "unavailable"
    )
    position = fit_application.position(project_id=project_id)
    assert not any(
        decision.node_id == "planning.sprint.plan"
        and decision.category is NodeCategory.AVAILABLE
        for decision in position.decisions
    )

    apply_current_dependencies(
        engine, _domain(engine), project_id, idempotency_key="fit-new-scope"
    )
    refreshed = client.get(path, params={"max_story_points": CAPACITY}).json()["data"]
    assert refreshed["status"] == "within_capacity"
    assert [row["story_id"] for row in refreshed["recommended"]] == [first]
    assert refreshed["deferred"] == []


@pytest.mark.usefixtures("fit_application")
@pytest.mark.parametrize("cycle", [False, True])
def test_invalid_dependency_evidence_is_explained_by_the_preview(
    engine: Engine,
    capacity_scope: tuple[int, tuple[int, ...]],
    cycle: bool,
) -> None:
    """Incomplete external prerequisites and cycles prevent a recommendation."""
    project_id, (_first, second, third, external) = capacity_scope
    with Session(engine) as session:
        if cycle:
            now = datetime.now(tz=UTC)
            session.add_all(
                [
                    UserStoryDependency(
                        project_id=project_id,
                        dependent_story_id=dependent,
                        prerequisite_story_id=prerequisite,
                        status="active",
                        source="manual_review",
                        confidence="reviewed",
                        reason="This test introduces a cycle.",
                        created_at=now,
                        updated_at=now,
                    )
                    for dependent, prerequisite in ((second, third), (third, second))
                ]
            )
        else:
            prerequisite_story = session.get_one(UserStory, external)
            prerequisite_story.status = StoryStatus.TO_DO
            session.add(prerequisite_story)
        session.commit()

    client = TestClient(api.app)
    path = f"/api/projects/{project_id}/sprint/capacity-fit"
    preview = client.get(path, params={"max_story_points": CAPACITY}).json()["data"]
    assert preview["status"] == "unavailable"
    assert preview["fingerprint"] is None
    assert preview["recommended"] == []
    assert preview["code"] == (
        "STORY_DEPENDENCY_CYCLE" if cycle else "STORY_DEPENDENCY_EXTERNAL_INCOMPLETE"
    )


@pytest.mark.usefixtures("fit_application")
def test_stale_fit_cannot_defer_any_story(
    engine: Engine,
    capacity_scope: tuple[int, tuple[int, ...]],
) -> None:
    """Changing readiness after preview blocks all writes, including receipts."""
    project_id, (_first, second, _third, _external) = capacity_scope
    client = TestClient(api.app)
    path = f"/api/projects/{project_id}/sprint/capacity-fit"
    fit = client.get(path, params={"max_story_points": CAPACITY}).json()["data"]
    with Session(engine) as session:
        story = session.get_one(UserStory, second)
        story.rank = "999"
        session.add(story)
        session.commit()
    original = _state(engine, project_id)
    original_counts = _counts(engine)
    rejected = client.post(
        path,
        json={
            "max_story_points": CAPACITY,
            "expected_fingerprint": fit["fingerprint"],
            "actor": "operator",
            "idempotency_key": "stale-fit",
        },
    )
    assert rejected.status_code == HTTPStatus.CONFLICT, rejected.text
    assert rejected.json()["detail"]["errors"][0]["code"] == "SPRINT_CAPACITY_FIT_STALE"
    assert _state(engine, project_id) == original
    assert _counts(engine) == original_counts


def test_conflict_on_second_deferral_rolls_back_first_deferral(
    engine: Engine,
    capacity_scope: tuple[int, tuple[int, ...]],
    fit_application: AgileForgeApplication,
) -> None:
    """A reserved key on a later Story cannot leave earlier writes committed."""
    project_id, (_first, _second, third, _external) = capacity_scope
    client = TestClient(api.app)
    path = f"/api/projects/{project_id}/sprint/capacity-fit"
    fit = client.get(path, params={"max_story_points": CAPACITY}).json()["data"]
    with Session(engine) as session:
        snapshot = WorkflowFactRepository(session).load(project_id)
        state = next(story for story in snapshot.stories if story.story_id == third)
    key = "conflicting-fit"
    existing = fit_application.apply_story_sprint_selection(
        StorySprintSelectionRequest(
            project_id=project_id,
            story_id=third,
            intent="select",
            expected_state_fingerprint=state.sprint_selection_state_fingerprint,
            idempotency_key=f"capacity-fit:{canonical_hash((key, third))}",
            actor="operator",
        )
    )
    assert existing["ok"] is True
    original = _state(engine, project_id)
    original_counts = _counts(engine)

    rejected = client.post(
        path,
        json={
            "max_story_points": CAPACITY,
            "expected_fingerprint": fit["fingerprint"],
            "actor": "operator",
            "idempotency_key": key,
        },
    )

    assert rejected.status_code == HTTPStatus.CONFLICT, rejected.text
    assert rejected.json()["detail"]["errors"][0]["code"] == "IDEMPOTENCY_CONFLICT"
    assert _state(engine, project_id) == original
    assert _counts(engine) == original_counts
