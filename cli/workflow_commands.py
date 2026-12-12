"""Condition-free CLI adapters for workflow graph positions and requests."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from shlex import join
from typing import NotRequired, Protocol, TypedDict

from services.application import (
    execution_action_decision_is_transportable,
    planning_action_decision_is_transportable,
)
from services.specification_source_registration import (
    SpecificationSourceRegistrationError,
)
from services.vision_evidence import VisionEvidenceCollectionError
from workflow.contracts import (
    STORY_REPLACEMENT_DELIVERED,
    JsonObject,
    NodeCategory,
    NodeDecision,
    RecommendationKind,
    WorkflowPosition,
)


class WorkflowPositionApplication(Protocol):
    """Application query exposed to workflow CLI handlers."""

    def position(self, *, project_id: int) -> WorkflowPosition:
        """Return the current durable workflow position."""
        ...


class RenderedCommand(TypedDict):
    """One rendered CLI action for a graph decision."""

    node_id: str
    instance_key: str | None
    child_graph_id: str
    request_kind: str
    recommendation_kind: str
    reason_code: str
    command: str


class BlockedCommand(TypedDict):
    """One graph action withheld by a domain or runtime capability check."""

    node_id: str
    instance_key: NotRequired[str | None]
    reason_code: str
    message: str


class InvalidNodeReason(TypedDict):
    """One invalid typed decision's existing diagnostic identity."""

    node_id: str
    instance_key: str | None
    reason_code: str


class WorkflowNextPayload(TypedDict):
    """Workflow-next CLI response."""

    project_id: int
    evaluated_at: str
    commands: list[RenderedCommand]
    blocked_commands: list[BlockedCommand]
    terminal: bool
    waiting_nodes: list[str]
    blocked_nodes: list[str]
    invalid_nodes: list[str]
    invalid_node_reasons: list[InvalidNodeReason]


type CommandRender = Callable[[WorkflowPosition, NodeDecision], tuple[str, ...]]


@dataclass(frozen=True)
class CommandRenderer:
    """Bind one closed request kind to transport spelling only."""

    request_kind: str
    render: CommandRender


class CommandRendererRegistry:
    """Render commands without evaluating workflow conditions."""

    def __init__(self, renderers: tuple[CommandRenderer, ...]) -> None:
        """Index unique request-kind renderers."""
        self._renderers = {item.request_kind: item for item in renderers}
        if len(self._renderers) != len(renderers):
            msg = "Command renderer request kinds must be unique."
            raise ValueError(msg)

    def command_for(
        self,
        position: WorkflowPosition,
        decision: NodeDecision,
    ) -> tuple[str, ...]:
        """Render one already-selected decision."""
        try:
            renderer = self._renderers[decision.request_kind]
        except KeyError as exc:
            msg = f"No command renderer for request kind {decision.request_kind!r}."
            raise LookupError(msg) from exc
        return renderer.render(position, decision)


