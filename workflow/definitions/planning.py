"""Pure Roadmap, Story, dependency, readiness, and Sprint planning rules."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from services.planning_lineage import (
    ArtifactLineageNode,
    PlanningLineageCode,
    PlanningLineageError,
    select_current_accepted_artifact,
    validate_artifact_lineage,
)
from services.story_rank import story_rank_is_valid
from workflow.contracts import (
    GRAPH_VERSION,
    STORY_REPLACEMENT_DELIVERED,
    Blocker,
    FactReference,
    InputField,
    RecommendationKind,
)
from workflow.definitions.backlog import (
    backlog_correction_in_progress,
    current_backlog_lineage,
)
from workflow.definitions.product_goal import lifecycle_is_quiescent
from workflow.execution_scope import retry_blocks_planning
from workflow.fingerprints import canonical_hash
from workflow.graph import (
    AgenticExecutionSpec,
    ChildGraphSpec,
    NodeRule,
    NodeSpec,
    RuleCategory,
    RuleEvaluation,
    WorkflowGraph,
)
from workflow.planning_integrity import (
    active_dependency_review_edges,
    current_dependency_closure,
    current_task_content_fingerprint,
    dependency_edges_have_cycle,
    dependency_review_fingerprint,
    historical_dependency_edges,
    is_terminal_external,
    selected_dependency_active_closure,
)
from workflow.sprint_lineage import (
    current_sprint_stream_artifacts as _current_sprint_stream_artifacts,
)
from workflow.sprint_lineage import (
    plan_has_matching_sprint_start as _plan_has_matching_sprint_start,
)
from workflow.sprint_lineage import (
    sprint_stream_lifecycle as _sprint_stream_lifecycle,
)

if TYPE_CHECKING:
    from datetime import datetime

    from workflow.facts import (
        BacklogItemFact,
        PhaseArtifactFact,
        PlanningArtifactFact,
        ProductGoalArtifactFact,
        SpecVersionFact,
        StoryDependencyFact,
        StoryFact,
        WorkflowFactSnapshot,
    )


@dataclass(frozen=True)
class _ArtifactState:
    latest: PlanningArtifactFact | None
    accepted: PlanningArtifactFact | None
    conflict: bool


@dataclass(frozen=True)
class _BacklogLineage:
    specification: SpecVersionFact | None
    goal: ProductGoalArtifactFact | None
    backlog: PhaseArtifactFact | None
    conflict: bool


def candidate_set_fingerprint(
    stories: tuple[StoryFact, ...],
    dependencies: tuple[StoryDependencyFact, ...],
) -> str:
    """Hash canonical current Story, dependency, and readiness facts."""
    scoped_dependencies = selected_dependency_active_closure(
        dependencies,
        (story.story_id for story in stories),
    )
    return canonical_hash(
        {
            "selected_scope_fingerprint": (
                story_dependency_source_fingerprint(stories) if stories else None
            ),
            "stories": [
                item.model_dump(mode="json", exclude={"sprint_ids"})
                for item in sorted(stories, key=lambda story: story.story_id)
            ],
            "dependencies": [
                item.model_dump(mode="json")
                for item in sorted(
                    scoped_dependencies,
                    key=lambda edge: (
                        edge.dependent_story_id,
                        edge.prerequisite_story_id,
                        edge.dependency_id,
                    ),
                )
            ],
        }
    )


def story_dependency_source_fingerprint(stories: tuple[StoryFact, ...]) -> str:
    """Return the canonical fingerprint already derived from durable authorities."""
    selected = tuple(
        item
        for item in stories
        if not item.is_superseded
        and item.structurally_eligible
        and item.sprint_selection_state == "selected"
    )
    fingerprints = {item.selected_scope_fingerprint for item in selected}
    if not selected or None in fingerprints or len(fingerprints) != 1:
        message = "Current selected Story scope fingerprint is missing or conflicting."
        raise ValueError(message)
    return next(item for item in fingerprints if item is not None)


def readiness_fingerprint(stories: tuple[StoryFact, ...]) -> str:
    """Hash exact mutable Story planning metadata before repair."""
    return canonical_hash(
        [
            {
                "story_id": item.story_id,
                "story_points": item.story_points,
                "rank": item.rank,
                "sprint_candidate": item.sprint_candidate,
                "readiness_blockers": item.readiness_blockers,
            }
            for item in sorted(stories, key=lambda story: story.story_id)
            if not item.is_superseded
        ]
    )


def _blocked(reason: str, message: str) -> tuple[RuleEvaluation, ...]:
    return (
        RuleEvaluation(
            RuleCategory.BLOCKED,
            reason,
            blockers=(Blocker(code=reason, message=message),),
        ),
    )


def _accepted_backlog(snapshot: WorkflowFactSnapshot) -> _BacklogLineage:
    current = current_backlog_lineage(snapshot)
    return _BacklogLineage(
        specification=current.specification,
        goal=current.goal,
        backlog=current.backlog,
        conflict=current.conflict,
    )


def _artifact_matches_lineage(
    artifact: PlanningArtifactFact,
    lineage: _BacklogLineage,
    *,
    roadmap: PlanningArtifactFact | None = None,
) -> bool:
    if not _artifact_matches_backlog_lineage(artifact, lineage):
        return False
    backlog = lineage.backlog
    if backlog is None:
        return False
    if roadmap is None:
        return (
            artifact.source_artifact_id == backlog.artifact_id
            and artifact.source_fingerprint == backlog.artifact_fingerprint
        )
    return (
        artifact.source_artifact_id == roadmap.artifact_id
        and artifact.source_fingerprint == roadmap.artifact_fingerprint
        and artifact.roadmap_artifact_id == roadmap.artifact_id
        and artifact.roadmap_artifact_fingerprint == roadmap.artifact_fingerprint
    )


def _artifact_matches_backlog_lineage(
    artifact: PlanningArtifactFact,
    lineage: _BacklogLineage,
) -> bool:
    """Match the exact Backlog root while allowing a Story's Roadmap to change."""
    backlog = lineage.backlog
    if lineage.specification is None or backlog is None:
        return False
    return not (
        artifact.backlog_artifact_id != backlog.artifact_id
        or artifact.backlog_artifact_fingerprint != backlog.artifact_fingerprint
    )


def _roadmap_replacement_story_successor(
    latest: PlanningArtifactFact,
    lineage: _BacklogLineage,
    roadmap: PlanningArtifactFact,
    backlog_item_reference: FactReference,
    instance_key: str,
) -> RuleEvaluation | None:
    if latest.status != "accepted" or not _artifact_matches_backlog_lineage(
        latest, lineage
    ):
        return None
    if (
        latest.roadmap_artifact_id is None
        or latest.roadmap_artifact_id == roadmap.artifact_id
        or latest.source_artifact_id != latest.roadmap_artifact_id
        or latest.source_fingerprint != latest.roadmap_artifact_fingerprint
    ):
        return None
    return RuleEvaluation(
        RuleCategory.AVAILABLE,
        "STORY_GENERATION_REQUIRED",
        instance_key=instance_key,
        fact_references=(
            *_lineage_references(lineage),
            _artifact_reference(roadmap),
            backlog_item_reference,
            _artifact_reference(latest),
        ),
    )


def _lineage_references(lineage: _BacklogLineage) -> tuple[FactReference, ...]:
    if lineage.specification is None or lineage.goal is None or lineage.backlog is None:
        return ()
    return (
        FactReference(
            fact_type="backlog",
            fact_id=str(lineage.backlog.artifact_id),
            fingerprint=lineage.backlog.artifact_fingerprint,
        ),
        FactReference(
            fact_type="product_goal",
            fact_id=str(lineage.goal.product_goal_artifact_id),
            fingerprint=lineage.goal.content_fingerprint,
        ),
        FactReference(
            fact_type="specification",
            fact_id=str(lineage.specification.spec_version_id),
            fingerprint=lineage.specification.spec_hash,
        ),
    )


