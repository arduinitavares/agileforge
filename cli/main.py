"""AgileForge CLI backed exclusively by the durable workflow graph."""

# ruff: noqa: EM101, TRY003, TRY004

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from typing import Literal, NoReturn, Protocol, cast

from pydantic import TypeAdapter, ValidationError

from cli.production_state import ProductionStateError
from cli.provider_progress import watch_provider_progress
from cli.repository_transfer import RepositoryTransferError
from cli.workflow_commands import (
    workflow_next,
    workflow_position,
)
from services.agent_workbench.version import agileforge_version
from services.application import (
    BacklogCorrectionRequest,
    BacklogReviewRequest,
    CloseStoryRequest,
    CompleteTaskRequest,
    CreateProjectCommand,
    DeliveryActionRequest,
    ExpectedPlanningReviewBinding,
    HistoricalStoryDependencyRetirementRequest,
    PostSprintTriageRequest,
    ProductGoalOutcomeRequest,
    ProductGoalResponseRequest,
    ProductGoalReviewRequest,
    RepositoryAttachRequest,
    RepositoryRefreshRequest,
    RoadmapReviewRequest,
    SpecificationReviewRequest,
    SpecificationSourceRegistrationRequest,
    SpecificationStructuringRequest,
    SprintCloseRequest,
    SprintPlanningRequest,
    SprintPlanRetirementRequest,
    SprintPlanReviewRequest,
    SprintRetryRequest,
    SprintReviewRequest,
    SprintStartRequest,
    StoryDependenciesApplyRequest,
    StoryDependencyEdgeRequest,
    StoryEligibilityReconcileRequest,
    StoryReadinessRepair,
    StoryReadinessRepairRequest,
    StoryReviewRequest,
    StorySetCorrectionRequest,
    StorySprintSelectionRequest,
    VisionBootstrapRequest,
    VisionResponseRequest,
    VisionReviewRequest,
    VisionRevisionRequest,
    production_application,
)
from services.contracts.provider_activity import ProviderActivityReader
from services.contracts.story import is_story_sentinel_text
from services.sprint_capacity_fit import SprintCapacityFitRequest
from services.sprint_ownership import SprintOwnerEvidence, sprint_owner_projection
from utils.build_identity import BuildIdentityError
from utils.logging_config import configure_logging
from utils.platform_support import (
    UNSUPPORTED_PLATFORM_EXIT_CODE,
    UnsupportedPlatformError,
    require_linux,
)
from utils.runtime_fence import FenceError
from utils.runtime_ownership import runtime_access
from utils.task_metadata import format_checklist_items, parse_task_metadata
from workflow.contracts import (
    JsonObject,
    TransitionResult,
    WorkflowPosition,
)
from workflow.execution_identity import parse_execution_instance_key

_JSON_OBJECT = TypeAdapter(JsonObject)


class _ReadProjection(Protocol):
    """Non-routing read methods used by CLI handlers."""

    def project_list(self) -> JsonObject: ...

    def project_show(self, *, project_id: int) -> JsonObject: ...

    def repository_status(self, *, project_id: int) -> JsonObject: ...

    def vision_status(self, *, project_id: int) -> JsonObject: ...

    def product_goal_status(self, *, project_id: int) -> JsonObject: ...

    def specification_review(self, *, project_id: int) -> JsonObject: ...

    def artifact_history(
        self,
        *,
        project_id: int,
        node_id: str,
        instance_key: str | None = None,
    ) -> JsonObject: ...

    def story_show(self, *, story_id: int) -> JsonObject: ...

    def story_pending(self, *, project_id: int) -> JsonObject: ...

    def story_dependencies_inspect(self, *, project_id: int) -> JsonObject: ...

    def sprint_candidates(self, *, project_id: int) -> JsonObject: ...

    def sprint_history(self, *, project_id: int) -> JsonObject: ...

    def sprint_metrics(self, *, project_id: int) -> JsonObject: ...

    def sprint_status(
        self,
        *,
        project_id: int,
        sprint_id: int | None = None,
    ) -> JsonObject: ...

    def sprint_tasks(
        self,
        *,
        project_id: int,
        sprint_id: int | None = None,
    ) -> JsonObject: ...

    def sprint_task_show(
        self,
        *,
        project_id: int,
        task_id: int,
        sprint_id: int | None = None,
    ) -> JsonObject: ...

    def sprint_task_history(
        self,
        *,
        project_id: int,
        task_id: int,
        sprint_id: int | None = None,
    ) -> JsonObject: ...

    def context_pack(self, *, project_id: int, phase: str) -> JsonObject: ...

    def status(self, *, project_id: int) -> JsonObject: ...


class _Application(Protocol):
    """Application methods used by CLI handlers."""

    @property
    def reads(self) -> _ReadProjection:
        """Return the injected non-routing projection."""
        ...

    def position(self, *, project_id: int) -> WorkflowPosition:
        """Return one current position."""
        ...

    def create_project(self, request: CreateProjectCommand) -> TransitionResult: ...

    def bootstrap_vision(self, request: VisionBootstrapRequest) -> TransitionResult: ...

    def respond_to_vision(self, request: VisionResponseRequest) -> TransitionResult: ...

    def review_vision(self, request: VisionReviewRequest) -> TransitionResult: ...

    def begin_vision_revision(
        self,
        request: VisionRevisionRequest,
    ) -> TransitionResult: ...

    def respond_to_product_goal(
        self,
        request: ProductGoalResponseRequest,
    ) -> TransitionResult: ...

    def review_product_goal(
        self,
        request: ProductGoalReviewRequest,
    ) -> TransitionResult: ...

    def resolve_product_goal(
        self,
        request: ProductGoalOutcomeRequest,
    ) -> TransitionResult: ...

    def attach_repository(
        self,
        request: RepositoryAttachRequest,
    ) -> TransitionResult: ...

    def refresh_repository(
        self,
        request: RepositoryRefreshRequest,
    ) -> TransitionResult: ...

    def register_specification_source(
        self,
        request: SpecificationSourceRegistrationRequest,
    ) -> TransitionResult: ...

    def structure_specification(
        self,
        request: SpecificationStructuringRequest,
    ) -> TransitionResult: ...

    def review_specification(
        self,
        request: SpecificationReviewRequest,
    ) -> TransitionResult: ...

    def generate_backlog(self, request: DeliveryActionRequest) -> TransitionResult: ...

    def correct_backlog(
        self,
        request: BacklogCorrectionRequest,
    ) -> TransitionResult: ...

    def generate_roadmap(self, request: DeliveryActionRequest) -> TransitionResult: ...

    def generate_story(self, request: DeliveryActionRequest) -> TransitionResult: ...

    def correct_story_set(
        self,
        request: StorySetCorrectionRequest,
    ) -> TransitionResult: ...

    def generate_sprint(self, request: SprintPlanningRequest) -> TransitionResult: ...

    def backlog_review(self, project_id: int) -> JsonObject: ...

    def roadmap_review(self, project_id: int) -> JsonObject: ...

    def story_reviews(self, project_id: int) -> JsonObject: ...

    def sprint_plan_review(self, project_id: int) -> JsonObject: ...

    def decide_backlog(
        self,
        request: BacklogReviewRequest,
        *,
        expected: ExpectedPlanningReviewBinding,
    ) -> TransitionResult: ...

    def decide_roadmap(
        self,
        request: RoadmapReviewRequest,
        *,
        expected: ExpectedPlanningReviewBinding,
    ) -> TransitionResult: ...

    def decide_story(
        self,
        request: StoryReviewRequest,
        *,
        expected: ExpectedPlanningReviewBinding,
    ) -> TransitionResult: ...

    def decide_sprint_plan(
        self,
        request: SprintPlanReviewRequest,
        *,
        expected: ExpectedPlanningReviewBinding,
    ) -> TransitionResult: ...

    def apply_story_dependencies(
        self,
        request: StoryDependenciesApplyRequest,
    ) -> TransitionResult: ...

    def repair_story_readiness(
        self,
        request: StoryReadinessRepairRequest,
    ) -> TransitionResult: ...

    def reconcile_story_eligibility(
        self,
        request: StoryEligibilityReconcileRequest,
    ) -> JsonObject: ...

    def apply_story_sprint_selection(
        self,
        request: StorySprintSelectionRequest,
    ) -> JsonObject: ...

    def sprint_capacity_fit(
        self, *, project_id: int, max_story_points: int
    ) -> JsonObject: ...

    def apply_sprint_capacity_fit(
        self, request: SprintCapacityFitRequest
    ) -> JsonObject: ...

    def start_sprint(self, request: SprintStartRequest) -> TransitionResult: ...

    def retire_sprint_plan(
        self, request: SprintPlanRetirementRequest
    ) -> TransitionResult: ...

    def retire_historical_story_dependency(
        self, request: HistoricalStoryDependencyRetirementRequest
    ) -> TransitionResult: ...

    def sprint_retry_preview(
        self, *, project_id: int, sprint_id: int
    ) -> JsonObject: ...

    def retry_sprint(self, request: SprintRetryRequest) -> TransitionResult: ...

    def complete_task(self, request: CompleteTaskRequest) -> TransitionResult: ...

    def close_story(self, request: CloseStoryRequest) -> TransitionResult: ...

    def review_sprint(self, request: SprintReviewRequest) -> TransitionResult: ...

    def close_sprint(self, request: SprintCloseRequest) -> TransitionResult: ...

    def record_post_sprint_triage(
        self,
        request: PostSprintTriageRequest,
    ) -> TransitionResult: ...


type CommandHandler = Callable[[argparse.Namespace, _Application], int]


class _CliParseError(ValueError):
    """Raised when command arguments are invalid."""


class _ChecklistArgumentError(_CliParseError):
    """Checklist item syntax failures eligible for optional read diagnostics."""


class _ArgumentParser(argparse.ArgumentParser):
    """Argument parser that leaves JSON error rendering to the transport."""

    def error(self, message: str) -> NoReturn:
        if message.startswith("argument --checklist-item:"):
            raise _ChecklistArgumentError(message)
        raise _CliParseError(message)


class _ChecklistObjectPairs:
    """Preserve JSON object pairs until checklist duplicate checks complete."""

    def __init__(self, pairs: list[tuple[str, object]]) -> None:
        self.pairs = pairs