COMMAND_PREFIXES: dict[str, tuple[str, ...]] = {
    "abandon_product_goal": ("agileforge", "goal", "abandon"),
    "apply_story_dependencies": ("agileforge", "story", "dependencies", "apply"),
    "begin_vision_revision": ("agileforge", "vision", "revision"),
    "close_sprint": ("agileforge", "sprint", "close"),
    "close_story": ("agileforge", "story", "close"),
    "complete_task": ("agileforge", "sprint", "task", "complete"),
    "decide_backlog": ("agileforge", "backlog", "decide"),
    "decide_product_goal_review": ("agileforge", "goal", "review"),
    "decide_roadmap": ("agileforge", "roadmap", "decide"),
    "decide_specification": ("agileforge", "specification", "review"),
    "decide_sprint_plan": ("agileforge", "sprint", "decide"),
    "decide_story": ("agileforge", "story", "decide"),
    "decide_vision_review": ("agileforge", "vision", "review"),
    "fulfill_product_goal": ("agileforge", "goal", "complete"),
    "generate_vision_bootstrap": ("agileforge", "vision", "bootstrap"),
    "record_backlog_draft": ("agileforge", "backlog", "generate"),
    "record_post_sprint_triage": ("agileforge", "sprint", "triage"),
    "retry_sprint": ("agileforge", "sprint", "retry"),
    "record_product_goal_interview_turn": ("agileforge", "goal", "respond"),
    "record_roadmap_draft": ("agileforge", "roadmap", "generate"),
    "register_specification_source": (
        "agileforge",
        "specification",
        "source",
        "register",
    ),
    "record_sprint_plan": ("agileforge", "sprint", "generate"),
    "record_story_draft": ("agileforge", "story", "generate"),
    "record_vision_interview_turn": ("agileforge", "vision", "respond"),
    "repair_story_readiness": ("agileforge", "story", "readiness", "repair"),
    "review_sprint": ("agileforge", "sprint", "review"),
    "start_sprint": ("agileforge", "sprint", "start"),
    "retire_sprint_plan": ("agileforge", "sprint", "plan", "retire"),
    "retire_historical_story_dependency": (
        "agileforge",
        "story",
        "dependencies",
        "retire-historical",
    ),
    "start_sprint_retry": ("agileforge", "sprint", "start"),
    "structure_specification": ("agileforge", "specification", "structure"),
}


_SEMANTIC_ARGUMENTS: dict[str, tuple[str, ...]] = {
    "abandon_product_goal": ("--rationale", "<rationale>"),
    "apply_story_dependencies": (
        "--story-id",
        "<story-id>",
        "--dependency",
        "<dependency>",
        "--selected-scope-fingerprint",
        "<selected-scope-fingerprint>",
    ),
    "begin_vision_revision": ("--reason", "<reason>"),
    "close_sprint": (),
    "close_story": (
        "--resolution",
        "<resolution>",
        "--delivered",
        "<delivered>",
        "--evidence",
        "<evidence>",
        "--known-gaps",
        "<known-gaps>",
    ),
    "complete_task": (
        "--outcome-summary",
        "<outcome-summary>",
        "--artifact-ref",
        "<artifact-ref>",
        "--acceptance-result",
        "<acceptance-result>",
        "--checklist-file",
        "<checklist-file>",
    ),
    "decide_backlog": (
        "--decision",
        "<decision>",
        "--rationale",
        "<rationale>",
    ),
    "decide_product_goal_review": (
        "--decision",
        "<decision>",
        "--rationale",
        "<rationale>",
    ),
    "decide_roadmap": (
        "--decision",
        "<decision>",
        "--rationale",
        "<rationale>",
    ),
    "decide_specification": (
        "--decision",
        "<decision>",
        "--rationale",
        "<rationale>",
    ),
    "decide_sprint_plan": (
        "--decision",
        "<decision>",
        "--rationale",
        "<rationale>",
    ),
    "decide_story": (
        "--decision",
        "<decision>",
        "--rationale",
        "<rationale>",
    ),
    "decide_vision_review": (
        "--decision",
        "<decision>",
        "--rationale",
        "<rationale>",
    ),
    "fulfill_product_goal": ("--rationale", "<rationale>"),
    "generate_vision_bootstrap": (),
    "record_backlog_draft": (),
    "record_post_sprint_triage": (
        "--impact",
        "<impact>",
        "--file",
        "<file>",
    ),
    "retry_sprint": (
        "--sprint-id",
        "<sprint-id>",
        "--confirm",
        "--expected-state-fingerprint",
        "<expected-state-fingerprint>",
        "--rationale",
        "<rationale>",
    ),
    "record_product_goal_interview_turn": ("--text", "<text>"),
    "record_roadmap_draft": (),
    "register_specification_source": (
        "--source-path",
        "<source-path>",
        "--preparation-capability",
        "grill-with-docs",
    ),
    "record_sprint_plan": (
        "--max-story-points",
        "<max-story-points>",
    ),
    "record_story_draft": (),
    "record_vision_interview_turn": ("--text", "<text>"),
    "repair_story_readiness": ("--repair", "<repair>"),
    "review_sprint": (),
    "start_sprint": (),
    "retire_sprint_plan": (
        "--sprint-plan-artifact-id",
        "<sprint-plan-artifact-id>",
        "--sprint-plan-artifact-decision-id",
        "<sprint-plan-artifact-decision-id>",
        "--sprint-id",
        "<sprint-id>",
        "--plan-fingerprint",
        "<plan-fingerprint>",
        "--expected-decision-fingerprint",
        "<expected-decision-fingerprint>",
        "--rationale",
        "<rationale>",
    ),
    "start_sprint_retry": (),
    "retire_historical_story_dependency": (
        "--dependency-id",
        "<dependency-id>",
        "--dependency-fingerprint",
        "<dependency-fingerprint>",
        "--expected-decision-fingerprint",
        "<expected-decision-fingerprint>",
        "--rationale",
        "<rationale>",
    ),
    "structure_specification": (),
}