def _artifact_state(  # noqa: PLR0911
    snapshot: WorkflowFactSnapshot,
    artifact_type: Literal["roadmap", "story", "sprint_plan"],
    *,
    backlog_item_id: str | None = None,
) -> _ArtifactState:
    lineage = _accepted_backlog(snapshot)
    backlog = lineage.backlog
    specification = lineage.specification
    retired_streams = {
        item.sprint_plan_stream_id
        for item in snapshot.planning_artifacts
        if item.artifact_type == "sprint_plan" and item.status == "retired"
    }
    artifacts = tuple(
        item
        for item in snapshot.planning_artifacts
        if item.artifact_type == artifact_type
        and (
            artifact_type != "sprint_plan"
            or item.sprint_plan_stream_id not in retired_streams
        )
        and (backlog_item_id is None or item.backlog_item_id == backlog_item_id)
        and (
            (
                artifact_type == "sprint_plan"
                and specification is not None
                and item.spec_version_id == specification.spec_version_id
                and item.spec_hash == specification.spec_hash
            )
            or (
                artifact_type != "sprint_plan"
                and backlog is not None
                and item.backlog_artifact_id == backlog.artifact_id
                and item.backlog_artifact_fingerprint == backlog.artifact_fingerprint
            )
        )
    )
    if not artifacts:
        return _ArtifactState(latest=None, accepted=None, conflict=False)
    if artifact_type == "sprint_plan":
        if specification is None:
            return _ArtifactState(latest=None, accepted=None, conflict=True)
        try:
            artifacts = _current_sprint_stream_artifacts(
                snapshot,
                artifacts,
                spec_identity=(
                    specification.spec_version_id,
                    specification.spec_hash,
                ),
            )
        except PlanningLineageError:
            return _ArtifactState(latest=None, accepted=None, conflict=True)
    chain_keys = {
        (
            item.backlog_artifact_id,
            item.backlog_artifact_fingerprint,
        )
        if artifact_type == "roadmap"
        else (
            item.backlog_artifact_id,
            item.backlog_item_id,
        )
        if artifact_type == "story"
        else (
            item.spec_version_id,
            item.spec_hash,
            item.sprint_plan_stream_id,
        )
        for item in artifacts
    }
    if len(chain_keys) != 1:
        return _ArtifactState(latest=None, accepted=None, conflict=True)
    chain_key = next(iter(chain_keys))
    nodes = tuple(
        ArtifactLineageNode(
            artifact_id=item.artifact_id,
            chain_key=chain_key,
            version_number=item.version_number,
            supersedes_artifact_id=item.supersedes_artifact_id,
            decision=(
                "accepted"
                if item.status in {"accepted", "superseded"}
                else item.status
                if item.status in {"feedback", "rejected"}
                else None
            ),
        )
        for item in artifacts
    )
    try:
        validate_artifact_lineage(nodes)
    except PlanningLineageError:
        return _ArtifactState(latest=None, accepted=None, conflict=True)
    parent_ids = {
        item.supersedes_artifact_id
        for item in artifacts
        if item.supersedes_artifact_id is not None
    }
    latest_items = tuple(
        item for item in artifacts if item.artifact_id not in parent_ids
    )
    if len(latest_items) != 1:
        return _ArtifactState(latest=None, accepted=None, conflict=True)
    accepted: PlanningArtifactFact | None = None
    try:
        accepted_id = select_current_accepted_artifact(
            nodes,
            chain_key=chain_key,
        ).artifact_id
        accepted = next(item for item in artifacts if item.artifact_id == accepted_id)
    except PlanningLineageError as error:
        if error.code is not PlanningLineageCode.ACCEPTED_LEAF_MISSING:
            return _ArtifactState(latest=None, accepted=None, conflict=True)
    return _ArtifactState(
        latest=latest_items[0],
        accepted=accepted,
        conflict=False,
    )


def _artifact_reference(artifact: PlanningArtifactFact) -> FactReference:
    return FactReference(
        fact_type=artifact.artifact_type,
        fact_id=str(artifact.artifact_id),
        fingerprint=artifact.artifact_fingerprint,
    )


def _roadmap_current_evaluation(
    latest: PlanningArtifactFact | None,
    lineage: _BacklogLineage,
) -> tuple[RuleEvaluation, ...]:
    references = _lineage_references(lineage)
    if latest is None:
        return (
            RuleEvaluation(
                RuleCategory.AVAILABLE,
                "ROADMAP_GENERATION_REQUIRED",
                fact_references=references,
            ),
        )
    if not _artifact_matches_lineage(latest, lineage):
        return (RuleEvaluation(RuleCategory.INVALID, "ROADMAP_ARTIFACT_STALE"),)
    if latest.status == "pending_review":
        return (RuleEvaluation(RuleCategory.SATISFIED, "ROADMAP_REVIEW_PENDING"),)
    if latest.status in {"rejected", "feedback"}:
        return (
            RuleEvaluation(
                RuleCategory.AVAILABLE,
                "ROADMAP_REVISION_REQUIRED",
                fact_references=(*references, _artifact_reference(latest)),
                recommendation_kind=RecommendationKind.RECOVERY,
            ),
        )
    return (
        RuleEvaluation(
            RuleCategory.AVAILABLE,
            "ROADMAP_CORRECTION_AVAILABLE",
            fact_references=(*references, _artifact_reference(latest)),
            recommendation_kind=RecommendationKind.OPTIONAL_REENTRY,
        ),
    )


def _roadmap_generate_rule(
    snapshot: WorkflowFactSnapshot,
    _evaluated_at: datetime,
) -> tuple[RuleEvaluation, ...]:
    lineage = _accepted_backlog(snapshot)
    if lineage.conflict:
        return (RuleEvaluation(RuleCategory.INVALID, "WORKFLOW_FACT_CONFLICT"),)
    if lineage.specification is None:
        return _blocked(
            "ACCEPTED_CURRENT_SPECIFICATION_REQUIRED",
            "Roadmap generation requires the accepted current Specification.",
        )
    backlog = lineage.backlog
    if backlog is None:
        return _blocked(
            "ACCEPTED_CURRENT_BACKLOG_REQUIRED",
            "Roadmap generation requires the accepted current Backlog.",
        )
    state = _artifact_state(snapshot, "roadmap")
    if state.conflict:
        return (RuleEvaluation(RuleCategory.INVALID, "WORKFLOW_FACT_CONFLICT"),)
    return _roadmap_current_evaluation(state.latest, lineage)


def _roadmap_review_rule(
    snapshot: WorkflowFactSnapshot,
    _evaluated_at: datetime,
) -> tuple[RuleEvaluation, ...]:
    state = _artifact_state(snapshot, "roadmap")
    if state.conflict:
        return (RuleEvaluation(RuleCategory.INVALID, "WORKFLOW_FACT_CONFLICT"),)
    if state.latest is None or state.latest.status != "pending_review":
        return (RuleEvaluation(RuleCategory.SATISFIED, "ROADMAP_REVIEW_NOT_PENDING"),)
    lineage = _accepted_backlog(snapshot)
    if lineage.conflict:
        return (RuleEvaluation(RuleCategory.INVALID, "WORKFLOW_FACT_CONFLICT"),)
    if not _artifact_matches_lineage(state.latest, lineage):
        return (RuleEvaluation(RuleCategory.INVALID, "ROADMAP_REVIEW_SOURCE_STALE"),)
    return (
        RuleEvaluation(
            RuleCategory.WAITING,
            "ROADMAP_REVIEW_REQUIRED",
            fact_references=(
                *_lineage_references(lineage),
                _artifact_reference(state.latest),
            ),
        ),
    )


def _accepted_current_roadmap(
    snapshot: WorkflowFactSnapshot,
) -> tuple[PlanningArtifactFact | None, bool]:
    lineage = _accepted_backlog(snapshot)
    state = _artifact_state(snapshot, "roadmap")
    if lineage.conflict or state.conflict:
        return None, True
    roadmap = state.accepted
    if (
        lineage.backlog is None
        or roadmap is None
        or not _artifact_matches_lineage(roadmap, lineage)
    ):
        return None, False
    return roadmap, False


def _current_backlog_items(
    snapshot: WorkflowFactSnapshot,
) -> tuple[BacklogItemFact, ...]:
    lineage = _accepted_backlog(snapshot)
    backlog = lineage.backlog
    if lineage.conflict or backlog is None:
        return ()
    return tuple(
        sorted(
            (
                item
                for item in snapshot.backlog_items
                if item.backlog_artifact_id == backlog.artifact_id
                and item.backlog_artifact_fingerprint == backlog.artifact_fingerprint
            ),
            key=lambda item: item.backlog_item_id,
        )
    )