def _read_json_object(path_value: str) -> JsonObject:
    return _JSON_OBJECT.validate_json(Path(path_value).read_text(encoding="utf-8"))


def _write_json(payload: object) -> None:
    sys.stdout.write(f"{json.dumps(payload, sort_keys=True, default=str)}\n")


def _add_mutation_metadata(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project-id", type=int, required=True)
    parser.add_argument("--idempotency-key", required=True)
    parser.add_argument("--actor", required=True)
    parser.add_argument("--correlation-id")


def _parse_story_dependency(value: str) -> StoryDependencyEdgeRequest:
    """Parse DEPENDENT_ID:PREREQUISITE_ID:REASON into one typed edge."""
    parts = value.split(":", maxsplit=2)
    expected_parts = 3
    if len(parts) != expected_parts:
        message = "--dependency must be DEPENDENT_ID:PREREQUISITE_ID:REASON."
        raise argparse.ArgumentTypeError(message)
    try:
        return StoryDependencyEdgeRequest(
            dependent_story_id=int(parts[0]),
            prerequisite_story_id=int(parts[1]),
            reason=parts[2],
        )
    except (ValueError, ValidationError) as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _parse_story_readiness_repair(value: str) -> StoryReadinessRepair:
    """Parse STORY_ID:POINTS:RANK into one explicit typed repair."""
    parts = value.split(":", maxsplit=2)
    expected_parts = 3
    if len(parts) != expected_parts:
        message = "--repair must be STORY_ID:POINTS:RANK."
        raise argparse.ArgumentTypeError(message)
    try:
        return StoryReadinessRepair(
            story_id=int(parts[0]),
            story_points=int(parts[1]),
            rank=parts[2],
        )
    except (ValueError, ValidationError) as error:
        raise argparse.ArgumentTypeError(str(error)) from error


def _parse_checklist_item(value: str) -> tuple[str, str]:
    """Parse one strict checklist KEY=VALUE pair."""
    key, separator, result = value.partition("=")
    key = key.strip()
    result = result.strip()
    if not separator or not key or not result:
        message = "--checklist-item must be a nonblank KEY=VALUE pair."
        raise argparse.ArgumentTypeError(message)
    return key, result


def _read_checklist_json_object(path_value: str) -> _ChecklistObjectPairs:
    """Read one JSON object while preserving all of its source pairs."""
    try:
        contents = Path(path_value).read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        message = "--checklist-file must be valid UTF-8."
        raise ValueError(message) from error
    except OSError as error:
        message = f"--checklist-file could not be read: {path_value}."
        raise ValueError(message) from error
    try:
        decoded = json.loads(contents, object_pairs_hook=_ChecklistObjectPairs)
    except json.JSONDecodeError as error:
        message = "--checklist-file must contain valid JSON."
        raise ValueError(message) from error
    if not isinstance(decoded, _ChecklistObjectPairs):
        message = "--checklist-file must contain a JSON object."
        raise ValueError(message)
    return decoded


def _read_checklist_file(path_value: str) -> dict[str, str]:
    """Read one nonempty, normalized string-to-string checklist JSON object."""
    decoded = _read_checklist_json_object(path_value)
    if not decoded.pairs:
        message = "--checklist-file must contain a nonempty JSON object."
        raise ValueError(message)

    checklist_result: dict[str, str] = {}
    for key, result in decoded.pairs:
        normalized_key = key.strip()
        if not normalized_key:
            message = "--checklist-file must contain nonblank string keys."
            raise ValueError(message)
        if not isinstance(result, str):
            message = "--checklist-file must contain string values."
            raise ValueError(message)
        normalized_result = result.strip()
        if not normalized_result:
            message = "--checklist-file must contain nonblank string values."
            raise ValueError(message)
        if normalized_key in checklist_result:
            message = "--checklist-file keys must be unique."
            raise ValueError(message)
        checklist_result[normalized_key] = normalized_result
    return checklist_result


def _task_checklist_items(
    args: argparse.Namespace, application: _Application
) -> tuple[str, ...]:
    """Read exact canonical checklist text through the selected project's projection."""
    identity = parse_execution_instance_key(args.instance_key)
    if identity.kind != "task":
        raise ValueError("Checklist context requires a Task instance key.")
    result = application.reads.sprint_task_show(
        project_id=args.project_id, task_id=identity.entity_id
    )
    if result.get("ok") is not True:
        error = result.get("error")
        detail = error.get("message") if isinstance(error, dict) else None
        raise ValueError(
            detail
            if isinstance(detail, str)
            else "Task checklist context is unavailable."
        )
    data = result.get("data")
    task = data.get("task") if isinstance(data, dict) else None
    metadata_json = task.get("metadata_json") if isinstance(task, dict) else None
    if not isinstance(metadata_json, str):
        raise ValueError("Task metadata is invalid.")
    return parse_task_metadata(metadata_json).checklist_items


def _inline_checklist_result(checklist_items: list[tuple[str, str]]) -> dict[str, str]:
    checklist_result = dict(checklist_items)
    if len(checklist_result) != len(checklist_items):
        raise _ChecklistArgumentError("--checklist-item keys must be unique.")
    return checklist_result


def _resolve_checklist_entries(
    entries: tuple[tuple[str, str], ...], checklist_items: tuple[str, ...]
) -> dict[str, str]:
    """Preserve complete literal coverage and reject conflicting index readings."""
    literal_result = dict(entries)
    indexed_items = {
        str(index): item for index, item in enumerate(checklist_items, start=1)
    }
    indexed_result = (
        {indexed_items[key]: result for key, result in entries}
        if all(key in indexed_items for key, _result in entries)
        else None
    )
    required_keys = set(checklist_items)
    if literal_result.keys() == required_keys:
        if (
            indexed_result is not None
            and indexed_result.keys() == required_keys
            and indexed_result != literal_result
        ):
            raise ValueError(
                "Checklist literal and index readings differ; use --checklist-file."
            )
        return literal_result
    if indexed_result is None:
        raise ValueError(
            "Checklist indexes must be canonical 1-based item numbers within bounds; "
            "do not mix text and indexes. Use --checklist-file for exact keys."
        )
    if any(key in required_keys and key != indexed_items[key] for key, _ in entries):
        raise ValueError(
            "Checklist index collides with a different literal item; "
            "use --checklist-file."
        )
    return indexed_result


def _checklist_error_context(argv: list[str] | None) -> argparse.Namespace:
    """Recover only explicit selectors after checklist parsing has already failed."""
    arguments = sys.argv[1:] if argv is None else argv
    if arguments[:3] != ["sprint", "task", "complete"]:
        raise ValueError("Checklist syntax context is unavailable.")
    parser = _ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--project-id", type=int, required=True)
    parser.add_argument("--instance-key", required=True)
    args, _unknown = parser.parse_known_args(arguments[3:])
    return args


def _checklist_argument_message(
    error: _ChecklistArgumentError,
    *,
    args: argparse.Namespace | None,
    argv: list[str] | None,
    application: object | None,
) -> str:
    """Enrich syntax only when an injected scoped read safely succeeds."""
    if application is None:
        return str(error)
    try:
        context = args if args is not None else _checklist_error_context(argv)
        items = _task_checklist_items(context, cast("_Application", application))
    except Exception:  # noqa: BLE001 - Optional diagnostics never replace syntax errors.
        return str(error)
    return f"{error}\nValid checklist items:\n{format_checklist_items(items)}"


def _task_checklist_result(
    args: argparse.Namespace, application: _Application
) -> dict[str, str]:
    """Select exactly one semantic checklist input source."""
    checklist_files = cast("list[str] | None", args.checklist_files)
    if checklist_files is not None:
        if len(checklist_files) != 1:
            message = "--checklist-file may be provided exactly once."
            raise ValueError(message)
        return _read_checklist_file(checklist_files[0])

    checklist_items = cast("list[tuple[str, str]]", args.checklist_items)
    try:
        checklist_result = _inline_checklist_result(checklist_items)
    except _ChecklistArgumentError as error:
        raise _ChecklistArgumentError(
            _checklist_argument_message(
                error, args=args, argv=None, application=application
            )
        ) from error
    if any(
        re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", key) is not None
        for key in checklist_result
    ):
        try:
            items = _task_checklist_items(args, application)
        except Exception as error:
            message = f"Task checklist context could not be read: {error}"
            raise ValueError(message) from error
        try:
            return _resolve_checklist_entries(tuple(checklist_items), items)
        except ValueError as error:
            message = (
                f"{error}\nValid checklist items:\n{format_checklist_items(items)}"
            )
            raise ValueError(message) from error
    return checklist_result


def _install_artifact_history_reads(
    branches: dict[tuple[str, ...], argparse._SubParsersAction],
) -> None:
    for group, node_id in (
        ("vision", "vision.interview"),
        ("backlog", "backlog.generate"),
        ("roadmap", "planning.roadmap.generate"),
    ):
        history = branches[(group,)].add_parser("history")
        history.add_argument("--project-id", type=int, required=True)
        history.set_defaults(
            command_handler=_artifact_history,
            history_node_id=node_id,
        )


def _install_story_reads(
    story_sub: argparse._SubParsersAction,
    *,
    branches: dict[tuple[str, ...], argparse._SubParsersAction],
    parsers: dict[tuple[str, ...], argparse.ArgumentParser],
) -> None:
    show = story_sub.add_parser("show")
    show.add_argument("--story-id", type=int, required=True)
    show.set_defaults(command_handler=_story_show)
    pending = story_sub.add_parser("pending")
    pending.add_argument("--project-id", type=int, required=True)
    pending.set_defaults(command_handler=_story_pending)
    history = story_sub.add_parser("history")
    history.add_argument("--project-id", type=int, required=True)
    history.add_argument("--instance-key")
    history.set_defaults(
        command_handler=_artifact_history,
        history_node_id="planning.story.generate",
    )
    dependencies = story_sub.add_parser("dependencies")
    dependencies_sub = dependencies.add_subparsers(
        dest="dependency_action",
        required=True,
    )
    parsers[("story", "dependencies")] = dependencies
    branches[("story", "dependencies")] = dependencies_sub
    inspect = dependencies_sub.add_parser("inspect")
    inspect.add_argument("--project-id", type=int, required=True)
    inspect.set_defaults(command_handler=_story_dependencies)
    readiness = story_sub.add_parser("readiness")
    readiness_sub = readiness.add_subparsers(
        dest="readiness_action",
        required=True,
    )
    parsers[("story", "readiness")] = readiness
    branches[("story", "readiness")] = readiness_sub


def _install_sprint_reads(
    sprint_sub: argparse._SubParsersAction,
    *,
    branches: dict[tuple[str, ...], argparse._SubParsersAction],
    parsers: dict[tuple[str, ...], argparse.ArgumentParser],
) -> None:
    for action, handler in (
        ("candidates", _sprint_candidates),
        ("history", _sprint_history),
        ("metrics", _sprint_metrics),
        ("status", _sprint_status),
        ("tasks", _sprint_tasks),
    ):
        read = sprint_sub.add_parser(action)
        read.add_argument("--project-id", type=int, required=True)
        if action in {"status", "tasks"}:
            read.add_argument("--sprint-id", type=int)
        read.set_defaults(command_handler=handler)
    retry_preview = sprint_sub.add_parser("retry-preview")
    retry_preview.add_argument("--project-id", type=int, required=True)
    retry_preview.add_argument("--sprint-id", type=int, required=True)
    retry_preview.set_defaults(command_handler=_sprint_retry_preview)
    capacity_fit = sprint_sub.add_parser(
        "capacity-fit", help="Preview how the selected Stories fit a capacity."
    )
    capacity_fit.add_argument("--project-id", type=int, required=True)
    capacity_fit.add_argument("--max-story-points", type=int, required=True)
    capacity_fit.set_defaults(command_handler=_sprint_capacity_fit)
    task = sprint_sub.add_parser("task")
    task_sub = task.add_subparsers(dest="task_action", required=True)
    parsers[("sprint", "task")] = task
    branches[("sprint", "task")] = task_sub
    for action, handler in (
        ("show", _sprint_task_show),
        ("history", _sprint_task_history),
    ):
        read = task_sub.add_parser(action)
        read.add_argument("--project-id", type=int, required=True)
        read.add_argument("--task-id", type=int, required=True)
        read.add_argument("--sprint-id", type=int)
        read.set_defaults(command_handler=handler)


def _install_read_commands(
    subparsers: argparse._SubParsersAction,
    *,
    branches: dict[tuple[str, ...], argparse._SubParsersAction],
    parsers: dict[tuple[str, ...], argparse.ArgumentParser],
) -> None:
    for group in (
        "vision",
        "goal",
        "repository",
        "specification",
        "backlog",
        "roadmap",
        "story",
        "sprint",
    ):
        group_parser = subparsers.add_parser(group)
        group_sub = group_parser.add_subparsers(
            dest=f"{group}_action",
            required=True,
        )
        parsers[(group,)] = group_parser
        branches[(group,)] = group_sub
    for group, handler in (
        ("vision", _vision_status),
        ("goal", _goal_status),
        ("repository", _repository_status),
        ("specification", _specification_status),
    ):
        status_read = branches[(group,)].add_parser("status")
        status_read.add_argument("--project-id", type=int, required=True)
        status_read.set_defaults(command_handler=handler)
    _install_artifact_history_reads(branches)
    for group, action, handler in (
        ("backlog", "review", _backlog_review),
        ("roadmap", "review", _roadmap_review),
        ("story", "reviews", _story_reviews),
        ("sprint", "plan-review", _sprint_plan_review),
    ):
        review = branches[(group,)].add_parser(action)
        review.add_argument("--project-id", type=int, required=True)
        review.set_defaults(command_handler=handler)
    _install_story_reads(
        branches[("story",)],
        branches=branches,
        parsers=parsers,
    )
    _install_sprint_reads(
        branches[("sprint",)],
        branches=branches,
        parsers=parsers,
    )
    context = subparsers.add_parser("context")
    context_sub = context.add_subparsers(dest="context_action", required=True)
    context_pack = context_sub.add_parser("pack")
    context_pack.add_argument("--project-id", type=int, required=True)
    context_pack.add_argument("--phase", default="sprint-planning")
    context_pack.set_defaults(command_handler=_context_pack)
    status = subparsers.add_parser("status")
    status.add_argument("--project-id", type=int, required=True)
    status.set_defaults(command_handler=_status)


def _semantic_leaf(
    subparsers: argparse._SubParsersAction,
    name: str,
    handler: CommandHandler,
) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(name)
    _add_mutation_metadata(parser)
    parser.set_defaults(command_handler=handler)
    return parser


def _install_planning_action_mutations(
    branches: dict[tuple[str, ...], argparse._SubParsersAction],
) -> None:
    """Install the retained task-specific planning action transports."""
    dependency_apply = _semantic_leaf(
        branches[("story", "dependencies")],
        "apply",
        _story_dependencies_apply,
    )
    dependency_apply.add_argument(
        "--story-id",
        dest="selected_story_ids",
        action="append",
        type=int,
        required=True,
    )
    dependency_apply.add_argument(
        "--dependency",
        dest="reviewed_edges",
        action="append",
        type=_parse_story_dependency,
        default=None,
    )
    dependency_apply.add_argument(
        "--selected-scope-fingerprint",
        required=True,
    )
    dependency_retire = _semantic_leaf(
        branches[("story", "dependencies")],
        "retire-historical",
        _historical_dependency_retire,
    )
    dependency_retire.add_argument("--dependency-id", type=int, required=True)
    for name in (
        "dependency-fingerprint",
        "expected-decision-fingerprint",
        "rationale",
    ):
        dependency_retire.add_argument("--" + name, required=True)
    readiness_repair = _semantic_leaf(
        branches[("story", "readiness")],
        "repair",
        _story_readiness_repair,
    )
    readiness_repair.add_argument(
        "--repair",
        dest="repairs",
        action="append",
        type=_parse_story_readiness_repair,
        required=True,
    )
    eligibility = branches[("story",)].add_parser("eligibility")
    eligibility_sub = eligibility.add_subparsers(
        dest="eligibility_action",
        required=True,
    )
    reconcile = _semantic_leaf(
        eligibility_sub,
        "reconcile",
        _story_eligibility_reconcile,
    )
    reconcile.add_argument("--story-id", dest="story_ids", action="append", type=int)
    selection = branches[("story",)].add_parser("sprint-selection")
    selection_sub = selection.add_subparsers(
        dest="sprint_selection_action",
        required=True,
    )
    for intent in ("select", "remove", "defer"):
        mutation = _semantic_leaf(
            selection_sub,
            intent,
            _story_sprint_selection,
        )
        mutation.add_argument("--story-id", type=int, required=True)
        mutation.add_argument("--expected-state-fingerprint", required=True)
        mutation.add_argument("--rationale")
        mutation.set_defaults(selection_intent=intent)
    retry = _semantic_leaf(branches[("sprint",)], "retry", _sprint_retry)
    retry.add_argument("--sprint-id", type=int, required=True)
    retry.add_argument("--confirm", action="store_true", required=True)
    retry.add_argument("--expected-state-fingerprint", required=True)
    retry.add_argument("--rationale", required=True)
    start = _semantic_leaf(branches[("sprint",)], "start", _sprint_start)
    start.add_argument("--instance-key")
    capacity_apply = _semantic_leaf(
        branches[("sprint",)], "apply-capacity-fit", _apply_sprint_capacity_fit
    )
    capacity_apply.add_argument("--max-story-points", type=int, required=True)
    capacity_apply.add_argument("--expected-fingerprint", required=True)
    plan = branches[("sprint",)].add_parser("plan")
    plan_sub = plan.add_subparsers(dest="sprint_plan_action", required=True)
    retire = _semantic_leaf(plan_sub, "retire", _sprint_plan_retire)
    for name in (
        "sprint-plan-artifact-id",
        "sprint-plan-artifact-decision-id",
        "sprint-id",
    ):
        retire.add_argument("--" + name, type=int, required=True)
    for name in ("plan-fingerprint", "expected-decision-fingerprint", "rationale"):
        retire.add_argument("--" + name, required=True)


def _install_execution_action_mutations(
    branches: dict[tuple[str, ...], argparse._SubParsersAction],
) -> None:
    """Install strict semantic execution and post-Sprint triage commands."""
    complete = _semantic_leaf(
        branches[("sprint", "task")],
        "complete",
        _task_complete,
    )
    complete.add_argument("--instance-key", required=True)
    complete.add_argument("--outcome-summary", required=True)
    complete.add_argument(
        "--uncommitted",
        action="store_true",
        help=(
            "Acknowledge full acceptance with dirty or unavailable repository evidence."
        ),
    )
    complete.add_argument(
        "--worktree",
        dest="worktree_path",
        metavar="PATH",
        help="Select a worktree belonging to the active Repository Binding.",
    )
    complete.add_argument(
        "--artifact-ref",
        dest="artifact_refs",
        action="append",
        required=True,
    )
    complete.add_argument(
        "--acceptance-result",
        choices=("partially_met", "fully_met"),
        required=True,
    )
    checklist_source = complete.add_mutually_exclusive_group(required=True)
    checklist_source.add_argument(
        "--checklist-item",
        dest="checklist_items",
        action="append",
        type=_parse_checklist_item,
        metavar="KEY=VALUE",
        help=(
            "Repeat exact text or stored 1-based indexes for each result; the first "
            "'=' separates the key and values may contain '='. Complete literal "
            "coverage is preserved unless a full index reading differs. "
            "Use --checklist-file for keys containing '=' or numeric collisions."
        ),
    )
    checklist_source.add_argument(
        "--checklist-file",
        dest="checklist_files",
        action="append",
        metavar="PATH",
        help=(
            "Read one UTF-8 JSON object with nonblank string keys and results; "
            "use exactly one checklist source."
        ),
    )
    story_close = _semantic_leaf(branches[("story",)], "close", _story_close)
    story_close.add_argument("--instance-key", required=True)
    story_close.add_argument("--resolution", required=True)
    story_close.add_argument("--delivered", required=True)
    story_close.add_argument("--evidence", required=True)
    story_close.add_argument("--known-gaps", required=True)
    sprint_review = _semantic_leaf(
        branches[("sprint",)],
        "review",
        _sprint_review,
    )
    sprint_review.add_argument("--instance-key", required=True)
    sprint_close = _semantic_leaf(
        branches[("sprint",)],
        "close",
        _sprint_close,
    )
    sprint_close.add_argument("--instance-key", required=True)
    triage = _semantic_leaf(branches[("sprint",)], "triage", _sprint_triage)
    triage.add_argument("--instance-key", required=True)
    triage.add_argument(
        "--impact",
        choices=("none", "backlog", "specification"),
        required=True,
    )
    triage_source = triage.add_mutually_exclusive_group(required=True)
    triage_source.add_argument(
        "--file",
        dest="triage_files",
        action="append",
        metavar="PATH",
        help="Read one JSON object; supply --file exactly once.",
    )
    triage_source.add_argument(
        "--summary",
        dest="triage_summaries",
        action="append",
        metavar="TEXT",
        help="Record one nonblank summary with --impact none; preserves exact text.",
    )


def _install_specification_mutations(
    specification_sub: argparse._SubParsersAction,
) -> None:
    """Install source capture, structuring, and exact human review commands."""
    specification_source = specification_sub.add_parser("source")
    specification_source_sub = specification_source.add_subparsers(
        dest="specification_source_action",
        required=True,
    )
    source_register = _semantic_leaf(
        specification_source_sub,
        "register",
        _specification_source_register,
    )
    source_register.add_argument("--source-path", required=True)
    source_register.add_argument(
        "--preparation-capability",
        choices=("grill-with-docs",),
        required=True,
    )
    source_register.add_argument("--adr-path", dest="adr_paths", action="append")
    _semantic_leaf(specification_sub, "structure", _specification_structure)
    specification_review = _semantic_leaf(
        specification_sub,
        "review",
        _specification_review,
    )
    specification_review.add_argument(
        "--decision", choices=("accepted", "rejected", "feedback"), required=True
    )
    specification_review.add_argument("--rationale", required=True)


def _install_lifecycle_mutations(
    branches: dict[tuple[str, ...], argparse._SubParsersAction],
) -> None:
    _semantic_leaf(branches[("vision",)], "bootstrap", _vision_bootstrap)
    vision_respond = _semantic_leaf(branches[("vision",)], "respond", _vision_respond)
    vision_respond.add_argument("--text", required=True)
    vision_review = _semantic_leaf(branches[("vision",)], "review", _vision_review)
    vision_review.add_argument(
        "--decision", choices=("accepted", "rejected", "feedback"), required=True
    )
    vision_review.add_argument("--rationale", required=True)
    vision_revision = _semantic_leaf(
        branches[("vision",)], "revision", _vision_revision
    )
    vision_revision.add_argument("--reason", required=True)

    goal_respond = _semantic_leaf(branches[("goal",)], "respond", _goal_respond)
    goal_respond.add_argument("--text", required=True)
    goal_review = _semantic_leaf(branches[("goal",)], "review", _goal_review)
    goal_review.add_argument(
        "--decision", choices=("accepted", "rejected", "feedback"), required=True
    )
    goal_review.add_argument("--rationale", required=True)
    for action, outcome in (("complete", "fulfilled"), ("abandon", "abandoned")):
        goal_outcome = _semantic_leaf(branches[("goal",)], action, _goal_outcome)
        goal_outcome.add_argument("--rationale", required=True)
        goal_outcome.set_defaults(goal_outcome=outcome)

    repository_attach = _semantic_leaf(
        branches[("repository",)], "attach", _repository_attach
    )
    repository_attach.add_argument("--path", required=True)
    _semantic_leaf(branches[("repository",)], "refresh", _repository_refresh)

    _install_specification_mutations(branches[("specification",)])

    for group, handler in (
        ("backlog", _backlog_generate),
        ("roadmap", _roadmap_generate),
        ("story", _story_generate),
    ):
        generate = _semantic_leaf(branches[(group,)], "generate", handler)
        generate.add_argument("--instance-key", required=group == "story")

    backlog_correct = _semantic_leaf(
        branches[("backlog",)],
        "correct",
        _backlog_correct,
    )
    backlog_correct.add_argument("--guidance", required=True)
    backlog_correct.add_argument("--expected-decision-fingerprint", required=True)
    backlog_correct.add_argument(
        "--accepted-backlog-artifact-id",
        type=int,
        required=True,
    )
    backlog_correct.add_argument(
        "--accepted-backlog-artifact-fingerprint",
        required=True,
    )

    story_correct = _semantic_leaf(
        branches[("story",)],
        "correct",
        _story_correct,
    )
    story_correct.add_argument("--instance-key", required=True)
    story_correct.add_argument("--expected-decision-fingerprint", required=True)
    story_correct.add_argument(
        "--accepted-story-artifact-id",
        type=int,
        required=True,
    )
    story_correct.add_argument(
        "--accepted-story-artifact-fingerprint",
        required=True,
    )

    for group, handler in (
        ("backlog", _backlog_decide),
        ("roadmap", _roadmap_decide),
        ("sprint", _sprint_decide),
    ):
        review = _semantic_leaf(branches[(group,)], "decide", handler)
        review.add_argument(
            "--decision",
            choices=("accepted", "rejected", "feedback"),
            required=True,
        )
        review.add_argument("--rationale", required=True)
    story_review = _semantic_leaf(branches[("story",)], "decide", _story_decide)
    story_review.add_argument(
        "--decision",
        choices=("accepted", "rejected", "feedback"),
        required=True,
    )
    story_review.add_argument("--rationale", required=True)

    _install_planning_action_mutations(branches)
    _install_execution_action_mutations(branches)

    sprint_generate = _semantic_leaf(
        branches[("sprint",)],
        "generate",
        _sprint_generate,
    )
    sprint_generate.add_argument("--input", dest="user_input")
    sprint_generate.add_argument("--selected-story-ids", nargs="+", type=int)
    sprint_generate.add_argument("--max-story-points", type=int)
    sprint_generate.add_argument("--team-name")


def build_parser() -> argparse.ArgumentParser:
    """Build the graph-backed command tree."""
    parser = _ArgumentParser(prog="agileforge")
    parser.add_argument("--version", action="version", version=agileforge_version())
    subparsers = parser.add_subparsers(
        dest="group",
        required=True,
        parser_class=_ArgumentParser,
    )

    branches: dict[tuple[str, ...], argparse._SubParsersAction] = {(): subparsers}
    parsers: dict[tuple[str, ...], argparse.ArgumentParser] = {}

    project = subparsers.add_parser("project")
    project_sub = project.add_subparsers(dest="project_action", required=True)
    parsers[("project",)] = project
    branches[("project",)] = project_sub
    project_list = project_sub.add_parser("list")
    project_list.set_defaults(command_handler=_project_list)
    project_show = project_sub.add_parser("show")
    project_show.add_argument("--project-id", type=int, required=True)
    project_show.set_defaults(command_handler=_project_show)
    create = project_sub.add_parser("create")
    create.add_argument("--name", required=True)
    create.add_argument("--description")
    create.add_argument("--repository-path")
    create.add_argument("--idempotency-key", required=True)
    create.add_argument("--actor", required=True)
    create.set_defaults(command_handler=_create_project)
    workflow = subparsers.add_parser("workflow")
    workflow_sub = workflow.add_subparsers(dest="workflow_action", required=True)
    next_command = workflow_sub.add_parser("next")
    next_command.add_argument("--project-id", type=int, required=True)
    next_command.set_defaults(command_handler=_workflow_next)
    position = workflow_sub.add_parser("position")
    position.add_argument("--project-id", type=int, required=True)
    position.add_argument("--include-optional", action="store_true")
    position.set_defaults(command_handler=_workflow_position)

    _install_read_commands(
        subparsers,
        branches=branches,
        parsers=parsers,
    )
    _install_lifecycle_mutations(branches)

    return parser


def _emit_read(result: JsonObject) -> int:
    _write_json(result)
    return 0 if result.get("ok") is True else 1


def _project_list(_args: argparse.Namespace, application: _Application) -> int:
    return _emit_read(application.reads.project_list())


def _project_show(args: argparse.Namespace, application: _Application) -> int:
    return _emit_read(application.reads.project_show(project_id=args.project_id))


def _repository_status(args: argparse.Namespace, application: _Application) -> int:
    return _emit_read(application.reads.repository_status(project_id=args.project_id))


def _vision_status(args: argparse.Namespace, application: _Application) -> int:
    return _emit_read(application.reads.vision_status(project_id=args.project_id))


def _goal_status(args: argparse.Namespace, application: _Application) -> int:
    return _emit_read(application.reads.product_goal_status(project_id=args.project_id))


def _specification_status(
    args: argparse.Namespace,
    application: _Application,
) -> int:
    return _emit_read(
        application.reads.specification_review(project_id=args.project_id)
    )


def _confirm_specification_review(
    packet: JsonObject,
    *,
    decision: str,
) -> bool:
    """Display the captured packet before obtaining the human confirmation."""
    rendered = json.dumps(packet, indent=2, sort_keys=True, ensure_ascii=False)
    sys.stderr.write(f"Exact Specification review packet:\n{rendered}\n")
    sys.stderr.write(f"Confirm {decision} for this exact candidate? [y/N] ")
    sys.stderr.flush()
    try:
        answer = sys.stdin.readline()
    except OSError:
        return False
    return answer.strip().casefold() in {"y", "yes"}


def _backlog_review(args: argparse.Namespace, application: _Application) -> int:
    return _emit_human_planning_review(application.backlog_review(args.project_id))


def _roadmap_review(args: argparse.Namespace, application: _Application) -> int:
    return _emit_human_planning_review(application.roadmap_review(args.project_id))


def _story_reviews(args: argparse.Namespace, application: _Application) -> int:
    return _emit_human_planning_review(application.story_reviews(args.project_id))


def _sprint_plan_review(args: argparse.Namespace, application: _Application) -> int:
    return _emit_human_planning_review(application.sprint_plan_review(args.project_id))


def _artifact_history(args: argparse.Namespace, application: _Application) -> int:
    return _emit_read(
        application.reads.artifact_history(
            project_id=args.project_id,
            node_id=args.history_node_id,
            instance_key=getattr(args, "instance_key", None),
        )
    )


def _story_show(args: argparse.Namespace, application: _Application) -> int:
    return _emit_read(application.reads.story_show(story_id=args.story_id))


def _story_pending(args: argparse.Namespace, application: _Application) -> int:
    return _emit_read(application.reads.story_pending(project_id=args.project_id))


def _story_dependencies(
    args: argparse.Namespace,
    application: _Application,
) -> int:
    return _emit_read(
        application.reads.story_dependencies_inspect(project_id=args.project_id)
    )


def _sprint_candidates(args: argparse.Namespace, application: _Application) -> int:
    return _emit_read(application.reads.sprint_candidates(project_id=args.project_id))


def _sprint_capacity_fit(args: argparse.Namespace, application: _Application) -> int:
    return _emit_read(
        application.sprint_capacity_fit(
            project_id=args.project_id, max_story_points=args.max_story_points
        )
    )


def _apply_sprint_capacity_fit(
    args: argparse.Namespace, application: _Application
) -> int:
    return _emit_read(
        application.apply_sprint_capacity_fit(
            SprintCapacityFitRequest(
                project_id=args.project_id,
                max_story_points=args.max_story_points,
                expected_fingerprint=args.expected_fingerprint,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _sprint_history(args: argparse.Namespace, application: _Application) -> int:
    return _emit_read(application.reads.sprint_history(project_id=args.project_id))


def _sprint_metrics(args: argparse.Namespace, application: _Application) -> int:
    return _emit_read(application.reads.sprint_metrics(project_id=args.project_id))


def _sprint_status(args: argparse.Namespace, application: _Application) -> int:
    return _emit_read(
        application.reads.sprint_status(
            project_id=args.project_id,
            sprint_id=args.sprint_id,
        )
    )


def _sprint_retry_preview(
    args: argparse.Namespace,
    application: _Application,
) -> int:
    return _emit_read(
        application.sprint_retry_preview(
            project_id=args.project_id,
            sprint_id=args.sprint_id,
        )
    )


def _sprint_tasks(args: argparse.Namespace, application: _Application) -> int:
    return _emit_read(
        application.reads.sprint_tasks(
            project_id=args.project_id,
            sprint_id=args.sprint_id,
        )
    )


def _sprint_task_show(args: argparse.Namespace, application: _Application) -> int:
    return _emit_read(
        application.reads.sprint_task_show(
            project_id=args.project_id,
            task_id=args.task_id,
            sprint_id=args.sprint_id,
        )
    )


def _sprint_task_history(
    args: argparse.Namespace,
    application: _Application,
) -> int:
    return _emit_read(
        application.reads.sprint_task_history(
            project_id=args.project_id,
            task_id=args.task_id,
            sprint_id=args.sprint_id,
        )
    )


def _context_pack(args: argparse.Namespace, application: _Application) -> int:
    return _emit_read(
        application.reads.context_pack(
            project_id=args.project_id,
            phase=args.phase,
        )
    )


def _status(args: argparse.Namespace, application: _Application) -> int:
    return _emit_read(application.reads.status(project_id=args.project_id))


def _create_project(args: argparse.Namespace, application: _Application) -> int:
    return _emit_result(
        application.create_project(
            CreateProjectCommand(
                name=args.name,
                description=args.description,
                repository_path=args.repository_path,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
            )
        )
    )


def _vision_bootstrap(args: argparse.Namespace, application: _Application) -> int:
    return _emit_result(
        application.bootstrap_vision(
            VisionBootstrapRequest(
                project_id=args.project_id,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _vision_respond(args: argparse.Namespace, application: _Application) -> int:
    return _emit_result(
        application.respond_to_vision(
            VisionResponseRequest(
                project_id=args.project_id,
                text=args.text,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _vision_review(args: argparse.Namespace, application: _Application) -> int:
    decision = cast("Literal['accepted', 'rejected', 'feedback']", args.decision)
    return _emit_result(
        application.review_vision(
            VisionReviewRequest(
                project_id=args.project_id,
                decision=decision,
                rationale=args.rationale,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _vision_revision(args: argparse.Namespace, application: _Application) -> int:
    return _emit_result(
        application.begin_vision_revision(
            VisionRevisionRequest(
                project_id=args.project_id,
                reason=args.reason,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _goal_respond(args: argparse.Namespace, application: _Application) -> int:
    return _emit_result(
        application.respond_to_product_goal(
            ProductGoalResponseRequest(
                project_id=args.project_id,
                text=args.text,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _goal_review(args: argparse.Namespace, application: _Application) -> int:
    decision = cast("Literal['accepted', 'rejected', 'feedback']", args.decision)
    return _emit_result(
        application.review_product_goal(
            ProductGoalReviewRequest(
                project_id=args.project_id,
                decision=decision,
                rationale=args.rationale,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _goal_outcome(args: argparse.Namespace, application: _Application) -> int:
    outcome = cast("Literal['fulfilled', 'abandoned']", args.goal_outcome)
    return _emit_result(
        application.resolve_product_goal(
            ProductGoalOutcomeRequest(
                project_id=args.project_id,
                outcome=outcome,
                rationale=args.rationale,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _repository_attach(args: argparse.Namespace, application: _Application) -> int:
    return _emit_result(
        application.attach_repository(
            RepositoryAttachRequest(
                project_id=args.project_id,
                path=args.path,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _repository_refresh(args: argparse.Namespace, application: _Application) -> int:
    return _emit_result(
        application.refresh_repository(
            RepositoryRefreshRequest(
                project_id=args.project_id,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _specification_source_register(
    args: argparse.Namespace,
    application: _Application,
) -> int:
    return _emit_result(
        application.register_specification_source(
            SpecificationSourceRegistrationRequest(
                project_id=args.project_id,
                source_path=args.source_path,
                preparation_capability=args.preparation_capability,
                adr_paths=tuple(args.adr_paths or ()),
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _specification_structure(
    args: argparse.Namespace,
    application: _Application,
) -> int:
    return _emit_result(
        application.structure_specification(
            SpecificationStructuringRequest(
                project_id=args.project_id,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _specification_review(
    args: argparse.Namespace,
    application: _Application,
) -> int:
    decision = cast("Literal['accepted', 'rejected', 'feedback']", args.decision)
    packet = application.reads.specification_review(project_id=args.project_id)
    data = packet.get("data")
    candidate = data.get("candidate") if isinstance(data, dict) else None
    expected_candidate_fingerprint = (
        candidate.get("candidate_fingerprint") if isinstance(candidate, dict) else None
    )
    if not isinstance(expected_candidate_fingerprint, str) or not (
        expected_candidate_fingerprint.strip()
    ):
        message = (
            "Specification review requires the exact current review packet. "
            "Run specification status and retry."
        )
        raise ValueError(message)
    if not _confirm_specification_review(packet, decision=decision):
        message = "Specification review cancelled before any decision was recorded."
        raise ValueError(message)
    return _emit_result(
        application.review_specification(
            SpecificationReviewRequest(
                project_id=args.project_id,
                decision=decision,
                rationale=args.rationale,
                expected_candidate_fingerprint=expected_candidate_fingerprint,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _delivery_action_request(args: argparse.Namespace) -> DeliveryActionRequest:
    return DeliveryActionRequest(
        project_id=args.project_id,
        instance_key=args.instance_key,
        idempotency_key=args.idempotency_key,
        actor=args.actor,
        correlation_id=args.correlation_id,
    )


def _backlog_generate(args: argparse.Namespace, application: _Application) -> int:
    return _emit_result(application.generate_backlog(_delivery_action_request(args)))


def _backlog_correct(args: argparse.Namespace, application: _Application) -> int:
    return _emit_result(
        application.correct_backlog(
            BacklogCorrectionRequest(
                project_id=args.project_id,
                expected_decision_fingerprint=(args.expected_decision_fingerprint),
                accepted_backlog_artifact_id=args.accepted_backlog_artifact_id,
                accepted_backlog_artifact_fingerprint=(
                    args.accepted_backlog_artifact_fingerprint
                ),
                guidance=args.guidance,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _roadmap_generate(args: argparse.Namespace, application: _Application) -> int:
    return _emit_result(application.generate_roadmap(_delivery_action_request(args)))


def _story_generate(args: argparse.Namespace, application: _Application) -> int:
    return _emit_result(application.generate_story(_delivery_action_request(args)))


def _story_correct(args: argparse.Namespace, application: _Application) -> int:
    return _emit_result(
        application.correct_story_set(
            StorySetCorrectionRequest(
                project_id=args.project_id,
                instance_key=args.instance_key,
                expected_decision_fingerprint=(args.expected_decision_fingerprint),
                accepted_story_artifact_id=args.accepted_story_artifact_id,
                accepted_story_artifact_fingerprint=(
                    args.accepted_story_artifact_fingerprint
                ),
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _sprint_generate(args: argparse.Namespace, application: _Application) -> int:
    return _emit_result(
        application.generate_sprint(
            SprintPlanningRequest(
                project_id=args.project_id,
                guidance=args.user_input,
                selected_story_ids=tuple(args.selected_story_ids or ()),
                max_story_points=args.max_story_points,
                team_name=args.team_name,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _review_object(value: object, label: str) -> dict[str, object]:
    if not isinstance(value, dict):
        message = f"{label} is unavailable."
        raise ValueError(message)
    return cast("dict[str, object]", value)


def _review_items(value: object, label: str) -> list[object]:
    if not isinstance(value, list):
        message = f"{label} is unavailable."
        raise ValueError(message)
    return cast("list[object]", value)


def _review_text(value: object) -> str:
    if value is None:
        return "Not specified"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, str | int):
        return str(value)
    raise ValueError("Planning review text is invalid.")


def _list_lines(label: str, value: object, *, indent: str = "") -> list[str]:
    items = _review_items(value, label)
    lines = [f"{indent}{label}:"]
    lines.extend(f"{indent}- {_review_text(item)}" for item in items)
    if not items:
        lines.append(f"{indent}- None")
    return lines


def _specification_lines(value: object, *, indent: str = "") -> list[str]:
    lines = [f"{indent}Specification evidence:"]
    for raw_item in _review_items(value, "Specification evidence"):
        item = _review_object(raw_item, "Specification evidence item")
        lines.extend(
            [
                f"{indent}- Title: {_review_text(item.get('title'))}",
                f"{indent}  Statement: {_review_text(item.get('statement'))}",
                f"{indent}  Level: {_review_text(item.get('level'))}",
                f"{indent}  Acceptance criteria:",
                *(
                    f"{indent}  - {_review_text(criterion)}"
                    for criterion in _review_items(
                        item.get("acceptance_criteria"),
                        "Specification acceptance criteria",
                    )
                ),
                (
                    f"{indent}  Verification: "
                    f"{_review_text(item.get('verification_method'))}"
                ),
            ]
        )
    return lines


def _backlog_item_lines(value: object, *, indent: str = "") -> list[str]:
    item = _review_object(value, "Backlog item")
    lines = [
        f"{indent}Requirement: {_review_text(item.get('requirement'))}",
        f"{indent}Priority: {_review_text(item.get('priority'))}",
        f"{indent}Value driver: {_review_text(item.get('value_driver'))}",
        f"{indent}Justification: {_review_text(item.get('justification'))}",
        f"{indent}Estimated effort: {_review_text(item.get('estimated_effort'))}",
    ]
    if item.get("technical_note") is not None:
        lines.append(
            f"{indent}Implementation note: {_review_text(item['technical_note'])}"
        )
    lines.extend(
        _specification_lines(item.get("specification_evidence"), indent=indent)
    )
    return lines


def _backlog_review_lines(candidate: dict[str, object]) -> list[str]:
    lines = ["Backlog review"]
    for item in _review_items(candidate.get("backlog_items"), "Backlog items"):
        lines.extend(["", *_backlog_item_lines(item)])
    lines.extend(
        [
            "",
            f"Complete: {_review_text(candidate.get('is_complete'))}",
            *_list_lines("Clarifying questions", candidate.get("clarifying_questions")),
        ]
    )
    return lines


def _roadmap_review_lines(candidate: dict[str, object]) -> list[str]:
    lines = [
        "Roadmap review",
        f"Summary: {_review_text(candidate.get('roadmap_summary'))}",
    ]
    for raw_release in _review_items(
        candidate.get("roadmap_releases"), "Roadmap releases"
    ):
        release = _review_object(raw_release, "Roadmap release")
        lines.extend(
            [
                "",
                f"Release: {_review_text(release.get('release_name'))}",
                f"Theme: {_review_text(release.get('theme'))}",
                f"Focus: {_review_text(release.get('focus_area'))}",
                f"Reasoning: {_review_text(release.get('reasoning'))}",
                "Included requirements:",
            ]
        )
        for item in _review_items(
            release.get("backlog_items"), "Roadmap Backlog items"
        ):
            lines.extend(_backlog_item_lines(item, indent="  "))
    lines.extend(
        [
            "",
            f"Complete: {_review_text(candidate.get('is_complete'))}",
            *_list_lines("Clarifying questions", candidate.get("clarifying_questions")),
        ]
    )
    return lines


_INVEST_DIMENSION_NAMES: tuple[str, ...] = (
    "independent",
    "negotiable",
    "valuable",
    "estimable",
    "small",
    "testable",
)


def _is_substantive_story_text(value: object) -> bool:
    return bool(
        isinstance(value, str) and value.strip() and not is_story_sentinel_text(value)
    )


def _is_well_formed_invest_dimension(dim: object) -> bool:
    if not isinstance(dim, dict):
        return False
    dim_dict = cast("dict[str, object]", dim)
    if set(dim_dict.keys()) != {"result", "rationale", "evidence"}:
        return False
    result = dim_dict.get("result")
    rationale = dim_dict.get("rationale")
    evidence = dim_dict.get("evidence")
    if not isinstance(result, str) or result not in {"pass", "concern", "fail"}:
        return False
    if not _is_substantive_story_text(rationale):
        return False
    return _is_substantive_story_text(evidence)


def _is_well_formed_invest_assessment(assessment: object) -> bool:
    if not isinstance(assessment, dict):
        return False
    assessment_dict = cast("dict[str, object]", assessment)
    if set(assessment_dict.keys()) != set(_INVEST_DIMENSION_NAMES):
        return False
    return all(
        _is_well_formed_invest_dimension(assessment_dict.get(dim_name))
        for dim_name in _INVEST_DIMENSION_NAMES
    )


_STORY_REQUIRED_TEXT_FIELDS: tuple[str, ...] = (
    "story_title",
    "statement",
    "effort_rationale",
    "order_rationale",
)


def _is_story_item_acceptable(item: object) -> bool:
    if not isinstance(item, dict):
        return False
    item_dict = cast("dict[str, object]", item)
    acceptance_criteria = item_dict.get("acceptance_criteria")
    return (
        _is_well_formed_invest_assessment(item_dict.get("invest_assessment"))
        and all(
            _is_substantive_story_text(item_dict.get(field_name))
            for field_name in _STORY_REQUIRED_TEXT_FIELDS
        )
        and isinstance(acceptance_criteria, list)
        and bool(acceptance_criteria)
        and all(
            _is_substantive_story_text(criterion) for criterion in acceptance_criteria
        )
    )


def _is_story_review_acceptable(review: object) -> bool:
    if not isinstance(review, dict):
        return False
    review_dict = cast("dict[str, object]", review)
    if review_dict.get("candidate_available") is False:
        return False
    candidate = review_dict.get("candidate")
    if not isinstance(candidate, dict):
        return False
    candidate_dict = cast("dict[str, object]", candidate)
    clarifying_questions = candidate_dict.get("clarifying_questions")
    story_items = candidate_dict.get("story_items")
    return (
        candidate_dict.get("is_complete") is True
        and isinstance(clarifying_questions, list)
        and not clarifying_questions
        and isinstance(story_items, list)
        and bool(story_items)
        and all(_is_story_item_acceptable(item) for item in story_items)
    )


def _sentinel_mapping_fields(
    value: dict[str, object],
    *,
    prefix: str,
    field_names: tuple[str, ...],
) -> tuple[str, ...]:
    return tuple(
        f"{prefix}.{field_name}"
        for field_name in field_names
        if is_story_sentinel_text(value.get(field_name))
    )


def _story_item_sentinel_fields(
    item: dict[str, object],
    *,
    index: int,
) -> tuple[str, ...]:
    prefix = f"story_items[{index}]"
    fields = list(
        _sentinel_mapping_fields(
            item,
            prefix=prefix,
            field_names=_STORY_REQUIRED_TEXT_FIELDS,
        )
    )
    criteria = item.get("acceptance_criteria")
    if isinstance(criteria, list):
        fields.extend(
            f"{prefix}.acceptance_criteria[{criterion_index}]"
            for criterion_index, criterion in enumerate(criteria)
            if is_story_sentinel_text(criterion)
        )
    assessment = item.get("invest_assessment")
    if not isinstance(assessment, dict):
        return tuple(fields)
    assessment_dict = cast("dict[str, object]", assessment)
    for dimension_name in _INVEST_DIMENSION_NAMES:
        dimension = assessment_dict.get(dimension_name)
        if isinstance(dimension, dict):
            fields.extend(
                _sentinel_mapping_fields(
                    cast("dict[str, object]", dimension),
                    prefix=f"{prefix}.invest_assessment.{dimension_name}",
                    field_names=("rationale", "evidence"),
                )
            )
    return tuple(fields)


def _story_review_sentinel_fields(review: object) -> tuple[str, ...]:
    """Return only projected field paths, never sentinel-bearing values."""
    if not isinstance(review, dict):
        return ()
    review_dict = cast("dict[str, object]", review)
    projected_fields = review_dict.get("invalid_fields")
    if isinstance(projected_fields, list) and all(
        isinstance(field, str) and field.startswith("story_items[")
        for field in projected_fields
    ):
        return tuple(cast("list[str]", projected_fields))
    candidate = review_dict.get("candidate")
    if not isinstance(candidate, dict):
        return ()
    story_items = cast("dict[str, object]", candidate).get("story_items")
    if not isinstance(story_items, list):
        return ()
    return tuple(
        field_path
        for index, item in enumerate(story_items)
        if isinstance(item, dict)
        for field_path in _story_item_sentinel_fields(
            cast("dict[str, object]", item),
            index=index,
        )
    )


def _invest_assessment_lines(value: object, *, indent: str = "") -> list[str]:
    sub_indent = f"{indent}  "
    if not isinstance(value, dict):
        return [
            f"{indent}INVEST assessment: [MALFORMED / MISSING] - "
            "required quality evidence is incomplete"
        ]
    dict_val = cast("dict[str, object]", value)
    lines = [f"{indent}INVEST assessment:"]
    dimensions = [
        ("Independent", dict_val.get("independent")),
        ("Negotiable", dict_val.get("negotiable")),
        ("Valuable", dict_val.get("valuable")),
        ("Estimable", dict_val.get("estimable")),
        ("Small", dict_val.get("small")),
        ("Testable", dict_val.get("testable")),
    ]
    for name, dim_raw in dimensions:
        if _is_well_formed_invest_dimension(dim_raw):
            dim_dict = cast("dict[str, object]", dim_raw)
            result = cast("str", dim_dict["result"]).upper()
            rationale = cast("str", dim_dict["rationale"]).strip()
            evidence = cast("str", dim_dict["evidence"]).strip()
            lines.append(
                f"{sub_indent}- {name} [{result}]: {rationale} (Evidence: {evidence})"
            )
        elif isinstance(dim_raw, dict):
            dim_dict = cast("dict[str, object]", dim_raw)
            result_raw = dim_dict.get("result")
            result = (
                result_raw.upper()
                if isinstance(result_raw, str) and result_raw.strip()
                else "MISSING"
            )
            rationale_raw = dim_dict.get("rationale")
            rat_text = (
                rationale_raw.strip()
                if isinstance(rationale_raw, str) and rationale_raw.strip()
                else "MISSING"
            )
            evidence_raw = dim_dict.get("evidence")
            evi_text = (
                evidence_raw.strip()
                if isinstance(evidence_raw, str) and evidence_raw.strip()
                else "MISSING"
            )
            lines.append(
                f"{sub_indent}- {name} [INVALID]: result={result}, "
                f"rationale={rat_text}, evidence={evi_text}"
            )
        else:
            raw_text = (
                dim_raw.strip()
                if isinstance(dim_raw, str) and dim_raw.strip()
                else "No dimension assessment provided"
            )
            lines.append(f"{sub_indent}- {name} [MISSING]: {raw_text}")
    return lines


def _dependency_candidate_lines(values: object, *, indent: str = "") -> list[str]:
    if not isinstance(values, list):
        return []
    if not values:
        return [f"{indent}Proposed dependencies: None"]
    lines = [f"{indent}Proposed dependencies:"]
    sub_indent = f"{indent}  "
    for item in values:
        if isinstance(item, dict):
            item_dict = cast("dict[str, object]", item)
            pref = _review_text(item_dict.get("prerequisite_ref"))
            reason = _review_text(item_dict.get("reason"))
            conf = _review_text(item_dict.get("confidence"))
            lines.append(f"{sub_indent}- Prerequisite: {pref} ({conf}) - {reason}")
        else:
            lines.append(f"{sub_indent}- {_review_text(item)}")
    return lines


def _story_item_lines(value: object, *, indent: str = "") -> list[str]:
    story = _review_object(value, "Story item")
    lines = [
        (
            f"{indent}Story: "
            f"{_review_text(story.get('story_title') or story.get('title'))}"
        ),
        f"{indent}Statement: {_review_text(story.get('statement'))}",
        f"{indent}Persona: {_review_text(story.get('persona'))}",
    ]
    if story.get("rank") is not None:
        order = story.get("order")
        order_text = (
            f"Story order within PBI: {_review_text(order)} | "
            if order is not None
            else ""
        )
        lines.append(f"{indent}{order_text}Derived rank: {_review_text(story['rank'])}")
    if story.get("order_rationale") is not None:
        lines.append(
            f"{indent}Order rationale: {_review_text(story['order_rationale'])}"
        )
    if story.get("estimated_effort") is not None:
        effort = _review_text(story["estimated_effort"])
        points = story.get("story_points")
        if points is not None:
            lines.append(
                f"{indent}Estimated effort: {effort} "
                f"(derived: {_review_text(points)} story points)"
            )
        else:
            lines.append(f"{indent}Estimated effort: {effort}")
    if story.get("effort_rationale") is not None:
        lines.append(
            f"{indent}Effort rationale: {_review_text(story['effort_rationale'])}"
        )
    lines.extend(
        _list_lines(
            "Acceptance criteria", story.get("acceptance_criteria"), indent=indent
        )
    )
    lines.extend(
        _specification_lines(story.get("specification_evidence"), indent=indent)
    )
    lines.extend(
        _invest_assessment_lines(story.get("invest_assessment"), indent=indent)
    )
    if story.get("research_caveats") is not None:
        lines.extend(
            _list_lines("Research caveats", story["research_caveats"], indent=indent)
        )
    if story.get("dependency_candidates") is not None:
        lines.extend(
            _dependency_candidate_lines(story["dependency_candidates"], indent=indent)
        )
    if story.get("reason_for_selection") is not None:
        lines.append(
            f"{indent}Reason for selection: "
            f"{_review_text(story['reason_for_selection'])}"
        )
    return lines


def _story_review_lines(
    review: dict[str, object], candidate: dict[str, object]
) -> list[str]:
    lines = ["Story review", "", "Source requirement:"]
    lineage = _review_object(review.get("lineage"), "Story review source")
    lines.extend(_backlog_item_lines(lineage.get("backlog_item"), indent="  "))
    for item in _review_items(candidate.get("story_items"), "Story items"):
        lines.extend(["", *_story_item_lines(item)])
    lines.extend(
        [
            "",
            f"Complete: {_review_text(candidate.get('is_complete'))}",
            *_list_lines("Clarifying questions", candidate.get("clarifying_questions")),
        ]
    )
    invalid_fields = _story_review_sentinel_fields(review)
    if invalid_fields:
        lines.extend(["", "Invalid fields:"])
        lines.extend(f"- {field}" for field in invalid_fields)
    return lines


def _sprint_review_lines(
    candidate: dict[str, object],
    *,
    project_id: int,
) -> list[str]:
    owner = _review_object(candidate.get("sprint_owner"), "Sprint owner")
    owner_kind = owner.get("kind")
    if not isinstance(owner_kind, str):
        raise ValueError("Sprint owner evidence is invalid.")
    owner_kind_label = {
        "solo_project": "Solo project",
        "named_team": "Named team",
        "legacy_named_team": "Legacy named team",
    }.get(owner_kind)
    if owner_kind_label is None:
        raise ValueError("Sprint owner evidence is invalid.")
    try:
        evidence = SprintOwnerEvidence.model_validate(
            {
                "kind": owner_kind,
                "key": owner.get("key"),
                "label": owner.get("label"),
            }
        )
        validated = sprint_owner_projection(evidence, project_id=project_id)
    except ValueError as error:
        raise ValueError("Sprint owner evidence is invalid.") from error
    validated_key = validated.get("key")
    validated_display_label = validated.get("display_label")
    owner_display_label = owner.get("display_label")
    if (
        not isinstance(validated_key, str)
        or not isinstance(validated_display_label, str)
        or not isinstance(owner_display_label, str)
        or owner_display_label != validated_display_label
        or validated_key in owner_display_label
    ):
        raise ValueError("Sprint owner evidence is invalid.")
    lines = [
        "Sprint plan review",
        f"Sprint owner: {owner_kind_label} — {owner_display_label}",
        f"Sprint goal: {_review_text(candidate.get('sprint_goal'))}",
    ]
    for raw_story in _review_items(
        candidate.get("selected_stories"), "Selected Stories"
    ):
        story = _review_object(raw_story, "Selected Story")
        lines.extend(["", *_story_item_lines(story)])
        lines.append("Tasks:")
        for raw_task in _review_items(story.get("tasks"), "Planned Tasks"):
            task = _review_object(raw_task, "Planned Task")
            lines.extend(
                [
                    f"- Description: {_review_text(task.get('description'))}",
                    f"  Kind: {_review_text(task.get('task_kind'))}",
                    *_list_lines("Checklist", task.get("checklist_items"), indent="  "),
                    *_specification_lines(
                        task.get("specification_evidence"), indent="  "
                    ),
                ]
            )
    return lines


def _render_planning_review(value: object) -> str:
    """Render one closed planning phase in operator language only."""
    review = _review_object(value, "Planning review")
    candidate = _review_object(review.get("candidate"), "Planning candidate")
    phase = review.get("phase")
    if phase == "backlog":
        lines = _backlog_review_lines(candidate)
    elif phase == "roadmap":
        lines = _roadmap_review_lines(candidate)
    elif phase == "story":
        lines = _story_review_lines(review, candidate)
    elif phase == "sprint_plan":
        project_id = review.get("project_id")
        if (
            not isinstance(project_id, int)
            or isinstance(project_id, bool)
            or project_id < 1
        ):
            raise ValueError("Sprint owner evidence is invalid.")
        lines = _sprint_review_lines(candidate, project_id=project_id)
    else:
        raise ValueError("Planning review phase is unsupported.")
    return "\n".join(lines).strip() + "\n"


def _emit_human_planning_review(result: JsonObject) -> int:
    """Print planning evidence without its machine-only binding or identities."""
    if result.get("ok") is not True:
        return _emit_read(result)
    data = _review_object(result.get("data"), "Planning review data")
    raw_items = data.get("items")
    if raw_items is None:
        output = _render_planning_review(data.get("review"))
    else:
        sections = []
        for ordinal, raw_item in enumerate(
            _review_items(raw_items, "Story reviews"), start=1
        ):
            item = _review_object(raw_item, "Story review")
            sections.append(
                f"Story review {ordinal}\n{_render_planning_review(item.get('review'))}"
            )
        output = "\n".join(sections)
    sys.stdout.write(output)
    return 0


def _review_binding(value: object) -> ExpectedPlanningReviewBinding:
    if not isinstance(value, dict):
        raise ValueError("Planning review has no machine binding.")
    return ExpectedPlanningReviewBinding.model_validate(value)


def _confirm_planning_review(review: object, *, decision: str) -> bool:
    rendered = _render_planning_review(review)
    sys.stderr.write(f"Exact planning review:\n{rendered}\n")
    sys.stderr.write(f"Confirm {decision} for this exact candidate? [y/N] ")
    sys.stderr.flush()
    try:
        answer = sys.stdin.readline()
    except OSError:
        return False
    return answer.strip().casefold() in {"y", "yes"}


def _unique_review(result: JsonObject) -> tuple[ExpectedPlanningReviewBinding, object]:
    if result.get("ok") is not True or not isinstance(result.get("data"), dict):
        raise ValueError("Exact planning review is unavailable. Reload and retry.")
    data = cast("dict[str, object]", result["data"])
    return _review_binding(data.get("binding")), data.get("review")


def _story_review_choice(
    result: JsonObject,
) -> tuple[ExpectedPlanningReviewBinding, object]:
    if result.get("ok") is not True or not isinstance(result.get("data"), dict):
        raise ValueError("Exact Story reviews are unavailable. Reload and retry.")
    data = cast("dict[str, object]", result["data"])
    items = data.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("No Story review is currently pending.")
    candidates = cast("list[object]", items)
    for ordinal, item in enumerate(candidates, start=1):
        review = (
            cast("dict[str, object]", item).get("review")
            if isinstance(item, dict)
            else None
        )
        rendered = _render_planning_review(review)
        sys.stderr.write(f"Story review {ordinal}:\n{rendered}\n")
    if len(candidates) == 1:
        selected = candidates[0]
    else:
        if not sys.stdin.isatty():
            raise ValueError(
                "Multiple Story reviews require an interactive numbered choice. "
                "Machine clients must use the API review binding."
            )
        sys.stderr.write(f"Choose Story review [1-{len(items)}]: ")
        sys.stderr.flush()
        selected_text = sys.stdin.readline().strip()
        if not selected_text.isdigit() or not 1 <= int(selected_text) <= len(items):
            raise ValueError("Story review choice is invalid.")
        selected = candidates[int(selected_text) - 1]
    if not isinstance(selected, dict):
        raise ValueError("Selected Story review is invalid.")
    selected_mapping = cast("dict[str, object]", selected)
    return (
        _review_binding(selected_mapping.get("binding")),
        selected_mapping.get("review"),
    )


def _backlog_decide(args: argparse.Namespace, application: _Application) -> int:
    decision = cast("Literal['accepted', 'rejected', 'feedback']", args.decision)
    binding, review = _unique_review(application.backlog_review(args.project_id))
    if not _confirm_planning_review(review, decision=decision):
        raise ValueError("Backlog review cancelled before any write.")
    return _emit_result(
        application.decide_backlog(
            BacklogReviewRequest(
                project_id=args.project_id,
                decision=decision,
                rationale=args.rationale,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            ),
            expected=binding,
        )
    )


def _roadmap_decide(args: argparse.Namespace, application: _Application) -> int:
    decision = cast("Literal['accepted', 'rejected', 'feedback']", args.decision)
    binding, review = _unique_review(application.roadmap_review(args.project_id))
    if not _confirm_planning_review(review, decision=decision):
        raise ValueError("Roadmap review cancelled before any write.")
    return _emit_result(
        application.decide_roadmap(
            RoadmapReviewRequest(
                project_id=args.project_id,
                decision=decision,
                rationale=args.rationale,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            ),
            expected=binding,
        )
    )


def _story_decide(args: argparse.Namespace, application: _Application) -> int:
    decision = cast("Literal['accepted', 'rejected', 'feedback']", args.decision)
    binding, review = _story_review_choice(application.story_reviews(args.project_id))
    if decision == "accepted" and not _is_story_review_acceptable(review):
        message = (
            "Story proposal cannot be accepted: required INVEST, sizing, or "
            "ordering evidence is missing or malformed."
        )
        sentinel_fields = _story_review_sentinel_fields(review)
        if sentinel_fields:
            message += " Invalid fields: " + ", ".join(sentinel_fields) + "."
        raise ValueError(message)
    if not _confirm_planning_review(review, decision=decision):
        raise ValueError("Story review cancelled before any write.")
    return _emit_result(
        application.decide_story(
            StoryReviewRequest(
                project_id=args.project_id,
                decision=decision,
                rationale=args.rationale,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            ),
            expected=binding,
        )
    )


def _sprint_decide(args: argparse.Namespace, application: _Application) -> int:
    decision = cast("Literal['accepted', 'rejected', 'feedback']", args.decision)
    binding, review = _unique_review(application.sprint_plan_review(args.project_id))
    if not _confirm_planning_review(review, decision=decision):
        raise ValueError("Sprint-plan review cancelled before any write.")
    return _emit_result(
        application.decide_sprint_plan(
            SprintPlanReviewRequest(
                project_id=args.project_id,
                decision=decision,
                rationale=args.rationale,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            ),
            expected=binding,
        )
    )


def _story_dependencies_apply(
    args: argparse.Namespace,
    application: _Application,
) -> int:
    return _emit_result(
        application.apply_story_dependencies(
            StoryDependenciesApplyRequest(
                project_id=args.project_id,
                selected_story_ids=tuple(args.selected_story_ids),
                selected_scope_fingerprint=args.selected_scope_fingerprint,
                reviewed_edges=tuple(args.reviewed_edges or ()),
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _story_readiness_repair(
    args: argparse.Namespace,
    application: _Application,
) -> int:
    return _emit_result(
        application.repair_story_readiness(
            StoryReadinessRepairRequest(
                project_id=args.project_id,
                repairs=tuple(args.repairs),
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _story_eligibility_reconcile(
    args: argparse.Namespace,
    application: _Application,
) -> int:
    return _emit_read(
        application.reconcile_story_eligibility(
            StoryEligibilityReconcileRequest(
                project_id=args.project_id,
                story_ids=tuple(args.story_ids) if args.story_ids is not None else None,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _story_sprint_selection(
    args: argparse.Namespace,
    application: _Application,
) -> int:
    intent = cast("Literal['select', 'remove', 'defer']", args.selection_intent)
    return _emit_read(
        application.apply_story_sprint_selection(
            StorySprintSelectionRequest(
                project_id=args.project_id,
                story_id=args.story_id,
                intent=intent,
                expected_state_fingerprint=args.expected_state_fingerprint,
                rationale=args.rationale,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _historical_dependency_retire(
    args: argparse.Namespace, application: _Application
) -> int:
    return _emit_result(
        application.retire_historical_story_dependency(
            HistoricalStoryDependencyRetirementRequest(
                project_id=args.project_id,
                dependency_id=args.dependency_id,
                dependency_fingerprint=args.dependency_fingerprint,
                expected_decision_fingerprint=args.expected_decision_fingerprint,
                rationale=args.rationale,
                actor=args.actor,
                idempotency_key=args.idempotency_key,
                correlation_id=args.correlation_id,
            )
        )
    )


def _sprint_plan_retire(args: argparse.Namespace, application: _Application) -> int:
    return _emit_result(
        application.retire_sprint_plan(
            SprintPlanRetirementRequest(
                project_id=args.project_id,
                sprint_plan_artifact_id=args.sprint_plan_artifact_id,
                sprint_plan_artifact_decision_id=args.sprint_plan_artifact_decision_id,
                sprint_id=args.sprint_id,
                plan_fingerprint=args.plan_fingerprint,
                expected_decision_fingerprint=args.expected_decision_fingerprint,
                rationale=args.rationale,
                actor=args.actor,
                idempotency_key=args.idempotency_key,
                correlation_id=args.correlation_id,
            )
        )
    )


def _sprint_start(args: argparse.Namespace, application: _Application) -> int:
    return _emit_result(
        application.start_sprint(
            SprintStartRequest(
                project_id=args.project_id,
                instance_key=args.instance_key,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _sprint_retry(args: argparse.Namespace, application: _Application) -> int:
    return _emit_result(
        application.retry_sprint(
            SprintRetryRequest(
                project_id=args.project_id,
                sprint_id=args.sprint_id,
                confirm=args.confirm,
                expected_state_fingerprint=args.expected_state_fingerprint,
                rationale=args.rationale,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _task_complete(args: argparse.Namespace, application: _Application) -> int:
    checklist_result = _task_checklist_result(args, application)
    acceptance_result = cast(
        "Literal['partially_met', 'fully_met']",
        args.acceptance_result,
    )
    return _emit_result(
        application.complete_task(
            CompleteTaskRequest(
                project_id=args.project_id,
                instance_key=args.instance_key,
                outcome_summary=args.outcome_summary,
                artifact_refs=tuple(args.artifact_refs),
                acceptance_result=acceptance_result,
                checklist_result=checklist_result,
                uncommitted=args.uncommitted,
                worktree_path=args.worktree_path,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _story_close(args: argparse.Namespace, application: _Application) -> int:
    return _emit_result(
        application.close_story(
            CloseStoryRequest(
                project_id=args.project_id,
                instance_key=args.instance_key,
                resolution=args.resolution,
                delivered=args.delivered,
                evidence=args.evidence,
                known_gaps=args.known_gaps,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _sprint_review(args: argparse.Namespace, application: _Application) -> int:
    return _emit_result(
        application.review_sprint(
            SprintReviewRequest(
                project_id=args.project_id,
                instance_key=args.instance_key,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _sprint_close(args: argparse.Namespace, application: _Application) -> int:
    return _emit_result(
        application.close_sprint(
            SprintCloseRequest(
                project_id=args.project_id,
                instance_key=args.instance_key,
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _triage_payload(args: argparse.Namespace) -> JsonObject:
    """Normalize one source without changing existing file payload semantics."""
    files = cast("list[str] | None", args.triage_files)
    summaries = cast("list[str] | None", args.triage_summaries)
    if files is not None:
        if len(files) != 1:
            message = "Supply --file exactly once."
            raise ValueError(message)
        return _read_json_object(files[0])
    if summaries is None or len(summaries) != 1:
        message = "Supply --summary exactly once."
        raise ValueError(message)
    if args.impact != "none":
        message = "--summary requires --impact none; use --file for downstream impact."
        raise ValueError(message)
    summary = summaries[0]
    if not summary.strip():
        message = "--summary must be nonblank."
        raise ValueError(message)
    return {"summary": summary}


def _sprint_triage(args: argparse.Namespace, application: _Application) -> int:
    impact = cast("Literal['none', 'backlog', 'specification']", args.impact)
    return _emit_result(
        application.record_post_sprint_triage(
            PostSprintTriageRequest(
                project_id=args.project_id,
                instance_key=args.instance_key,
                impact=impact,
                canonical_payload=_triage_payload(args),
                idempotency_key=args.idempotency_key,
                actor=args.actor,
                correlation_id=args.correlation_id,
            )
        )
    )


def _workflow_next(args: argparse.Namespace, application: _Application) -> int:
    _write_json(workflow_next(application=application, project_id=args.project_id))
    return 0


def _workflow_position(args: argparse.Namespace, application: _Application) -> int:
    _write_json(
        workflow_position(
            application=application,
            project_id=args.project_id,
            include_optional=args.include_optional,
        )
    )
    return 0


def _emit_result(result: TransitionResult) -> int:
    _write_json(result.model_dump(mode="json"))
    return 0 if result.ok else 1


def main(argv: list[str] | None = None, *, application: object | None = None) -> int:
    """Run one graph-backed CLI command."""
    try:
        require_linux()
    except UnsupportedPlatformError as error:
        _write_json({"ok": False, "error": str(error)})
        return UNSUPPORTED_PLATFORM_EXIT_CODE
    parser = build_parser()
    args: argparse.Namespace | None = None
    try:
        args = parser.parse_args(argv)
        handler = cast("CommandHandler", args.command_handler)
        if handler is _task_complete and args.checklist_items is not None:
            _inline_checklist_result(args.checklist_items)
        attachment = (
            (args.project_id, Path(args.path))
            if handler is _repository_attach
            else None
        )
        with runtime_access(repository_attachment=attachment):
            configure_logging(console=False)
            selected = cast("_Application", application or production_application())
            progress = (
                watch_provider_progress(
                    selected,
                    project_id=args.project_id,
                    idempotency_key=args.idempotency_key,
                )
                if hasattr(args, "project_id")
                and hasattr(args, "idempotency_key")
                and isinstance(selected, ProviderActivityReader)
                else nullcontext()
            )
            with progress:
                return handler(args, selected)
    except _ChecklistArgumentError as error:
        _write_json(
            {
                "ok": False,
                "error": _checklist_argument_message(
                    error, args=args, argv=argv, application=application
                ),
            }
        )
        return 2
    except (
        OSError,
        TypeError,
        ValueError,
        ValidationError,
        FenceError,
        BuildIdentityError,
        ProductionStateError,
        RepositoryTransferError,
    ) as error:
        _write_json({"ok": False, "error": str(error)})
        return 2


if __name__ == "__main__":
    sys.exit(main())