_DELIVERY_REQUEST_KINDS = frozenset(
    {
        "record_backlog_draft",
        "record_roadmap_draft",
        "record_story_draft",
    }
)
_INSTANCE_SELECTOR_REQUEST_KINDS = _DELIVERY_REQUEST_KINDS | {
    "retire_historical_story_dependency",
    "close_sprint",
    "complete_task",
    "close_story",
    "record_post_sprint_triage",
    "review_sprint",
    "start_sprint_retry",
}


def _render_semantic_command(
    prefix: tuple[str, ...],
    request_kind: str,
) -> CommandRender:
    def render(
        position: WorkflowPosition,
        decision: NodeDecision,
    ) -> tuple[str, ...]:
        if request_kind == "record_backlog_draft" and decision.reason_code in {
            "BACKLOG_CORRECTION_AVAILABLE",
            "BACKLOG_CORRECTION_FAILED",
            "BACKLOG_CORRECTION_RECOVERY_REQUIRED",
        }:
            backlog_references = tuple(
                item for item in decision.fact_references if item.fact_type == "backlog"
            )
            if len(backlog_references) != 1:
                message = "Backlog correction requires one exact artifact reference."
                raise ValueError(message)
            backlog_reference = backlog_references[0]
            return (
                "agileforge",
                "backlog",
                "correct",
                "--project-id",
                str(position.project_id),
                "--guidance",
                "<guidance>",
                "--accepted-backlog-artifact-id",
                backlog_reference.fact_id,
                "--accepted-backlog-artifact-fingerprint",
                backlog_reference.fingerprint,
                "--expected-decision-fingerprint",
                decision.decision_fingerprint,
                "--idempotency-key",
                "<idempotency-key>",
                "--actor",
                "<actor>",
            )
        if (
            request_kind == "record_story_draft"
            and decision.reason_code == "STORY_CORRECTION_AVAILABLE"
        ):
            story_references = tuple(
                item for item in decision.fact_references if item.fact_type == "story"
            )
            if decision.instance_key is None or len(story_references) != 1:
                message = "Story correction requires one exact artifact reference."
                raise ValueError(message)
            story_reference = story_references[0]
            return (
                "agileforge",
                "story",
                "correct",
                "--project-id",
                str(position.project_id),
                "--instance-key",
                decision.instance_key,
                "--expected-decision-fingerprint",
                decision.decision_fingerprint,
                "--accepted-story-artifact-id",
                story_reference.fact_id,
                "--accepted-story-artifact-fingerprint",
                story_reference.fingerprint,
                "--idempotency-key",
                "<idempotency-key>",
                "--actor",
                "<actor>",
            )
        command = [
            *prefix,
            "--project-id",
            str(position.project_id),
        ]
        if (
            request_kind in _INSTANCE_SELECTOR_REQUEST_KINDS
            and request_kind != "retire_historical_story_dependency"
            and decision.instance_key is not None
        ):
            command.extend(("--instance-key", decision.instance_key))
        arguments = _SEMANTIC_ARGUMENTS[request_kind]
        if request_kind == "retire_historical_story_dependency":
            reference = next(
                item
                for item in decision.fact_references
                if item.fact_type == "story_dependency"
            )
            values = {
                "<dependency-id>": reference.fact_id,
                "<dependency-fingerprint>": reference.fingerprint,
                "<expected-decision-fingerprint>": decision.decision_fingerprint,
            }
            arguments = tuple(values.get(value, value) for value in arguments)
        if request_kind == "retire_sprint_plan":
            references = {item.fact_type: item for item in decision.fact_references}
            values = {
                "<sprint-plan-artifact-id>": references["sprint_plan"].fact_id,
                "<sprint-plan-artifact-decision-id>": references[
                    "sprint_plan_decision"
                ].fact_id,
                "<sprint-id>": references["sprint"].fact_id,
                "<plan-fingerprint>": references["sprint_plan"].fingerprint,
                "<expected-decision-fingerprint>": decision.decision_fingerprint,
            }
            arguments = tuple(values.get(value, value) for value in arguments)
        command.extend(
            (
                *arguments,
                "--idempotency-key",
                "<idempotency-key>",
                "--actor",
                "<actor>",
            )
        )
        return tuple(command)

    return render