def _delivered_story_units(
    snapshot: WorkflowFactSnapshot,
) -> set[tuple[int | None, str | None]]:
    """Find live rows that acceptance would replace in each exact Story chain."""
    completed_sprints = {
        sprint.sprint_id for sprint in snapshot.sprints if sprint.status == "completed"
    }
    delivered_artifacts = {
        story.source_story_artifact_id
        for story in snapshot.stories
        if not story.is_superseded and completed_sprints.intersection(story.sprint_ids)
    }
    return {
        (artifact.backlog_artifact_id, artifact.backlog_item_id)
        for artifact in snapshot.planning_artifacts
        if artifact.artifact_type == "story"
        and artifact.status in {"accepted", "superseded"}
        and artifact.artifact_id in delivered_artifacts
    }


def _story_delivery_lock_evaluation(
    artifact: PlanningArtifactFact, *, instance_key: str
) -> RuleEvaluation:
    lock = STORY_REPLACEMENT_DELIVERED
    return RuleEvaluation(
        RuleCategory.BLOCKED,
        lock.code.value,
        instance_key=instance_key,
        blockers=(Blocker(code=lock.code.value, message=lock.message),),
        fact_references=(_artifact_reference(artifact),),
    )


def _story_generate_rule(  # noqa: C901
    snapshot: WorkflowFactSnapshot,
    _evaluated_at: datetime,
) -> tuple[RuleEvaluation, ...]:
    roadmap, conflict = _accepted_current_roadmap(snapshot)
    if conflict:
        return (RuleEvaluation(RuleCategory.INVALID, "WORKFLOW_FACT_CONFLICT"),)
    if roadmap is None:
        return _blocked(
            "ACCEPTED_ROADMAP_REQUIRED",
            "Story generation requires the accepted current Roadmap.",
        )
    lineage = _accepted_backlog(snapshot)
    backlog_items = _current_backlog_items(snapshot)
    if not backlog_items:
        return (RuleEvaluation(RuleCategory.INVALID, "BACKLOG_ITEMS_MISSING"),)
    delivered_units = _delivered_story_units(snapshot)
    evaluations: list[RuleEvaluation] = []
    for backlog_item in backlog_items:
        backlog_item_id = backlog_item.backlog_item_id
        instance_key = f"backlog_item:{backlog_item_id}"
        state = _artifact_state(
            snapshot,
            "story",
            backlog_item_id=backlog_item_id,
        )
        backlog_item_reference = FactReference(
            fact_type="backlog_item",
            fact_id=backlog_item_id,
            fingerprint=backlog_item.item_fingerprint,
        )
        if state.conflict:
            evaluations.append(
                RuleEvaluation(
                    RuleCategory.INVALID,
                    "WORKFLOW_FACT_CONFLICT",
                    instance_key=instance_key,
                )
            )
            continue
        latest = state.latest
        if latest is not None:
            if (backlog_item.backlog_artifact_id, backlog_item_id) in delivered_units:
                evaluations.append(
                    _story_delivery_lock_evaluation(latest, instance_key=instance_key)
                )
            elif not _artifact_matches_lineage(latest, lineage, roadmap=roadmap):
                replacement_successor = _roadmap_replacement_story_successor(
                    latest,
                    lineage,
                    roadmap,
                    backlog_item_reference,
                    instance_key,
                )
                evaluations.append(
                    replacement_successor
                    or RuleEvaluation(
                        RuleCategory.INVALID,
                        "STORY_ARTIFACT_STALE",
                        instance_key=instance_key,
                    )
                )
            elif latest.status in {"rejected", "feedback"}:
                evaluations.append(
                    RuleEvaluation(
                        RuleCategory.AVAILABLE,
                        "STORY_REVISION_REQUIRED",
                        instance_key=instance_key,
                        fact_references=(
                            *_lineage_references(lineage),
                            _artifact_reference(roadmap),
                            backlog_item_reference,
                            _artifact_reference(latest),
                        ),
                        recommendation_kind=RecommendationKind.RECOVERY,
                    )
                )
            elif latest.status == "accepted":
                evaluations.append(
                    RuleEvaluation(
                        RuleCategory.AVAILABLE,
                        "STORY_CORRECTION_AVAILABLE",
                        instance_key=instance_key,
                        fact_references=(
                            *_lineage_references(lineage),
                            _artifact_reference(roadmap),
                            backlog_item_reference,
                            _artifact_reference(latest),
                        ),
                        recommendation_kind=RecommendationKind.OPTIONAL_REENTRY,
                    )
                )
            continue
        evaluations.append(
            RuleEvaluation(
                RuleCategory.AVAILABLE,
                "STORY_GENERATION_REQUIRED",
                instance_key=instance_key,
                fact_references=(
                    *_lineage_references(lineage),
                    _artifact_reference(roadmap),
                    backlog_item_reference,
                ),
            )
        )
    return tuple(evaluations)


def _story_review_rule(
    snapshot: WorkflowFactSnapshot,
    _evaluated_at: datetime,
) -> tuple[RuleEvaluation, ...]:
    roadmap, roadmap_conflict = _accepted_current_roadmap(snapshot)
    lineage = _accepted_backlog(snapshot)
    delivered_units = _delivered_story_units(snapshot)
    current_item_ids = {
        item.backlog_item_id for item in _current_backlog_items(snapshot)
    }
    evaluations: list[RuleEvaluation] = []
    backlog_item_ids = sorted(
        {
            item.backlog_item_id
            for item in snapshot.planning_artifacts
            if item.artifact_type == "story" and item.backlog_item_id is not None
        }
    )
    for backlog_item_id in backlog_item_ids:
        instance_key = f"backlog_item:{backlog_item_id}"
        state = _artifact_state(snapshot, "story", backlog_item_id=backlog_item_id)
        latest = state.latest
        if state.conflict or roadmap_conflict or lineage.conflict:
            evaluations.append(
                RuleEvaluation(
                    RuleCategory.INVALID,
                    "WORKFLOW_FACT_CONFLICT",
                    instance_key=instance_key,
                )
            )
            continue
        if latest is None or latest.status != "pending_review":
            continue
        if (
            roadmap is None
            or not _artifact_matches_lineage(latest, lineage, roadmap=roadmap)
            or backlog_item_id not in current_item_ids
        ):
            evaluations.append(
                RuleEvaluation(
                    RuleCategory.INVALID,
                    "STORY_REVIEW_SOURCE_STALE",
                    instance_key=instance_key,
                )
            )
        elif (latest.backlog_artifact_id, backlog_item_id) in delivered_units:
            evaluations.append(
                _story_delivery_lock_evaluation(latest, instance_key=instance_key)
            )
        else:
            evaluations.append(
                RuleEvaluation(
                    RuleCategory.WAITING,
                    "STORY_REVIEW_REQUIRED",
                    instance_key=instance_key,
                    fact_references=(
                        *_lineage_references(lineage),
                        _artifact_reference(roadmap),
                        _artifact_reference(latest),
                    ),
                )
            )
    return tuple(evaluations) or (
        RuleEvaluation(RuleCategory.SATISFIED, "STORY_REVIEW_NOT_PENDING"),
    )


def _candidate_stories(snapshot: WorkflowFactSnapshot) -> tuple[StoryFact, ...]:
    return tuple(
        sorted(
            (
                item
                for item in snapshot.stories
                if not item.is_superseded and item.sprint_candidate
            ),
            key=lambda item: item.story_id,
        )
    )


def _is_current_planning_story(
    snapshot: WorkflowFactSnapshot,
    story: StoryFact,
) -> bool:
    """Exclude completed-Sprint membership without clearing human intent."""
    completed_sprint_ids = {
        sprint.sprint_id for sprint in snapshot.sprints if sprint.status == "completed"
    }
    return not any(sprint_id in completed_sprint_ids for sprint_id in story.sprint_ids)


def selected_scope_stories(snapshot: WorkflowFactSnapshot) -> tuple[StoryFact, ...]:
    """Return the current eligible human-selected Story scope."""
    return tuple(
        sorted(
            (
                item
                for item in snapshot.stories
                if not item.is_superseded
                and item.structurally_eligible
                and item.sprint_selection_state == "selected"
                and _is_current_planning_story(snapshot, item)
            ),
            key=lambda item: item.story_id,
        )
    )


def dependency_review_lifecycle_locked(snapshot: WorkflowFactSnapshot) -> bool:
    """Keep dependency review immutable until every prior Sprint is triaged."""
    sprints_by_id = {item.sprint_id: item for item in snapshot.sprints}
    triaged_sprint_ids = {item.sprint_id for item in snapshot.post_sprint_triage}
    if any(item.status == "active" for item in snapshot.sprints):
        return True
    if retry_blocks_planning(snapshot):
        return True
    if any(
        item.status == "completed" and item.sprint_id not in triaged_sprint_ids
        for item in snapshot.sprints
    ):
        return True
    return any(
        item.status == "accepted"
        and (
            item.activated_sprint_id is None
            or (sprint := sprints_by_id.get(item.activated_sprint_id)) is None
            or sprint.status == "planned"
        )
        for item in snapshot.planning_artifacts
        if item.artifact_type == "sprint_plan"
    )


def _selected_intent_stories(snapshot: WorkflowFactSnapshot) -> tuple[StoryFact, ...]:
    return tuple(
        sorted(
            (
                item
                for item in snapshot.stories
                if not item.is_superseded
                and item.sprint_selection_state == "selected"
                and "STORY_SUPERSEDED" not in item.readiness_blockers
                and _is_current_planning_story(snapshot, item)
            ),
            key=lambda item: item.story_id,
        )
    )


def _story_lineage_problem(
    snapshot: WorkflowFactSnapshot,
    stories: tuple[StoryFact, ...],
) -> RuleEvaluation | None:
    roadmap, conflict = _accepted_current_roadmap(snapshot)
    lineage = _accepted_backlog(snapshot)
    if conflict or lineage.conflict:
        return RuleEvaluation(RuleCategory.INVALID, "WORKFLOW_FACT_CONFLICT")
    specification = lineage.specification
    backlog = lineage.backlog
    if roadmap is None or specification is None or backlog is None:
        return RuleEvaluation(RuleCategory.INVALID, "STORY_PLANNING_LINEAGE_STALE")
    backlog_item_ids = {
        item.backlog_item_id for item in _current_backlog_items(snapshot)
    }
    artifacts = {
        item.artifact_id: item
        for item in snapshot.planning_artifacts
        if item.artifact_type == "story"
    }
    for story in stories:
        artifact = (
            None
            if story.story_artifact_id is None
            else artifacts.get(story.story_artifact_id)
        )
        if not story.content_accepted:
            continue
        if (
            artifact is None
            or story.source_story_item_id not in artifact.story_item_ids
            or artifact.backlog_item_id not in backlog_item_ids
            or story.accepted_spec_version_id != specification.spec_version_id
            or story.accepted_spec_hash != specification.spec_hash
            or story.source_story_artifact_id != artifact.artifact_id
            or story.source_story_artifact_fingerprint != artifact.artifact_fingerprint
            or story.backlog_artifact_id != backlog.artifact_id
            or story.backlog_artifact_fingerprint != backlog.artifact_fingerprint
            or story.roadmap_artifact_id != roadmap.artifact_id
            or story.roadmap_artifact_fingerprint != roadmap.artifact_fingerprint
            or _artifact_state(
                snapshot,
                "story",
                backlog_item_id=artifact.backlog_item_id,
            ).accepted
            != artifact
            or not _artifact_matches_lineage(artifact, lineage, roadmap=roadmap)
        ):
            return RuleEvaluation(
                RuleCategory.INVALID,
                "STORY_PLANNING_LINEAGE_STALE",
            )
    return None


def _dependency_review_evaluation(  # noqa: PLR0911
    snapshot: WorkflowFactSnapshot,
    stories: tuple[StoryFact, ...],
    *,
    proposals_actionable: bool = False,
) -> RuleEvaluation:
    source = story_dependency_source_fingerprint(stories)
    completed_story_ids = frozenset(
        story.story_id
        for story in snapshot.stories
        if not _is_current_planning_story(snapshot, story)
    )
    dependency_problem = _dependency_problem(
        stories,
        snapshot.stories,
        snapshot.story_dependencies,
        completed_story_ids=completed_story_ids,
    )
    if dependency_problem is not None:
        category, reason = dependency_problem
        if reason == "STORY_DEPENDENCY_SUPERSEDED_ENDPOINT" or (
            proposals_actionable and reason == "STORY_DEPENDENCIES_UNREVIEWED"
        ):
            return _dependency_review_required(
                snapshot,
                source,
                blockers=(
                    Blocker(
                        code=reason,
                        message=(
                            "Selected Story scope retains a superseded prerequisite "
                            "that requires human reconciliation."
                            if reason == "STORY_DEPENDENCY_SUPERSEDED_ENDPOINT"
                            else "Selected Story scope contains proposed dependencies "
                            "that require approval or exclusion."
                        ),
                    ),
                ),
            )
        return RuleEvaluation(
            category,
            reason,
            blockers=(
                Blocker(
                    code=reason,
                    message="Selected Story dependency semantics are not safe.",
                ),
            ),
        )
    selected_story_ids = tuple(item.story_id for item in stories)
    matching = tuple(
        item
        for item in snapshot.story_dependency_reviews
        if item.source_fingerprint == source
        and item.selected_story_ids == selected_story_ids
    )
    if len(matching) > 1:
        return RuleEvaluation(RuleCategory.INVALID, "WORKFLOW_FACT_CONFLICT")
    if matching:
        review = matching[0]
        try:
            selected_ids = {story.story_id for story in stories}
            current_edges = active_dependency_review_edges(
                edge
                for edge in snapshot.story_dependencies
                if edge.dependent_story_id in selected_ids
            )
        except ValueError:
            return RuleEvaluation(
                RuleCategory.INVALID,
                "STORY_DEPENDENCY_REVIEW_STALE",
            )
        if (
            review.reviewed_edges != current_edges
            or review.dependency_fingerprint
            != dependency_review_fingerprint(current_edges)
        ):
            return RuleEvaluation(
                RuleCategory.INVALID,
                "STORY_DEPENDENCY_REVIEW_STALE",
            )
        selected_prerequisite_blockers = {
            f"PREREQUISITE_STORY_{story_id}_INCOMPLETE" for story_id in selected_ids
        }
        external_incomplete = tuple(
            blocker
            for story in stories
            for blocker in story.readiness_blockers
            if blocker.startswith("PREREQUISITE_STORY_")
            and blocker.endswith("_INCOMPLETE")
            and blocker not in selected_prerequisite_blockers
        )
        if external_incomplete:
            return RuleEvaluation(
                RuleCategory.BLOCKED,
                "STORY_DEPENDENCY_EXTERNAL_INCOMPLETE",
                blockers=tuple(
                    Blocker(
                        code=code,
                        message=(
                            "Selected Story scope has an incomplete external "
                            "prerequisite."
                        ),
                    )
                    for code in external_incomplete
                ),
            )
        return RuleEvaluation(
            RuleCategory.SATISFIED,
            "STORY_DEPENDENCIES_REVIEWED",
        )
    return _dependency_review_required(snapshot, source)


def _dependency_review_required(
    snapshot: WorkflowFactSnapshot,
    source_fingerprint: str,
    *,
    blockers: tuple[Blocker, ...] = (),
) -> RuleEvaluation:
    """Expose the exact selected dependency scope for one human decision."""
    lineage = _accepted_backlog(snapshot)
    roadmap, _conflict = _accepted_current_roadmap(snapshot)
    references = [*_lineage_references(lineage)]
    if roadmap is not None:
        references.append(_artifact_reference(roadmap))
    references.append(
        FactReference(
            fact_type="story_dependency_source",
            fact_id=str(snapshot.project.project_id),
            fingerprint=source_fingerprint,
        )
    )
    return RuleEvaluation(
        RuleCategory.AVAILABLE,
        "STORY_DEPENDENCY_REVIEW_REQUIRED",
        fact_references=tuple(references),
        blockers=blockers,
    )


def _dependency_problem(
    stories: tuple[StoryFact, ...],
    all_stories: tuple[StoryFact, ...],
    dependencies: tuple[StoryDependencyFact, ...],
    *,
    completed_story_ids: frozenset[int],
) -> tuple[RuleCategory, str] | None:
    roots = tuple(
        item.story_id
        for item in stories
        if not item.is_superseded and not is_terminal_external(item)
    )
    try:
        relevant = current_dependency_closure(
            stories=all_stories,
            dependencies=dependencies,
            root_story_ids=roots,
            include_proposed=True,
            completed_story_ids=completed_story_ids,
        )
        active = current_dependency_closure(
            stories=all_stories,
            dependencies=dependencies,
            root_story_ids=roots,
            completed_story_ids=completed_story_ids,
        )
        active_edges = active_dependency_review_edges(active)
    except ValueError:
        return RuleCategory.INVALID, "STORY_DEPENDENCY_INVALID"
    superseded_ids = {item.story_id for item in all_stories if item.is_superseded}
    if any(item.prerequisite_story_id in superseded_ids for item in relevant):
        return RuleCategory.BLOCKED, "STORY_DEPENDENCY_SUPERSEDED_ENDPOINT"
    if any(item.status == "proposed" for item in relevant):
        return RuleCategory.BLOCKED, "STORY_DEPENDENCIES_UNREVIEWED"
    if dependency_edges_have_cycle(active_edges):
        return RuleCategory.INVALID, "STORY_DEPENDENCY_CYCLE"
    return None