COMMAND_RENDERERS = CommandRendererRegistry(
    tuple(
        CommandRenderer(
            request_kind=kind,
            render=_render_semantic_command(prefix, kind),
        )
        for kind, prefix in COMMAND_PREFIXES.items()
    )
)


def _decision_payload(
    position: WorkflowPosition,
    decision: NodeDecision,
) -> RenderedCommand:
    return {
        "node_id": decision.node_id,
        "instance_key": decision.instance_key,
        "child_graph_id": decision.child_graph_id,
        "request_kind": decision.request_kind,
        "recommendation_kind": decision.recommendation_kind.value,
        "reason_code": decision.reason_code,
        "command": join(COMMAND_RENDERERS.command_for(position, decision)),
    }


def render_workflow_next(
    position: WorkflowPosition,
    *,
    application: object | None = None,
) -> WorkflowNextPayload:
    """Render immediate work plus supported optional re-entry actions."""
    candidates = tuple(
        decision
        for decision in position.decisions
        if decision.request_kind in COMMAND_PREFIXES
        and (
            decision.category is NodeCategory.AVAILABLE
            or (
                decision.category is NodeCategory.WAITING
                and decision.request_kind
                in {
                    "decide_backlog",
                    "decide_product_goal_review",
                    "decide_roadmap",
                    "decide_sprint_plan",
                    "decide_specification",
                    "decide_story",
                    "decide_vision_review",
                    "review_sprint",
                }
            )
        )
        and (
            decision.recommendation_kind
            in {RecommendationKind.REQUIRED, RecommendationKind.RECOVERY}
            or (
                decision.recommendation_kind is RecommendationKind.OPTIONAL_REENTRY
                and (
                    decision.request_kind
                    in {"register_specification_source", "retry_sprint"}
                    or (
                        decision.request_kind == "record_story_draft"
                        and decision.reason_code == "STORY_CORRECTION_AVAILABLE"
                    )
                    or (
                        decision.request_kind == "record_backlog_draft"
                        and decision.reason_code == "BACKLOG_CORRECTION_AVAILABLE"
                    )
                )
            )
        )
        and planning_action_decision_is_transportable(position.project_id, decision)
        and execution_action_decision_is_transportable(decision)
    )
    blocked_commands: list[BlockedCommand] = [
        {
            "node_id": decision.node_id,
            "instance_key": decision.instance_key,
            "reason_code": blocker.code,
            "message": blocker.message,
        }
        for decision in position.decisions
        if decision.node_id == "planning.story.generate"
        and decision.category is NodeCategory.BLOCKED
        for blocker in decision.blockers
        if blocker.code == STORY_REPLACEMENT_DELIVERED.code.value
    ]
    executable_candidates: list[NodeDecision] = []
    for decision in candidates:
        capability_method = {
            "generate_vision_bootstrap": "vision_bootstrap_capability",
            "register_specification_source": "specification_source_capability",
        }.get(decision.request_kind)
        if capability_method is not None and application is not None:
            checker = getattr(application, capability_method, None)
            if callable(checker):
                try:
                    capability = checker(project_id=position.project_id)
                except (
                    VisionEvidenceCollectionError,
                    SpecificationSourceRegistrationError,
                ) as error:
                    blocked_commands.append(
                        {
                            "node_id": decision.node_id,
                            "reason_code": error.code.value,
                            "message": str(error),
                        }
                    )
                    continue
                if not capability.available:
                    blocked_commands.append(
                        {
                            "node_id": decision.node_id,
                            "reason_code": (
                                capability.code
                                or "REPOSITORY_EVIDENCE_CAPABILITY_UNAVAILABLE"
                            ),
                            "message": (
                                capability.message
                                or "Repository evidence collection is unavailable."
                            ),
                        }
                    )
                    continue
        executable_candidates.append(decision)
    candidates = tuple(executable_candidates)
    semantic_counts = Counter(
        decision.request_kind
        for decision in candidates
        if decision.request_kind in _SEMANTIC_ARGUMENTS
        and decision.request_kind not in _INSTANCE_SELECTOR_REQUEST_KINDS
    )
    selectorless_counts = Counter(
        decision.request_kind
        for decision in candidates
        if (
            decision.request_kind in _INSTANCE_SELECTOR_REQUEST_KINDS
            and decision.instance_key is None
        )
    )
    selector_counts = Counter(
        (decision.request_kind, decision.instance_key)
        for decision in candidates
        if (
            decision.request_kind in _INSTANCE_SELECTOR_REQUEST_KINDS
            and decision.instance_key is not None
        )
    )
    commands = [
        _decision_payload(position, decision)
        for decision in candidates
        if (
            decision.request_kind not in _SEMANTIC_ARGUMENTS
            or (
                decision.request_kind in _INSTANCE_SELECTOR_REQUEST_KINDS
                and (
                    (
                        decision.instance_key is None
                        and decision.request_kind != "decide_story"
                        and selectorless_counts[decision.request_kind] == 1
                    )
                    or (
                        decision.instance_key is not None
                        and selector_counts[
                            (decision.request_kind, decision.instance_key)
                        ]
                        == 1
                    )
                )
            )
            or semantic_counts[decision.request_kind] == 1
        )
    ]
    return {
        "project_id": position.project_id,
        "evaluated_at": position.evaluated_at.isoformat(),
        "commands": commands,
        "blocked_commands": blocked_commands,
        "terminal": position.terminal,
        "waiting_nodes": list(position.waiting_nodes),
        "blocked_nodes": list(position.blocked_nodes),
        "invalid_nodes": list(position.invalid_nodes),
        "invalid_node_reasons": [
            {
                "node_id": decision.node_id,
                "instance_key": decision.instance_key,
                "reason_code": decision.reason_code,
            }
            for decision in position.decisions
            if decision.category is NodeCategory.INVALID
        ],
    }


def workflow_next(
    *,
    application: WorkflowPositionApplication,
    project_id: int,
) -> WorkflowNextPayload:
    """Read one position and render its immediate required work."""
    return render_workflow_next(
        application.position(project_id=project_id),
        application=application,
    )


def workflow_position(
    *,
    application: WorkflowPositionApplication,
    project_id: int,
    include_optional: bool,
) -> JsonObject:
    """Serialize a typed position, optionally retaining optional re-entry."""
    position = application.position(project_id=project_id)
    payload = position.model_dump(mode="json")
    if not include_optional:
        payload["decisions"] = [
            decision
            for decision in payload["decisions"]
            if decision["recommendation_kind"] != RecommendationKind.OPTIONAL_REENTRY
        ]
    return payload


__all__ = [
    "COMMAND_PREFIXES",
    "COMMAND_RENDERERS",
    "CommandRenderer",
    "CommandRendererRegistry",
    "render_workflow_next",
    "workflow_next",
    "workflow_position",
]