def _story_dependencies_rule(
    snapshot: WorkflowFactSnapshot,
    _evaluated_at: datetime,
) -> tuple[RuleEvaluation, ...]:
    if dependency_review_lifecycle_locked(snapshot):
        return _blocked(
            "SPRINT_DEPENDENCY_REVIEW_LIFECYCLE_LOCKED",
            "Dependency review is locked until prior Sprint lifecycle triage finishes.",
        )
    stories = selected_scope_stories(snapshot)
    if not stories:
        return _blocked(
            "STORY_DEPENDENCY_CANDIDATES_MISSING",
            "Dependency review requires at least one candidate Story.",
        )
    if any(not story.content_accepted for story in stories):
        return _blocked(
            "STORY_CONTENT_NOT_ACCEPTED",
            "Dependency review requires accepted current Story content.",
        )
    lineage_problem = _story_lineage_problem(snapshot, stories)
    if lineage_problem is not None:
        return (lineage_problem,)
    return (
        _dependency_review_evaluation(
            snapshot,
            stories,
            proposals_actionable=True,
        ),
    )


def _story_readiness_rule(
    snapshot: WorkflowFactSnapshot,
    _evaluated_at: datetime,
) -> tuple[RuleEvaluation, ...]:
    stories = _selected_intent_stories(snapshot)
    if any(not story.content_accepted for story in stories):
        return _blocked(
            "STORY_CONTENT_NOT_ACCEPTED",
            "Readiness repair requires accepted current Story content.",
        )
    if stories:
        lineage_problem = _story_lineage_problem(snapshot, stories)
        if lineage_problem is not None:
            return (lineage_problem,)
    missing = tuple(
        item
        for item in stories
        if item.story_points is None or not story_rank_is_valid(item.rank)
    )
    if not missing:
        return (RuleEvaluation(RuleCategory.SATISFIED, "STORY_READINESS_COMPLETE"),)
    return (
        RuleEvaluation(
            RuleCategory.AVAILABLE,
            "STORY_READINESS_REPAIR_REQUIRED",
            fact_references=(
                *_lineage_references(_accepted_backlog(snapshot)),
                *(
                    (_artifact_reference(roadmap),)
                    if (roadmap := _accepted_current_roadmap(snapshot)[0]) is not None
                    else ()
                ),
                FactReference(
                    fact_type="story_readiness",
                    fact_id=str(snapshot.project.project_id),
                    fingerprint=readiness_fingerprint(snapshot.stories),
                ),
            ),
        ),
    )


def _sprint_candidate_problem(
    snapshot: WorkflowFactSnapshot,
    stories: tuple[StoryFact, ...],
) -> RuleEvaluation | None:
    if any(not item.content_accepted for item in stories):
        return RuleEvaluation(
            RuleCategory.BLOCKED,
            "STORY_CONTENT_NOT_ACCEPTED",
            blockers=(
                Blocker(
                    code="STORY_CONTENT_NOT_ACCEPTED",
                    message="Every candidate Story requires accepted content.",
                ),
            ),
        )
    lineage_problem = _story_lineage_problem(snapshot, stories)
    if lineage_problem is not None:
        return lineage_problem
    retired_endpoint_ids = {
        endpoint
        for edge in snapshot.story_dependencies
        if edge.status == "retired"
        for endpoint in (edge.dependent_story_id, edge.prerequisite_story_id)
    }
    if any(story.story_id in retired_endpoint_ids for story in stories):
        return RuleEvaluation(
            RuleCategory.BLOCKED,
            "STORY_DEPENDENCY_RETIRED_ENDPOINT",
            blockers=(
                Blocker(
                    code="STORY_DEPENDENCY_RETIRED_ENDPOINT",
                    message="Retired dependency endpoints cannot enter a new Sprint.",
                ),
            ),
        )
    blockers: list[Blocker] = []
    if any(item.story_points is None for item in stories):
        blockers.append(
            Blocker(code="STORY_POINTS_MISSING", message="Story points are required.")
        )
    if any(item.rank is None for item in stories):
        blockers.append(
            Blocker(code="STORY_RANK_MISSING", message="Story rank is required.")
        )
    if any(
        item.rank is not None and not story_rank_is_valid(item.rank) for item in stories
    ):
        blockers.append(
            Blocker(
                code="STORY_RANK_INVALID",
                message=(
                    "Story rank must be a canonical positive base-10 integer string."
                ),
            )
        )
    if blockers:
        return RuleEvaluation(
            RuleCategory.BLOCKED,
            "STORY_READINESS_INCOMPLETE",
            blockers=tuple(blockers),
        )
    return None


def _project_dependency_problem(
    snapshot: WorkflowFactSnapshot,
) -> RuleEvaluation | None:
    """Match execution's full active graph without changing readiness scope."""
    # Execution validates every active Project edge, including terminal history.
    # Keep this barrier separate from current readiness and human review scope.
    project_edges = (
        edge for edge in snapshot.story_dependencies if edge.status == "active"
    )
    if dependency_edges_have_cycle(project_edges):
        return RuleEvaluation(
            RuleCategory.INVALID,
            "STORY_DEPENDENCY_CYCLE",
            blockers=(
                Blocker(
                    code="STORY_DEPENDENCY_CYCLE",
                    message="The Project's active Story dependency graph has a cycle.",
                ),
            ),
        )
    return None


def sprint_planning_candidates(  # noqa: PLR0911
    snapshot: WorkflowFactSnapshot,
) -> tuple[StoryFact, ...] | RuleEvaluation:
    """Resolve the reviewed and complete candidate scope for Sprint planning."""
    project_problem = _project_dependency_problem(snapshot)
    if project_problem is not None:
        return project_problem
    selected = selected_scope_stories(snapshot)
    if not selected:
        selected_intent = _selected_intent_stories(snapshot)
        if selected_intent:
            candidate_problem = _sprint_candidate_problem(
                snapshot,
                selected_intent,
            )
            if candidate_problem is not None:
                return candidate_problem
            return RuleEvaluation(
                RuleCategory.BLOCKED,
                "STORY_STRUCTURAL_ELIGIBILITY_REQUIRED",
                blockers=(
                    Blocker(
                        code="STORY_STRUCTURAL_ELIGIBILITY_REQUIRED",
                        message=(
                            "Selected Stories require current passing structural "
                            "evidence."
                        ),
                    ),
                ),
            )
        return RuleEvaluation(
            RuleCategory.BLOCKED,
            "SPRINT_CANDIDATES_MISSING",
            blockers=(
                Blocker(
                    code="SPRINT_CANDIDATES_MISSING",
                    message="Sprint planning requires at least one candidate Story.",
                ),
            ),
        )
    candidate_problem = _sprint_candidate_problem(snapshot, selected)
    if candidate_problem is not None:
        return candidate_problem
    dependency_review = _dependency_review_evaluation(snapshot, selected)
    if dependency_review.category in {RuleCategory.INVALID, RuleCategory.BLOCKED}:
        return dependency_review
    if dependency_review.category is not RuleCategory.SATISFIED:
        if any(
            blocker.code == "STORY_DEPENDENCY_SUPERSEDED_ENDPOINT"
            for blocker in dependency_review.blockers
        ):
            return RuleEvaluation(
                RuleCategory.BLOCKED,
                "STORY_DEPENDENCY_SUPERSEDED_ENDPOINT",
                blockers=dependency_review.blockers,
            )
        return RuleEvaluation(
            RuleCategory.BLOCKED,
            "STORY_DEPENDENCIES_UNREVIEWED",
            blockers=(
                Blocker(
                    code="STORY_DEPENDENCIES_UNREVIEWED",
                    message="Current Story dependency semantics require review.",
                ),
            ),
        )
    stories = _candidate_stories(snapshot)
    if tuple(story.story_id for story in stories) != tuple(
        story.story_id for story in selected
    ):
        return RuleEvaluation(
            RuleCategory.INVALID,
            "STORY_CANDIDACY_PROJECTION_INVALID",
        )
    return stories


def _sprint_plan_freshness_reason(
    snapshot: WorkflowFactSnapshot,
    plan: PlanningArtifactFact,
    stories: tuple[StoryFact, ...],
    *,
    review: bool,
) -> str | None:
    candidate_ids = {item.story_id for item in stories}
    if not plan.selected_story_ids or any(
        item not in candidate_ids for item in plan.selected_story_ids
    ):
        return (
            "SPRINT_PLAN_REVIEW_SOURCE_STALE"
            if review
            else "SPRINT_PLAN_SELECTED_STORY_INVALID"
        )
    current_candidates = candidate_set_fingerprint(
        stories,
        snapshot.story_dependencies,
    )
    if plan.candidate_set_fingerprint != current_candidates:
        return "SPRINT_PLAN_REVIEW_SOURCE_STALE" if review else "SPRINT_PLAN_STALE"
    if plan.activated_sprint_id is not None and (
        plan.task_content_fingerprint is None
        or plan.task_content_fingerprint
        != current_task_content_fingerprint(
            snapshot.tasks,
            sprint_id=plan.activated_sprint_id,
            story_ids=plan.selected_story_ids,
        )
    ):
        return (
            "SPRINT_PLAN_REVIEW_TASK_CONTENT_STALE"
            if review
            else "SPRINT_PLAN_TASK_CONTENT_STALE"
        )
    return None


def _sprint_plan_references(
    snapshot: WorkflowFactSnapshot,
    stories: tuple[StoryFact, ...],
    *,
    plan: PlanningArtifactFact | None = None,
) -> tuple[FactReference, ...]:
    lineage = _accepted_backlog(snapshot)
    roadmap, _conflict = _accepted_current_roadmap(snapshot)
    return (
        *((_artifact_reference(plan),) if plan is not None else ()),
        *_lineage_references(lineage),
        *((_artifact_reference(roadmap),) if roadmap is not None else ()),
        FactReference(
            fact_type="candidate_set",
            fact_id=str(snapshot.project.project_id),
            fingerprint=candidate_set_fingerprint(
                stories,
                snapshot.story_dependencies,
            ),
        ),
    )


def _sprint_plan_cycle_head(
    snapshot: WorkflowFactSnapshot,
    state: _ArtifactState,
) -> PlanningArtifactFact | None:
    """Freeze one started stream on its semantic accepted plan."""
    accepted = state.accepted
    if accepted is not None and _plan_has_matching_sprint_start(snapshot, accepted):
        return accepted
    return state.latest


def _existing_sprint_plan_evaluation(
    snapshot: WorkflowFactSnapshot,
    latest: PlanningArtifactFact,
    stories: tuple[StoryFact, ...],
) -> tuple[RuleEvaluation, ...]:
    completed = any(
        sprint.sprint_id == latest.activated_sprint_id and sprint.status == "completed"
        for sprint in snapshot.sprints
    )
    if (
        latest.status == "accepted"
        and completed
        and not lifecycle_is_quiescent(snapshot)
    ):
        return (
            RuleEvaluation(
                RuleCategory.SATISFIED,
                "NEXT_SPRINT_AWAITS_QUIESCENT_LIFECYCLE",
            ),
        )
    if latest.status == "accepted" and (
        completed or _plan_has_matching_sprint_start(snapshot, latest)
    ):
        return (
            RuleEvaluation(
                RuleCategory.AVAILABLE,
                "NEXT_SPRINT_PLANNING_REQUIRED",
                fact_references=_sprint_plan_references(
                    snapshot,
                    stories,
                    plan=latest,
                ),
            ),
        )
    stale_reason = _sprint_plan_freshness_reason(
        snapshot,
        latest,
        stories,
        review=False,
    )
    if stale_reason is not None:
        return (RuleEvaluation(RuleCategory.INVALID, stale_reason),)
    if latest.status == "pending_review":
        return (RuleEvaluation(RuleCategory.SATISFIED, "SPRINT_PLAN_REVIEW_PENDING"),)
    references = _sprint_plan_references(snapshot, stories, plan=latest)
    if latest.status in {"rejected", "feedback"}:
        return (
            RuleEvaluation(
                RuleCategory.AVAILABLE,
                "SPRINT_PLAN_REVISION_REQUIRED",
                fact_references=references,
                recommendation_kind=RecommendationKind.RECOVERY,
            ),
        )
    return (
        RuleEvaluation(
            RuleCategory.AVAILABLE,
            "SPRINT_PLAN_CORRECTION_AVAILABLE",
            fact_references=references,
            recommendation_kind=RecommendationKind.OPTIONAL_REENTRY,
        ),
    )


def _sprint_plan_rule(
    snapshot: WorkflowFactSnapshot,
    _evaluated_at: datetime,
) -> tuple[RuleEvaluation, ...]:
    state = _artifact_state(snapshot, "sprint_plan")
    if state.conflict:
        return (RuleEvaluation(RuleCategory.INVALID, "WORKFLOW_FACT_CONFLICT"),)
    cycle_head = _sprint_plan_cycle_head(snapshot, state)
    if (
        cycle_head is not None
        and cycle_head.status == "accepted"
        and any(
            sprint.sprint_id == cycle_head.activated_sprint_id
            and sprint.status == "completed"
            for sprint in snapshot.sprints
        )
        and not lifecycle_is_quiescent(snapshot)
    ):
        return _existing_sprint_plan_evaluation(snapshot, cycle_head, ())
    if (
        cycle_head is not None
        and cycle_head.status == "accepted"
        and not _plan_has_matching_sprint_start(snapshot, cycle_head)
        and _sprint_plan_freshness_reason(
            snapshot, cycle_head, selected_scope_stories(snapshot), review=False
        )
        == "SPRINT_PLAN_STALE"
    ):
        return (RuleEvaluation(RuleCategory.INVALID, "SPRINT_PLAN_STALE"),)
    joined = sprint_planning_candidates(snapshot)
    if isinstance(joined, RuleEvaluation):
        return (joined,)
    if cycle_head is not None:
        return _existing_sprint_plan_evaluation(snapshot, cycle_head, joined)
    return (
        RuleEvaluation(
            RuleCategory.AVAILABLE,
            "SPRINT_PLANNING_REQUIRED",
            fact_references=_sprint_plan_references(snapshot, joined),
        ),
    )


def _sprint_review_rule(
    snapshot: WorkflowFactSnapshot,
    _evaluated_at: datetime,
) -> tuple[RuleEvaluation, ...]:
    state = _artifact_state(snapshot, "sprint_plan")
    if state.conflict:
        return (RuleEvaluation(RuleCategory.INVALID, "WORKFLOW_FACT_CONFLICT"),)
    cycle_head = _sprint_plan_cycle_head(snapshot, state)
    if cycle_head is None or cycle_head.status != "pending_review":
        return (RuleEvaluation(RuleCategory.SATISFIED, "SPRINT_REVIEW_NOT_PENDING"),)
    joined = sprint_planning_candidates(snapshot)
    if isinstance(joined, RuleEvaluation):
        if joined.reason_code == "STORY_DEPENDENCY_CYCLE":
            return (joined,)
        return (
            RuleEvaluation(
                RuleCategory.INVALID,
                "SPRINT_PLAN_REVIEW_SOURCE_STALE",
            ),
        )
    return _sprint_review_evaluation(snapshot, cycle_head, joined)


def _sprint_review_evaluation(
    snapshot: WorkflowFactSnapshot,
    plan: PlanningArtifactFact,
    stories: tuple[StoryFact, ...],
) -> tuple[RuleEvaluation, ...]:
    stale_reason = _sprint_plan_freshness_reason(
        snapshot,
        plan,
        stories,
        review=True,
    )
    if stale_reason is not None:
        return (RuleEvaluation(RuleCategory.INVALID, stale_reason),)
    return (
        RuleEvaluation(
            RuleCategory.WAITING,
            "SPRINT_PLAN_REVIEW_REQUIRED",
            fact_references=_sprint_plan_references(snapshot, stories, plan=plan),
        ),
    )


def _sprint_start_evaluation(
    snapshot: WorkflowFactSnapshot,
    plan: PlanningArtifactFact,
    stories: tuple[StoryFact, ...],
) -> tuple[RuleEvaluation, ...]:
    stale_reason = _sprint_plan_freshness_reason(
        snapshot,
        plan,
        stories,
        review=False,
    )
    if stale_reason is not None:
        return (RuleEvaluation(RuleCategory.INVALID, stale_reason),)
    sprint_id = plan.activated_sprint_id
    if sprint_id is None:
        return (
            RuleEvaluation(
                RuleCategory.INVALID,
                "SPRINT_PLAN_TASK_CONTENT_STALE",
            ),
        )
    if any(
        item.status == "active" and item.sprint_id != sprint_id
        for item in snapshot.sprints
    ):
        return _blocked(
            "ACTIVE_SPRINT_EXISTS",
            "Another Sprint is already active for this Project. Close it before "
            "starting this Sprint.",
        )
    return (
        RuleEvaluation(
            RuleCategory.AVAILABLE,
            "SPRINT_READY_TO_START",
            fact_references=(
                *_sprint_plan_references(snapshot, stories, plan=plan),
                FactReference(
                    fact_type="sprint_plan_tasks",
                    fact_id=str(sprint_id),
                    fingerprint=current_task_content_fingerprint(
                        snapshot.tasks,
                        sprint_id=sprint_id,
                        story_ids=plan.selected_story_ids,
                    ),
                ),
            ),
        ),
    )


def _sprint_start_artifact_state(snapshot: WorkflowFactSnapshot) -> _ArtifactState:
    """Select the current start target and validate older lifecycle roles."""
    current_state = _artifact_state(snapshot, "sprint_plan")
    current_target = current_state.accepted
    older_states = tuple(
        (item, _sprint_start_lifecycle_state(snapshot, item))
        for item in snapshot.planning_artifacts
        if item.artifact_type == "sprint_plan"
        and item.status == "accepted"
        and (current_target is None or item.artifact_id != current_target.artifact_id)
    )
    if current_state.conflict or any(
        state == "conflict" for _item, state in older_states
    ):
        return _ArtifactState(latest=None, accepted=None, conflict=True)
    older_targets = tuple(item for item, state in older_states if state != "terminal")
    if current_target is not None:
        if (
            any(state == "unstarted" for _item, state in older_states)
            or sum(state == "started" for _item, state in older_states) > 1
        ):
            return _ArtifactState(latest=None, accepted=None, conflict=True)
        return current_state
    if len(older_targets) > 1:
        return _ArtifactState(latest=None, accepted=None, conflict=True)
    if len(older_targets) == 1:
        plan = older_targets[0]
        return _ArtifactState(latest=plan, accepted=plan, conflict=False)
    return current_state


def _sprint_start_lifecycle_state(
    snapshot: WorkflowFactSnapshot,
    plan: PlanningArtifactFact,
) -> Literal["unstarted", "started", "terminal", "conflict"]:
    """Classify the exact activated Sprint and SprintStart relationship."""
    try:
        started, terminal, _markers = _sprint_stream_lifecycle(
            snapshot,
            (plan,),
            plan,
        )
    except PlanningLineageError:
        return "conflict"
    if terminal:
        return "terminal"
    if started:
        return "started"
    return "unstarted"


def _sprint_start_rule(  # noqa: PLR0911
    snapshot: WorkflowFactSnapshot,
    _evaluated_at: datetime,
) -> tuple[RuleEvaluation, ...]:
    state = _sprint_start_artifact_state(snapshot)
    if state.conflict:
        return (RuleEvaluation(RuleCategory.INVALID, "WORKFLOW_FACT_CONFLICT"),)
    plan = state.accepted
    if plan is None:
        return _blocked(
            "ACCEPTED_SPRINT_PLAN_REQUIRED",
            "Sprint start requires an accepted exact Sprint plan.",
        )
    lifecycle_state = _sprint_start_lifecycle_state(snapshot, plan)
    if lifecycle_state != "unstarted":
        return (
            RuleEvaluation(
                (
                    RuleCategory.INVALID
                    if lifecycle_state == "conflict"
                    else RuleCategory.SATISFIED
                ),
                (
                    "WORKFLOW_FACT_CONFLICT"
                    if lifecycle_state == "conflict"
                    else "SPRINT_ALREADY_STARTED"
                ),
            ),
        )
    specification = _accepted_backlog(snapshot).specification
    if (
        specification is None
        or plan.spec_version_id != specification.spec_version_id
        or plan.spec_hash != specification.spec_hash
    ):
        return (RuleEvaluation(RuleCategory.INVALID, "STALE_SPECIFICATION"),)
    if (
        _sprint_plan_freshness_reason(
            snapshot, plan, selected_scope_stories(snapshot), review=False
        )
        == "SPRINT_PLAN_STALE"
    ):
        return (RuleEvaluation(RuleCategory.INVALID, "SPRINT_PLAN_STALE"),)
    joined = sprint_planning_candidates(snapshot)
    if isinstance(joined, RuleEvaluation):
        return (joined,)
    return _sprint_start_evaluation(snapshot, plan, joined)


def _sprint_retirement_rule(
    snapshot: WorkflowFactSnapshot, _evaluated_at: datetime
) -> tuple[RuleEvaluation, ...]:
    state = _sprint_start_artifact_state(snapshot)
    plan = state.accepted
    if state.conflict:
        return (RuleEvaluation(RuleCategory.INVALID, "WORKFLOW_FACT_CONFLICT"),)
    accepted_decisions = tuple(
        decision
        for decision in snapshot.review_decisions
        if plan is not None
        and decision.artifact_type == "sprint"
        and decision.artifact_id == plan.artifact_id
        and decision.artifact_fingerprint == plan.artifact_fingerprint
        and decision.decision == "accepted"
    )
    if plan is None or len(accepted_decisions) != 1:
        return (
            RuleEvaluation(
                RuleCategory.SATISFIED, "SPRINT_PLAN_RETIREMENT_NOT_REQUIRED"
            ),
        )
    if _sprint_start_lifecycle_state(snapshot, plan) != "unstarted" or any(
        sprint.status == "active" for sprint in snapshot.sprints
    ):
        return _blocked(
            "SPRINT_PLAN_RETIREMENT_STARTED",
            "Retirement requires an unstarted planned Sprint.",
        )
    stories = selected_scope_stories(snapshot)
    specification = _accepted_backlog(snapshot).specification
    stale = _sprint_plan_freshness_reason(snapshot, plan, stories, review=False)
    if (
        stale is None
        and specification is not None
        and (plan.spec_version_id, plan.spec_hash)
        == (specification.spec_version_id, specification.spec_hash)
    ):
        return (
            RuleEvaluation(
                RuleCategory.SATISFIED, "SPRINT_PLAN_RETIREMENT_NOT_REQUIRED"
            ),
        )
    return (
        RuleEvaluation(
            RuleCategory.AVAILABLE,
            "STALE_SPRINT_PLAN_RETIREMENT_AVAILABLE",
            fact_references=(
                *_sprint_plan_references(snapshot, stories, plan=plan),
                FactReference(
                    fact_type="sprint_plan_decision",
                    fact_id=str(accepted_decisions[0].decision_id),
                    fingerprint=plan.artifact_fingerprint,
                ),
                FactReference(
                    fact_type="sprint",
                    fact_id=str(plan.activated_sprint_id),
                    fingerprint=canonical_hash(
                        {"sprint_id": plan.activated_sprint_id, "state": "unstarted"}
                    ),
                ),
            ),
            recommendation_kind=RecommendationKind.RECOVERY,
        ),
    )


def _historical_dependency_retirement_rule(
    snapshot: WorkflowFactSnapshot, _evaluated_at: datetime
) -> tuple[RuleEvaluation, ...]:
    if retry_blocks_planning(snapshot):
        return _blocked(
            "SPRINT_RETRY_LIFECYCLE_ACTIVE",
            "Historical retirement waits for terminal retry triage.",
        )
    edges = historical_dependency_edges(snapshot)
    if not edges:
        return (
            RuleEvaluation(
                RuleCategory.SATISFIED, "HISTORICAL_DEPENDENCY_RETIREMENT_NOT_REQUIRED"
            ),
        )
    recommendation = (
        RecommendationKind.RECOVERY
        if dependency_edges_have_cycle(edges)
        else RecommendationKind.OPTIONAL_REENTRY
    )
    return tuple(
        RuleEvaluation(
            RuleCategory.AVAILABLE,
            "HISTORICAL_DEPENDENCY_RETIREMENT_AVAILABLE",
            instance_key=f"story_dependency:{edge.dependency_id}",
            fact_references=(
                FactReference(
                    fact_type="story_dependency",
                    fact_id=str(edge.dependency_id),
                    fingerprint=canonical_hash(edge.model_dump(mode="json")),
                ),
            ),
            recommendation_kind=recommendation,
        )
        for edge in edges
    )


def _pause_during_backlog_correction(rule: NodeRule) -> NodeRule:
    def _guarded_rule(
        snapshot: WorkflowFactSnapshot,
        evaluated_at: datetime,
    ) -> tuple[RuleEvaluation, ...]:
        if retry_blocks_planning(snapshot):
            return _blocked(
                "SPRINT_RETRY_LIFECYCLE_ACTIVE",
                (
                    "Planning waits until the current Sprint retry has valid "
                    "terminal triage."
                ),
            )
        if backlog_correction_in_progress(snapshot, evaluated_at):
            return _blocked(
                "BACKLOG_CORRECTION_IN_PROGRESS",
                (
                    "New planning waits until the accepted Backlog correction chain "
                    "is resolved."
                ),
            )
        return rule(snapshot, evaluated_at)

    return _guarded_rule


PLANNING_NODES: tuple[NodeSpec, ...] = (
    NodeSpec(
        node_id="planning.story_dependencies.retire_historical",
        child_graph_id="planning",
        request_kind="retire_historical_story_dependency",
        recommendation_kind=RecommendationKind.OPTIONAL_REENTRY,
        required_inputs=(
            InputField(name="dependency_id", value_type="integer"),
            InputField(name="dependency_fingerprint", value_type="string"),
            InputField(name="rationale", value_type="string"),
        ),
        evaluate_rule=_historical_dependency_retirement_rule,
    ),
    NodeSpec(
        node_id="planning.sprint.retire",
        child_graph_id="planning",
        request_kind="retire_sprint_plan",
        recommendation_kind=RecommendationKind.RECOVERY,
        required_inputs=(
            InputField(name="sprint_plan_artifact_id", value_type="integer"),
            InputField(name="sprint_plan_artifact_decision_id", value_type="integer"),
            InputField(name="sprint_id", value_type="integer"),
            InputField(name="plan_fingerprint", value_type="string"),
            InputField(name="rationale", value_type="string"),
        ),
        evaluate_rule=_sprint_retirement_rule,
    ),
    NodeSpec(
        node_id="planning.roadmap.generate",
        child_graph_id="planning",
        request_kind="record_roadmap_draft",
        recommendation_kind=RecommendationKind.REQUIRED,
        required_inputs=(
            InputField(name="backlog_artifact_id", value_type="integer"),
            InputField(name="backlog_artifact_fingerprint", value_type="string"),
            InputField(name="canonical_content", value_type="object"),
            InputField(name="content_fingerprint", value_type="string"),
        ),
        evaluate_rule=_pause_during_backlog_correction(_roadmap_generate_rule),
        agentic_execution=AgenticExecutionSpec(
            active_reason="ROADMAP_GENERATION_ACTIVE",
            failure_reason="ROADMAP_GENERATION_FAILED",
            recovery_reason="ROADMAP_GENERATION_RECOVERY_REQUIRED",
        ),
    ),
    NodeSpec(
        node_id="planning.roadmap.review",
        child_graph_id="planning",
        request_kind="decide_roadmap",
        recommendation_kind=RecommendationKind.REQUIRED,
        required_inputs=(
            InputField(name="roadmap_artifact_id", value_type="integer"),
            InputField(name="artifact_fingerprint", value_type="string"),
            InputField(name="decision", value_type="string"),
            InputField(name="rationale", value_type="string"),
        ),
        evaluate_rule=_pause_during_backlog_correction(_roadmap_review_rule),
    ),
    NodeSpec(
        node_id="planning.story.generate",
        child_graph_id="planning",
        request_kind="record_story_draft",
        recommendation_kind=RecommendationKind.REQUIRED,
        required_inputs=(
            InputField(name="backlog_item_id", value_type="string"),
            InputField(name="source_backlog_artifact_id", value_type="integer"),
            InputField(
                name="source_backlog_artifact_fingerprint",
                value_type="string",
            ),
            InputField(name="roadmap_artifact_id", value_type="integer"),
            InputField(name="canonical_content", value_type="object"),
            InputField(name="content_fingerprint", value_type="string"),
        ),
        evaluate_rule=_pause_during_backlog_correction(_story_generate_rule),
        agentic_execution=AgenticExecutionSpec(
            active_reason="STORY_GENERATION_ACTIVE",
            failure_reason="STORY_GENERATION_FAILED",
            recovery_reason="STORY_GENERATION_RECOVERY_REQUIRED",
        ),
    ),
    NodeSpec(
        node_id="planning.story.review",
        child_graph_id="planning",
        request_kind="decide_story",
        recommendation_kind=RecommendationKind.REQUIRED,
        required_inputs=(
            InputField(name="story_artifact_id", value_type="integer"),
            InputField(name="artifact_fingerprint", value_type="string"),
            InputField(name="decision", value_type="string"),
            InputField(name="rationale", value_type="string"),
        ),
        evaluate_rule=_pause_during_backlog_correction(_story_review_rule),
    ),
    NodeSpec(
        node_id="planning.story_dependencies",
        child_graph_id="planning",
        request_kind="apply_story_dependencies",
        recommendation_kind=RecommendationKind.REQUIRED,
        required_inputs=(
            InputField(name="selected_story_ids", value_type="array"),
            InputField(name="reviewed_edges", value_type="array"),
            InputField(name="source_fingerprint", value_type="string"),
        ),
        evaluate_rule=_pause_during_backlog_correction(_story_dependencies_rule),
    ),
    NodeSpec(
        node_id="planning.story_readiness",
        child_graph_id="planning",
        request_kind="repair_story_readiness",
        recommendation_kind=RecommendationKind.RECOVERY,
        required_inputs=(
            InputField(name="story_ids", value_type="array"),
            InputField(name="repairs", value_type="array"),
            InputField(
                name="expected_readiness_fingerprint",
                value_type="string",
            ),
        ),
        evaluate_rule=_pause_during_backlog_correction(_story_readiness_rule),
    ),
    NodeSpec(
        node_id="planning.sprint.plan",
        child_graph_id="planning",
        request_kind="record_sprint_plan",
        recommendation_kind=RecommendationKind.REQUIRED,
        required_inputs=(
            InputField(name="team_name", value_type="string"),
            InputField(name="spec_version_id", value_type="integer"),
            InputField(name="spec_hash", value_type="string"),
            InputField(name="planner_output", value_type="object"),
        ),
        evaluate_rule=_pause_during_backlog_correction(_sprint_plan_rule),
        agentic_execution=AgenticExecutionSpec(
            active_reason="SPRINT_PLANNING_ACTIVE",
            failure_reason="SPRINT_PLANNING_FAILED",
            recovery_reason="SPRINT_PLANNING_RECOVERY_REQUIRED",
        ),
    ),
    NodeSpec(
        node_id="planning.sprint.review",
        child_graph_id="planning",
        request_kind="decide_sprint_plan",
        recommendation_kind=RecommendationKind.REQUIRED,
        required_inputs=(
            InputField(name="sprint_plan_artifact_id", value_type="integer"),
            InputField(name="plan_fingerprint", value_type="string"),
            InputField(name="decision", value_type="string"),
            InputField(name="rationale", value_type="string"),
        ),
        evaluate_rule=_pause_during_backlog_correction(_sprint_review_rule),
    ),
    NodeSpec(
        node_id="planning.sprint.start",
        child_graph_id="planning",
        request_kind="start_sprint",
        recommendation_kind=RecommendationKind.REQUIRED,
        required_inputs=(),
        evaluate_rule=_pause_during_backlog_correction(_sprint_start_rule),
    ),
)


def planning_graph() -> WorkflowGraph:
    """Return the standalone planning graph used by focused tests."""
    return WorkflowGraph(
        graph_version=GRAPH_VERSION,
        root=ChildGraphSpec(child_graph_id="planning", nodes=PLANNING_NODES),
    )


__all__ = [
    "PLANNING_NODES",
    "candidate_set_fingerprint",
    "dependency_review_lifecycle_locked",
    "planning_graph",
    "readiness_fingerprint",
    "selected_scope_stories",
    "sprint_planning_candidates",
    "story_dependency_source_fingerprint",
]
