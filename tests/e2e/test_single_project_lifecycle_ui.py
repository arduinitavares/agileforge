"""Provider-free browser verification for the human lifecycle dashboard."""

from __future__ import annotations

import json
import re
import sys
import tempfile
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, cast
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from git import Actor, Repo
from playwright.sync_api import expect, sync_playwright

from cli.dev_main import _launcher_child_environment
from cli.dev_main import main as dev_main
from cli.dev_profiles import load_profile, reset_profile
from cli.dev_server import (
    ExpectedUIRuntime,
    select_loopback_port,
    start_ui,
    stop_ui,
    wait_for_readiness,
)
from services.contracts.specification_source import (
    SPECIFICATION_SOURCE_MAX_BUNDLE_BYTES,
    SPECIFICATION_SOURCE_MAX_DOCUMENT_BYTES,
)
from utils.runtime_controls import (
    LAUNCHER_CHILD_ENV,
    LAUNCHER_CHILD_VALUE,
    UI_LAUNCH_NONCE_ENV,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from playwright.sync_api import Browser, BrowserContext, Locator, Page, Route
    from playwright.sync_api._generated import ViewportSize

type JsonValue = (
    str | int | float | bool | None | list[JsonValue] | dict[str, JsonValue]
)
type JsonObject = dict[str, JsonValue]

pytestmark = [
    pytest.mark.allow_hosts(["127.0.0.1"]),
    pytest.mark.skipif(
        sys.platform != "linux",
        reason="the real dashboard process refuses native execution outside Linux",
    ),
]

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_PROJECT_ID = 1
_HTTP_OK = 200
_HTTP_CREATED = 201
_HTTP_CONFLICT = 409
_DASHBOARD_BUNDLE_READS: tuple[tuple[str, str], ...] = (
    ("project", ""),
    ("position", "/position"),
    ("vision", "/vision/status"),
    ("goal", "/goals/status"),
    ("specification", "/specifications/review"),
    ("repository", "/repository"),
    ("backlogReview", "/backlog/review"),
    ("roadmapReview", "/roadmap/review"),
    ("acceptedRoadmap", "/roadmap"),
    ("storyReviews", "/story/reviews"),
    ("sprintPlanReview", "/sprint/plan/review"),
    ("storyPending", "/story/pending"),
    ("storyDependencies", "/story/dependencies"),
    ("sprintCandidates", "/sprint/candidates"),
    ("sprintStatusResponse", "/sprint/status"),
    ("sprintHistory", "/sprints"),
)
_UI_SETTLE_MS = 150
_SPRINT_CAPACITY_POINTS = 8
_DESKTOP_VIEWPORT: ViewportSize = {"width": 1440, "height": 900}
_MOBILE_VIEWPORT: ViewportSize = {"width": 390, "height": 844}
_EXPECTED_REMOVE_SELECTION_REQUESTS = 2
_EXPECTED_RETRIED_DEPENDENCY_REQUESTS = 2
_CORRECTED_SUPERSEDED_STORY_COUNT = 4
_CORRECTED_ACTIVE_STORY_COUNT = 11
_CORRECTED_REPLACEMENT_FIRST_STORY_ID = 12
_SOURCE_RECOVERY_BINDING_ID = 61
_REFRESHED_SOURCE_BINDING_ID = _SOURCE_RECOVERY_BINDING_ID + 1
_ISSUE_260_SPRINT_ID = 31
_ISSUE_260_PREVIEW_CANCEL_COUNT = 2
_ISSUE_260_PREVIEW_STALE_REFRESH_COUNT = 4
_ISSUE_260_RETRY_REQUEST_COUNT = 2
_ISSUE_285_MIN_VALUE_WIDTH = 180
_ISSUE_285_DESKTOP_START = 1280
_PNG_WIDTH_START = 16
_PNG_WIDTH_END = 20
_PNG_HEIGHT_START = 20
_PNG_HEIGHT_END = 24
_ISSUE_213_ACTIVE_STATUS = (
    "Backlog correction is in progress. The recorded Feedback remains current."
)
_ISSUE_213_FAILED_STATUS = (
    "Backlog correction failed. No corrected candidate was produced; "
    "the recorded Feedback remains current."
)
_ISSUE_213_EXPIRED_STATUS = (
    "The previous Backlog correction attempt expired. "
    "The recorded Feedback remains current and can be retried."
)
_FORBIDDEN_BODY_FIELDS = {
    "expected_fact_fingerprint",
    "expected_decision_fingerprint",
    "expected_candidate_fingerprint",
    "graph_version",
    "model_id",
}


def _fingerprint(seed: str) -> str:
    """Build a parseable fake fingerprint without exposing a real identity."""
    return f"sha256:{seed[0].lower() * 64}"


_STORY_CORRECTION_ARTIFACT_ID = 91


_ACTION_ENDPOINTS = {
    "decide_backlog": "backlog/decide",
    "decide_product_goal_review": "goals/review",
    "decide_roadmap": "roadmap/decide",
    "decide_specification": "specifications/review",
    "decide_sprint_plan": "sprint/decide",
    "decide_story": "story/decide",
    "decide_vision_review": "vision/review",
    "generate_vision_bootstrap": "vision/bootstrap",
    "record_backlog_draft": "backlog/generate",
    "record_product_goal_interview_turn": "goals/respond",
    "record_roadmap_draft": "roadmap/generate",
    "record_sprint_plan": "sprint/generate",
    "record_story_draft": "story/generate",
    "register_specification_source": "specifications/source",
    "record_vision_interview_turn": "vision/respond",
    "structure_specification": "specifications/structure",
}

_ACTION_CHILDREN = {
    "decide_backlog": "backlog",
    "decide_product_goal_review": "product_goal",
    "decide_roadmap": "planning",
    "decide_specification": "specification",
    "decide_sprint_plan": "planning",
    "decide_story": "planning",
    "decide_vision_review": "vision",
    "generate_vision_bootstrap": "vision",
    "record_backlog_draft": "backlog",
    "record_product_goal_interview_turn": "product_goal",
    "record_roadmap_draft": "planning",
    "record_sprint_plan": "planning",
    "record_story_draft": "planning",
    "register_specification_source": "specification",
    "record_vision_interview_turn": "vision",
    "structure_specification": "specification",
}


def _valid_invest_assessment_payload() -> JsonObject:
    return {
        "independent": {
            "result": "pass",
            "rationale": "Self-contained Story increment.",
            "evidence": "No unbuilt dependencies required.",
        },
        "negotiable": {
            "result": "pass",
            "rationale": "Implementation details open to refinement.",
            "evidence": "Outcome focused statement.",
        },
        "valuable": {
            "result": "pass",
            "rationale": "Directly delivers operator review capability.",
            "evidence": "Addresses parent requirement.",
        },
        "estimable": {
            "result": "pass",
            "rationale": "Clear boundaries and discrete criteria.",
            "evidence": "Single verification criterion.",
        },
        "small": {
            "result": "pass",
            "rationale": "Sized comfortably for one iteration.",
            "evidence": "Effort is small.",
        },
        "testable": {
            "result": "pass",
            "rationale": "Deterministic verification condition.",
            "evidence": "Verifiable pass/fail outcome.",
        },
    }


@dataclass(frozen=True)
class DashboardHarness:
    """One isolated dashboard origin and its browser process."""

    url: str
    profile: str
    browser: Browser


@dataclass
class FakeLifecycle:
    """Stateful Task 7 semantic API fake used by one browser context."""

    repositories: dict[str, JsonObject]
    project: JsonObject | None = None
    repository: JsonObject | None = None
    vision_transcript: list[JsonValue] = field(default_factory=list)
    vision_draft: JsonObject | None = None
    vision_candidate: JsonObject | None = None
    vision_accepted: bool = False
    goal_transcript: list[JsonValue] = field(default_factory=list)
    goal_candidate: JsonObject | None = None
    goal_accepted: bool = False
    specification_source: JsonObject | None = None
    specification_source_registrations: list[JsonObject] = field(default_factory=list)
    specification: JsonObject | None = None
    specification_feedback: str | None = None
    specification_structure_reason: str | None = None
    specification_structure_decision_fingerprint: str = "sha256:hidden-decision"
    specification_accepted: bool = False
    backlog_candidate: JsonObject | None = None
    backlog_accepted: bool = False
    backlog_decision_fingerprint: str = "sha256:hidden-backlog-decision"
    roadmap_candidate: JsonObject | None = None
    roadmap_accepted: bool = False
    roadmap_decision_fingerprint: str = "sha256:hidden-roadmap-decision"
    accepted_roadmap_override: JsonObject | None = None
    accepted_roadmap_error: str | None = None
    accepted_roadmap_error_code: str = "PLANNING_ARTIFACT_LINEAGE_INVALID"
    story_candidate: JsonObject | None = None
    story_accepted: bool = False
    story_decision_fingerprint: str = "sha256:hidden-story-decision"
    sprint_plan_candidate: JsonObject | None = None
    sprint_plan_accepted: bool = False
    sprint_plan_decision_fingerprint: str = "sha256:hidden-sprint-decision"
    delivery_generation_failure: str | None = None
    delivery_requests: list[tuple[str, JsonObject]] = field(default_factory=list)
    planning_review_overrides: dict[str, JsonObject] = field(default_factory=dict)
    story_pending_override: JsonObject | None = None
    position_override: JsonObject | None = None
    on_story_decide: Callable[[JsonObject], None] | None = None
    story_decisions: list[JsonObject] = field(default_factory=list)
    stories: list[JsonValue] = field(default_factory=list)
    story_dependencies: list[JsonValue] = field(default_factory=list)
    sprint_candidates: list[JsonValue] = field(default_factory=list)
    capacity_fit_previews: dict[int, JsonObject] = field(default_factory=dict)
    capacity_fit_requests: list[JsonObject] = field(default_factory=list)
    capacity_fit_stale: bool = False
    sprint_capacity: JsonObject = field(
        default_factory=lambda: {
            "status": "recommended",
            "recommended_max_story_points": _SPRINT_CAPACITY_POINTS,
            "source": "project_metrics",
            "rationale": "8 points, based on the last 1 completed Sprints: 8.",
        }
    )
    structural_reconcile_requests: list[JsonObject] = field(default_factory=list)
    sprint_selection_requests: list[JsonObject] = field(default_factory=list)
    dependency_apply_requests: list[JsonObject] = field(default_factory=list)
    dependency_reload_failure: str | None = None
    dependency_reload_conflict: str | None = None
    story_reload_conflict: str | None = None
    dependency_selected_story_ids: list[int] | None = None
    dependency_selected_scope_fingerprint: str | None = None
    reject_stale_delivery_actions: bool = False
    refresh_count: int = 0
    api_errors: list[str] = field(default_factory=list)

    def handle(self, route: Route) -> None:
        """Fulfill one intercepted API call without reaching the backend."""
        try:
            status, payload = self._dispatch(route)
        except (AssertionError, KeyError, TypeError, ValueError) as error:
            self.api_errors.append(str(error))
            route.fulfill(
                status=500,
                content_type="application/json",
                body=json.dumps({"detail": {"message": str(error)}}),
            )
            return
        route.fulfill(
            status=status,
            content_type="application/json",
            body=json.dumps(payload),
        )

    def _planning_review_data(
        self,
        suffix: str,
    ) -> JsonObject | None:
        if suffix in self.planning_review_overrides:
            return self.planning_review_overrides[suffix]
        if (
            suffix == "/backlog/review"
            and self.backlog_candidate is not None
            and not self.backlog_accepted
        ):
            return {
                "binding": {
                    "decision_fingerprint": (self.backlog_decision_fingerprint),
                    "instance_key": None,
                },
                "review": {
                    "phase": "backlog",
                    "review": {"state": "pending"},
                    "candidate": self.backlog_candidate,
                },
            }
        if (
            suffix == "/roadmap/review"
            and self.roadmap_candidate is not None
            and not self.roadmap_accepted
        ):
            return {
                "binding": {
                    "decision_fingerprint": (self.roadmap_decision_fingerprint),
                    "instance_key": None,
                },
                "review": {
                    "phase": "roadmap",
                    "review": {"state": "pending"},
                    "candidate": self.roadmap_candidate,
                },
            }
        if (
            suffix == "/story/reviews"
            and self.story_candidate is not None
            and not self.story_accepted
        ):
            return {
                "items": [
                    {
                        "binding": {
                            "decision_fingerprint": (self.story_decision_fingerprint),
                            "instance_key": "backlog_item:PBI-000001",
                        },
                        "review": {
                            "phase": "story",
                            "review": {"state": "pending"},
                            "lineage": {
                                "backlog_item": {
                                    "backlog_item_id": "PBI-000001",
                                    "requirement": ("Delivery workflow requirement"),
                                    "priority": "high",
                                    "value_driver": "core",
                                    "estimated_effort": "medium",
                                    "justification": ("Core delivery item."),
                                }
                            },
                            "candidate": self.story_candidate,
                        },
                    }
                ]
            }
        if (
            suffix == "/sprint/plan/review"
            and self.sprint_plan_candidate is not None
            and not self.sprint_plan_accepted
        ):
            return {
                "binding": {
                    "decision_fingerprint": (self.sprint_plan_decision_fingerprint),
                    "instance_key": None,
                },
                "review": {
                    "phase": "sprint_plan",
                    "review": {"state": "pending"},
                    "project_id": _PROJECT_ID,
                    "candidate": self.sprint_plan_candidate,
                },
            }
        return None

    def _planning_review_response(
        self,
        suffix: str,
    ) -> tuple[int, JsonObject] | None:
        if suffix not in {
            "/backlog/review",
            "/roadmap/review",
            "/story/reviews",
            "/sprint/plan/review",
        }:
            return None
        data = self._planning_review_data(suffix)
        if data is not None:
            return _HTTP_OK, self._success(data)
        return (
            _HTTP_CONFLICT,
            {
                "detail": {
                    "errors": [
                        {
                            "code": "PLANNING_REVIEW_NOT_AVAILABLE",
                            "message": "No planning review is current.",
                        }
                    ]
                }
            },
        )

    def _dispatch(self, route: Route) -> tuple[int, JsonObject]:
        request = route.request
        url = urlsplit(request.url)
        path = url.path
        if path == "/api/projects":
            if request.method == "GET":
                items: list[JsonValue] = [] if self.project is None else [self.project]
                return _HTTP_OK, self._success({"items": items})
            return self._create_project(self._request_body(route))

        prefix = f"/api/projects/{_PROJECT_ID}"
        assert path.startswith(prefix), f"Unexpected API path: {path}"
        assert self.project is not None, "Project must exist before scoped reads."
        suffix = path.removeprefix(prefix)
        if suffix == "/sprint/capacity-fit":
            return self._capacity_fit_response(route, url.query)
        if request.method == "GET":
            if suffix == "/dashboard":
                return self._dashboard_bundle_response()
            return self._get_response(suffix)
        assert request.method == "POST", f"Unexpected method: {request.method}"
        return self._mutate(
            suffix,
            self._request_body(route),
            dict(request.headers),
        )

    def _capacity_fit_response(
        self, route: Route, query: str
    ) -> tuple[int, JsonObject]:
        if route.request.method == "GET":
            capacity = int(parse_qs(query)["max_story_points"][0])
            preview = self.capacity_fit_previews.get(capacity)
            return _HTTP_OK, self._success(
                preview
                or {
                    "project_id": _PROJECT_ID,
                    "max_story_points": capacity,
                    "status": "unavailable",
                    "message": "Current reviewed capacity fit is unavailable.",
                }
            )
        body = self._request_body(route)
        self.capacity_fit_requests.append(body)
        if self.capacity_fit_stale:
            return _HTTP_CONFLICT, {
                "detail": {
                    "errors": [
                        {
                            "code": "SPRINT_CAPACITY_FIT_STALE",
                            "message": "The selected scope changed. Review the fit.",
                        }
                    ]
                },
            }
        preview = self.capacity_fit_previews[cast("int", body["max_story_points"])]
        assert body["expected_fingerprint"] == preview["fingerprint"]
        deferred = {
            story["story_id"] for story in cast("list[JsonObject]", preview["deferred"])
        }
        self.dependency_selected_story_ids = [
            cast("int", story["story_id"])
            for story in cast("list[JsonObject]", preview["recommended"])
        ]
        for story in cast("list[JsonObject]", self.sprint_candidates):
            if story["story_id"] in deferred:
                story["sprint_selection_state"] = "deferred"
            story["dependency_safe"] = False
            story["sprint_candidate"] = False
        self.sprint_candidates = []
        self.position_override = _delivery_position([])
        return _HTTP_OK, self._success(preview)

    def _get_response(self, suffix: str) -> tuple[int, JsonObject]:
        response: tuple[int, JsonObject] | None = None
        if (
            suffix == "/story/dependencies"
            and self.dependency_reload_conflict
            and self.dependency_apply_requests
        ):
            response = (
                _HTTP_CONFLICT,
                {
                    "detail": {
                        "error": {
                            "code": "STALE_DEPENDENCY_PROJECTION",
                            "message": self.dependency_reload_conflict,
                        }
                    }
                },
            )
        elif (
            suffix == "/story/dependencies"
            and self.story_reload_conflict
            and (self.sprint_selection_requests or self.structural_reconcile_requests)
        ):
            response = (
                _HTTP_CONFLICT,
                {
                    "detail": {
                        "error": {
                            "code": "STALE_STORY_PROJECTION",
                            "message": self.story_reload_conflict,
                        }
                    }
                },
            )
        elif suffix == "/roadmap" and self.accepted_roadmap_error:
            response = (
                _HTTP_CONFLICT,
                {
                    "detail": {
                        "errors": [
                            {
                                "code": self.accepted_roadmap_error_code,
                                "message": self.accepted_roadmap_error,
                            }
                        ]
                    }
                },
            )
        elif suffix == "/position":
            response = _HTTP_OK, self.position_envelope()
        elif suffix == "/provider-activity":
            response = (
                _HTTP_OK,
                self._success(
                    {"project_id": _PROJECT_ID, "settled": False, "calls": []}
                ),
            )
        elif suffix == "/sprint/status":
            response = self._sprint_status_response()
        else:
            response = self._planning_review_response(suffix)
        if response is None:
            response = _HTTP_OK, self._success(self._read(suffix))
        return response

    def _dashboard_bundle_response(self) -> tuple[int, JsonObject]:
        slots: JsonObject = {}
        for name, suffix in _DASHBOARD_BUNDLE_READS:
            try:
                status, body = self._get_response(suffix)
            except (AssertionError, KeyError, TypeError, ValueError) as error:
                self.api_errors.append(str(error))
                status = 500
                error_body: JsonObject = {"detail": {"message": str(error)}}
                body = error_body
            slot: JsonObject = {"status": status, "body": body}
            slots[name] = slot
        return _HTTP_OK, self._success(slots)

    @staticmethod
    def _request_body(route: Route) -> JsonObject:
        body = cast("object", route.request.post_data_json)
        assert isinstance(body, dict), "Mutation body must be an object."
        return cast("JsonObject", body)

    @staticmethod
    def _success(data: JsonObject) -> JsonObject:
        return {"status": "success", "data": data}

    @staticmethod
    def _mutation_result() -> JsonObject:
        return {"status": "success", "data": {"output": {"recorded": True}}}

    def _sprint_status_response(self) -> tuple[int, JsonObject]:
        return (
            404,
            {
                "detail": {
                    "errors": [
                        {
                            "code": "SPRINT_NOT_FOUND",
                            "message": "No matching Sprint was found.",
                        }
                    ]
                }
            },
        )

    def _read(self, suffix: str) -> JsonObject:
        if self.dependency_reload_failure and self.dependency_apply_requests:
            raise ValueError(self.dependency_reload_failure)
        readers: dict[str, Callable[[], JsonObject]] = {
            "": self._project_projection,
            "/goals/status": self._goal_projection,
            "/repository": self._repository_projection,
            "/roadmap": lambda: (
                self.accepted_roadmap_override
                or {"state": "absent", "project_id": _PROJECT_ID}
            ),
            "/specifications/review": self._specification_projection,
            "/story/pending": self._story_pending_projection,
            "/story/dependencies": self._story_dependencies_projection,
            "/sprint/candidates": self._sprint_candidates_projection,
            "/sprints": lambda: {
                "project_id": _PROJECT_ID,
                "execution_attempts": [],
            },
            "/vision/status": self._vision_projection,
        }
        reader = readers.get(suffix)
        assert reader is not None, f"Unexpected read path: {suffix}"
        return reader()

    def _mutate(
        self,
        suffix: str,
        body: JsonObject,
        headers: dict[str, str],
    ) -> tuple[int, JsonObject]:
        if suffix == "/specifications/source/preview":
            assert headers.get("content-type") == "application/json"
            assert set(body) == {
                "source_path",
                "preparation_capability",
                "adr_paths",
            }
            source_path = body["source_path"]
            adr_paths = body["adr_paths"]
            assert isinstance(source_path, str)
            assert isinstance(adr_paths, list)
            assert all(isinstance(path, str) for path in adr_paths)
            adr_document_paths = cast("list[str]", adr_paths)
            source_document: JsonObject = {
                "relative_path": source_path,
                "byte_length": 1_024,
            }
            documents: list[JsonObject] = [source_document]
            for path in adr_document_paths:
                adr_document: JsonObject = {
                    "relative_path": path,
                    "byte_length": 512,
                }
                documents.append(adr_document)
            preview = cast(
                "JsonObject",
                {
                    "documents": documents,
                    "total_bytes": 1_024 + (512 * len(adr_document_paths)),
                    "document_limit_bytes": 98_304,
                    "package_limit_bytes": 196_608,
                    "source_fingerprint": "sha256:" + ("a" * 64),
                    "provider_run_performed": False,
                },
            )
            return _HTTP_OK, self._success(preview)
        if suffix == "/specifications/source":
            assert headers.get("x-agileforge-expected-source") == "sha256:" + ("a" * 64)
        if suffix in {
            "/backlog/generate",
            "/roadmap/generate",
            "/story/correct",
            "/story/generate",
            "/sprint/generate",
        }:
            self.delivery_requests.append((suffix, dict(body)))
        review_fingerprint = self._review_fingerprint(suffix)
        if review_fingerprint is not None:
            expected = headers.get("x-agileforge-expected-candidate")
            assert expected is not None, (
                "Browser review omitted its hidden expectation."
            )
            if expected != review_fingerprint:
                return _HTTP_CONFLICT, {
                    "detail": {
                        "error": {
                            "code": "STALE_POSITION",
                            "message": (
                                "The candidate changed after this review opened. "
                                "Reload and review the current candidate."
                            ),
                        }
                    }
                }
        handlers: dict[str, Callable[[JsonObject], JsonObject | None]] = {
            "/backlog/decide": self._decide_backlog,
            "/backlog/generate": self._generate_backlog,
            "/goals/respond": self._record_goal_turn,
            "/goals/review": self._review_goal,
            "/repository": self._attach_repository,
            "/repository/refresh": self._refresh_repository,
            "/roadmap/decide": self._decide_roadmap,
            "/roadmap/generate": self._generate_roadmap,
            "/specifications/source": self._register_specification_source,
            "/specifications/structure": self._structure_specification,
            "/specifications/review": self._review_specification,
            "/sprint/decide": self._decide_sprint_plan,
            "/sprint/generate": self._generate_sprint_plan,
            "/story/decide": self._decide_story,
            "/story/dependencies/apply": self._apply_story_dependencies,
            "/story/correct": lambda payload: self._correct_story_set(
                payload,
                headers,
            ),
            "/story/generate": self._generate_story,
            "/story/structural-eligibility/reconcile": (
                self._reconcile_story_eligibility
            ),
            "/story/sprint-selection": self._apply_story_sprint_selection,
            "/vision/bootstrap": self._bootstrap_vision,
            "/vision/respond": self._record_vision_turn,
            "/vision/review": self._review_vision,
        }
        handler = handlers.get(suffix)
        assert handler is not None, f"Unexpected mutation path: {suffix}"
        result = handler(body)
        return _HTTP_OK, result if result is not None else self._mutation_result()

    def _review_fingerprint(self, suffix: str) -> str | None:
        candidates = {
            "/goals/review": (
                None
                if self.goal_candidate is None
                else self.goal_candidate.get("fingerprint")
            ),
            "/specifications/review": "sha256:hidden-specification",
            "/vision/review": (
                None
                if self.vision_candidate is None
                else self.vision_candidate.get("review_fingerprint")
            ),
        }
        value = candidates.get(suffix)
        return value if isinstance(value, str) else None

    def _assert_fields(self, body: JsonObject, business_fields: set[str]) -> None:
        expected = {"actor", "idempotency_key", *business_fields}
        assert set(body) == expected
        assert body["actor"] == "dashboard-ui"
        idempotency_key = body["idempotency_key"]
        assert isinstance(idempotency_key, str)
        assert idempotency_key.startswith("dashboard-")
        assert _FORBIDDEN_BODY_FIELDS.isdisjoint(body)

    def _task_completion_semantics(self, body: JsonObject) -> tuple[bool, str | None]:
        """Accept only completion fields and optional human inspection choices."""
        optional = {"uncommitted", "worktree_path"}.intersection(body)
        self._assert_fields(
            body,
            {
                "acceptance_result",
                "artifact_refs",
                "checklist_result",
                "instance_key",
                "outcome_summary",
                *optional,
            },
        )
        acknowledged = body.get("uncommitted", False)
        assert isinstance(acknowledged, bool)
        worktree_path = body.get("worktree_path")
        if "worktree_path" in body:
            assert isinstance(worktree_path, str)
            assert worktree_path != ""
        return acknowledged, cast("str | None", worktree_path)

    def _create_project(self, body: JsonObject) -> tuple[int, JsonObject]:
        self._assert_fields(body, {"description", "name", "repository_path"})
        name = body["name"]
        description = body["description"]
        repository_path = body["repository_path"]
        assert isinstance(name, str)
        assert name
        assert description is None or isinstance(description, str)
        assert repository_path is None or isinstance(repository_path, str)
        self.project = {
            "project_id": _PROJECT_ID,
            "name": name,
            "description": description,
            "user_stories_count": 0,
            "sprint_count": 0,
        }
        if repository_path is not None:
            self.repository = self.repositories[repository_path]
        return _HTTP_CREATED, self._success({"output": {"project_id": _PROJECT_ID}})

    def _bootstrap_vision(self, body: JsonObject) -> None:
        self._assert_fields(body, set())
        self.vision_draft = {
            "statement": "Product teams need durable lifecycle review.",
            "components": [
                {
                    "name": "target_user",
                    "value": "Product teams",
                    "source_kinds": ["evidence"],
                },
                {
                    "name": "differentiator",
                    "value": None,
                    "source_kinds": [],
                },
            ],
            "assumptions": [
                {
                    "text": "Teams can adopt one review workflow.",
                    "affected_components": ["key_benefit"],
                }
            ],
            "conflicts": [],
            "questions": [
                {
                    "question_id": "q-target-team",
                    "text": "Which product team should benefit first?",
                    "affected_components": ["target_user"],
                }
            ],
        }

    def _record_vision_turn(self, body: JsonObject) -> None:
        self._assert_fields(body, {"text"})
        text = body["text"]
        assert isinstance(text, str)
        assert text
        self.vision_transcript.append({"turn_number": 1, "user_text": text})
        self.vision_draft = None
        self.vision_candidate = {
            "statement": "Give product teams a durable, reviewable lifecycle.",
            "components": [
                {
                    "name": "target_user",
                    "value": "Product teams",
                    "source_kinds": ["human", "evidence"],
                },
                {
                    "name": "differentiator",
                    "value": "Decisions remain reviewable",
                    "source_kinds": ["human"],
                },
            ],
            "assumptions": [],
            "conflicts": [],
            "questions": [],
            "review_fingerprint": "sha256:hidden-vision",
        }

    def _review_vision(self, body: JsonObject) -> None:
        self._assert_fields(body, {"decision", "rationale"})
        assert body["decision"] == "accepted"
        assert isinstance(body["rationale"], str)
        self.vision_accepted = True

    def _record_goal_turn(self, body: JsonObject) -> None:
        self._assert_fields(body, {"text"})
        text = body["text"]
        assert isinstance(text, str)
        assert text
        self.goal_transcript.append({"goal_number": 1, "user_text": text})
        self.goal_candidate = {
            "statement": "Ship trusted lifecycle review for one pilot team.",
            "components": {
                "outcome": "One pilot team completes the lifecycle",
                "measure": "Every decision has durable review evidence",
            },
            "fingerprint": "sha256:hidden-goal",
        }

    def _review_goal(self, body: JsonObject) -> None:
        self._assert_fields(body, {"decision", "rationale"})
        assert body["decision"] == "accepted"
        assert isinstance(body["rationale"], str)
        self.goal_accepted = True

    def _register_specification_source(self, body: JsonObject) -> None:
        self._assert_fields(
            body,
            {"source_path", "preparation_capability", "adr_paths"},
        )
        source_path = body["source_path"]
        preparation_capability = body["preparation_capability"]
        adr_paths = body["adr_paths"]
        assert isinstance(source_path, str)
        assert isinstance(preparation_capability, str)
        assert preparation_capability == "grill-with-docs"
        assert isinstance(adr_paths, list)
        assert all(isinstance(path, str) for path in adr_paths)
        self.specification_source_registrations.append(dict(body))
        registration_number = len(self.specification_source_registrations)
        self.specification_source = {
            "specification_source_id": 30 + registration_number,
            "source_fingerprint": (
                f"sha256:hidden-registered-source-{registration_number}"
            ),
            "producer_capability": "to-spec",
            "preparation_capability": preparation_capability,
            "source": {"relative_path": source_path},
            "context": {"state": "absent", "document": None},
            "adrs": [{"relative_path": path} for path in adr_paths],
        }

    def _structure_specification(self, body: JsonObject) -> None:
        self._assert_fields(body, set())
        assert self.specification_source is not None
        self.specification = {
            "title": "Human lifecycle review",
            "rendered_markdown": (
                "# Human lifecycle review\n\n"
                "## Acceptance criteria\n\n"
                "- Every candidate has a scoped human decision."
            ),
        }

    def _review_specification(self, body: JsonObject) -> None:
        self._assert_fields(body, {"decision", "rationale"})
        assert body["decision"] == "accepted"
        assert isinstance(body["rationale"], str)
        self.specification_accepted = True

    def _attach_repository(self, body: JsonObject) -> None:
        self._assert_fields(body, {"path"})
        path = body["path"]
        assert isinstance(path, str)
        self.repository = self.repositories[path]

    def _refresh_repository(self, body: JsonObject) -> None:
        self._assert_fields(body, set())
        assert self.repository is not None
        self.refresh_count += 1

    def _project_projection(self) -> JsonObject:
        assert self.project is not None
        return {
            **self.project,
            "product_goal": (
                None
                if not self.goal_accepted
                else {"statement": self._goal_statement()}
            ),
            "repository": self.repository,
            "structure_counts": {"user_stories": 0, "sprints": 0},
        }

    def _vision_statement(self) -> str:
        assert self.vision_candidate is not None
        statement = self.vision_candidate["statement"]
        assert isinstance(statement, str)
        return statement

    def _goal_statement(self) -> str:
        assert self.goal_candidate is not None
        statement = self.goal_candidate["statement"]
        assert isinstance(statement, str)
        return statement

    def _vision_projection(self) -> JsonObject:
        current: JsonObject | None = (
            {"statement": self._vision_statement()} if self.vision_accepted else None
        )
        candidate = None if self.vision_accepted else self.vision_candidate
        review: JsonObject | None = (
            {"state": "pending", "rationale": None} if candidate is not None else None
        )
        return {
            "bootstrap_available": (
                not self.vision_accepted
                and self.vision_draft is None
                and self.vision_candidate is None
            ),
            "current": current,
            "draft": self.vision_draft,
            "transcript": self.vision_transcript,
            "candidate": candidate,
            "review": review,
            "stale_reason": None if self.vision_accepted else "VISION_NOT_ACCEPTED",
        }

    def _goal_projection(self) -> JsonObject:
        accepted_vision: JsonObject | None = (
            {"statement": self._vision_statement(), "fingerprint": "sha256:hidden"}
            if self.vision_accepted
            else None
        )
        candidate = None if self.goal_accepted else self.goal_candidate
        active: JsonObject | None = (
            {"statement": self._goal_statement(), "fingerprint": "sha256:hidden"}
            if self.goal_accepted
            else None
        )
        last_turn = self.goal_transcript[-1] if self.goal_transcript else None
        raw_questions = (
            last_turn.get("questions") if isinstance(last_turn, dict) else None
        )
        latest_questions: list[JsonValue] = (
            raw_questions if isinstance(raw_questions, list) else []
        )
        review: JsonObject | None = (
            {"state": "pending"} if candidate is not None else None
        )
        effective_questions: JsonObject | None = None
        if accepted_vision is not None and active is None and candidate is None:
            effective_questions = (
                {"questions": latest_questions, "source": "generated"}
                if latest_questions
                else cast(
                    "JsonObject",
                    json.loads(
                        (
                            _PROJECT_ROOT
                            / "tests"
                            / "fixtures"
                            / "product_goal_starter_questions.json"
                        ).read_text(encoding="utf-8")
                    ),
                )
            )
        return {
            "accepted_vision": accepted_vision,
            "active": active,
            "transcript": self.goal_transcript,
            "latest_questions": latest_questions,
            "effective_questions": effective_questions,
            "candidate": candidate,
            "review": review,
            "outcome": None,
            "stale_reason": None if self.goal_accepted else "GOAL_NOT_ACTIVE",
        }

    def _specification_projection(self) -> JsonObject:
        candidate: JsonObject | None = None
        if self.specification is not None:
            assert self.specification_source is not None
            candidate = {
                "specification_candidate_id": 32,
                "specification_source_id": self.specification_source[
                    "specification_source_id"
                ],
                "registered_source_fingerprint": self.specification_source[
                    "source_fingerprint"
                ],
                "candidate_fingerprint": "sha256:hidden-specification",
                "payload_fingerprint": "sha256:hidden-specification-payload",
                "rendered_markdown": self.specification["rendered_markdown"],
            }
        review: JsonObject | None = None
        if candidate is not None:
            if self.specification_accepted:
                state = "accepted"
            elif self.specification_feedback is not None:
                state = "feedback"
            else:
                state = "pending"
            review = {"state": state, "rationale": self.specification_feedback}
        return {
            "source": self.specification_source,
            "candidate": candidate,
            "review": review,
            "stale_reason": None,
        }

    def _repository_projection(self) -> JsonObject:
        return {"repository": self.repository}

    def _story_pending_projection(self) -> JsonObject:
        if self.story_pending_override is not None:
            return self.story_pending_override
        raw_items = (
            self.backlog_candidate.get("backlog_items")
            if isinstance(self.backlog_candidate, dict)
            else None
        )
        items: list[JsonValue] = (
            [
                {
                    "backlog_item_id": item.get("backlog_item_id", ""),
                    "requirement": item.get("requirement", ""),
                    "status": "pending",
                }
                for item in raw_items
                if isinstance(item, dict)
            ]
            if isinstance(raw_items, list)
            else []
        )
        return {
            "project_id": _PROJECT_ID,
            "accepted_backlog": (
                {
                    "backlog_artifact_id": 41,
                    "artifact_fingerprint": _fingerprint("b"),
                }
                if self.backlog_accepted
                else None
            ),
            "items": items,
            "count": len(items),
            "pending_count": len(items),
        }

    def _story_dependencies_projection(self) -> JsonObject:
        selected_story_ids = self.dependency_selected_story_ids
        if selected_story_ids is None:
            selected_story_ids = [
                story["story_id"]
                for story in self.stories
                if isinstance(story, dict)
                and story.get("sprint_selection_state") == "selected"
                and isinstance(story.get("story_id"), int)
            ]
        scope_fingerprint = self.dependency_selected_scope_fingerprint
        if scope_fingerprint is None:
            scope_fingerprint = next(
                (
                    story.get("selected_scope_fingerprint")
                    for story in self.stories
                    if isinstance(story, dict)
                    and story.get("story_id") in selected_story_ids
                    and isinstance(story.get("selected_scope_fingerprint"), str)
                ),
                None,
            )
        return cast(
            "JsonObject",
            {
                "stories": self.stories,
                "edges": self.story_dependencies,
                "selected_story_ids": selected_story_ids,
                "selected_scope_fingerprint": scope_fingerprint,
                "structural_evidence_scope": {
                    "proves": [
                        "exact Story identity",
                        "immutable accepted Story artifact/item binding",
                        "accepted Backlog and Specification lineage",
                        "parent-bounded Specification references",
                        "required Story shape",
                        "non-empty acceptance criteria",
                        "current evidence and input fingerprints",
                    ],
                    "does_not_prove": [
                        "semantic/model quality",
                        "product value",
                        "human Sprint selection",
                        "dependency safety",
                        "Sprint candidacy",
                        "Sprint-generation readiness",
                    ],
                },
            },
        )

    def _sprint_candidates_projection(self) -> JsonObject:
        return {
            "project_id": _PROJECT_ID,
            "items": self.sprint_candidates,
            "count": len(self.sprint_candidates),
            "capacity": self.sprint_capacity,
            "sprint_owner": {
                "kind": "solo_project",
                "key": "agileforge:sprint-owner:solo-project:v1:project:1",
                "label": (
                    "[agileforge:sprint-owner:solo-project:v1:project:1] "
                    "Solo operator for Exact Project"
                ),
                "display_label": "Solo operator for Exact Project",
                "named_team_override_allowed": True,
            },
        }

    def _generate_backlog(self, body: JsonObject) -> None:
        self._assert_fields(body, set())
        if self.delivery_generation_failure:
            raise ValueError(self.delivery_generation_failure)
        self.backlog_candidate = {
            "backlog_items": [
                {
                    "backlog_item_id": "PBI-000001",
                    "requirement": "Delivery generation workflow",
                    "priority": "high",
                    "value_driver": "core",
                    "estimated_effort": "medium",
                    "justification": "Required for delivery progress.",
                }
            ],
            "is_complete": True,
            "clarifying_questions": [],
        }

    def _decide_backlog(self, body: JsonObject) -> None:
        self._assert_fields(body, {"decision", "rationale"})
        assert body["decision"] == "accepted"
        self.backlog_accepted = True

    def _generate_roadmap(self, body: JsonObject) -> None:
        self._assert_fields(body, set())
        if self.delivery_generation_failure:
            raise ValueError(self.delivery_generation_failure)
        self.roadmap_candidate = {
            "roadmap_summary": "Delivery Roadmap Summary",
            "roadmap_releases": [
                {
                    "release_name": "Release 1",
                    "theme": "Foundations",
                    "focus_area": "Core Engine",
                    "reasoning": "Initial MVP",
                    "backlog_items": [
                        {
                            "requirement": "Delivery generation workflow",
                            "priority": "high",
                            "value_driver": "core",
                            "estimated_effort": "medium",
                            "justification": "Required for delivery progress.",
                        }
                    ],
                }
            ],
            "is_complete": True,
            "clarifying_questions": [],
        }

    def _decide_roadmap(self, body: JsonObject) -> None:
        self._assert_fields(body, {"decision", "rationale"})
        assert body["decision"] == "accepted"
        self.roadmap_accepted = True

    def _generate_story(self, body: JsonObject) -> None:
        self._assert_fields(body, {"instance_key"})
        if self.reject_stale_delivery_actions and self.position_override is not None:
            actions = self.position_override.get("_actions")
            assert isinstance(actions, list)
            current_instances = {
                action.get("instance_key")
                for action in actions
                if isinstance(action, dict)
                and action.get("request_kind") == "record_story_draft"
            }
            if body["instance_key"] not in current_instances:
                message = (
                    "This delivery action changed. Reload the current Story actions."
                )
                raise ValueError(message)
        if self.delivery_generation_failure:
            raise ValueError(self.delivery_generation_failure)
        self.story_candidate = {
            "story_items": [
                {
                    "story_title": "Delivery story draft",
                    "statement": "As an operator, I want delivery generation.",
                    "persona": "Operator",
                    "acceptance_criteria": ["Controls render when available."],
                    "specification_evidence": [],
                    "invest_assessment": _valid_invest_assessment_payload(),
                    "estimated_effort": "M",
                    "effort_rationale": "Bounded delivery generation slice.",
                    "order_rationale": "First priority in backlog item.",
                    "order": 1,
                    "rank": "101",
                    "story_points": 3,
                    "dependency_candidates": [],
                }
            ],
            "is_complete": True,
            "clarifying_questions": [],
        }

    def _correct_story_set(
        self,
        body: JsonObject,
        headers: dict[str, str],
    ) -> None:
        self._assert_fields(
            body,
            {
                "instance_key",
                "accepted_story_artifact_id",
                "accepted_story_artifact_fingerprint",
            },
        )
        assert headers.get("x-agileforge-expected-decision") == _fingerprint("b")
        assert body["accepted_story_artifact_id"] == _STORY_CORRECTION_ARTIFACT_ID
        assert body["accepted_story_artifact_fingerprint"] == _fingerprint("a")
        self._generate_story(
            {
                "instance_key": body["instance_key"],
                "idempotency_key": body["idempotency_key"],
                "actor": body["actor"],
            }
        )

    def _decide_story(self, body: JsonObject) -> None:
        self._assert_fields(body, {"decision", "rationale"})
        decision = body["decision"]
        assert decision in {"accepted", "feedback", "rejected"}
        if decision == "accepted":
            self.story_accepted = True
        elif decision == "feedback":
            self.story_feedback = cast("str", body.get("rationale"))
        elif decision == "rejected":
            self.story_rejected = True
        self.story_decisions.append(dict(body))
        if self.on_story_decide is not None:
            self.on_story_decide(body)
        else:
            self.planning_review_overrides.pop("/story/reviews", None)

    def _reconcile_story_eligibility(self, body: JsonObject) -> JsonObject:
        self._assert_fields(body, {"story_ids"})
        story_ids = body["story_ids"]
        assert isinstance(story_ids, list)
        assert len(story_ids) == 1
        self.structural_reconcile_requests.append(dict(body))
        return {"ok": True, "data": {}, "errors": []}

    def _apply_story_sprint_selection(self, body: JsonObject) -> JsonObject:
        self._assert_fields(
            body,
            {"story_id", "intent", "expected_state_fingerprint", "rationale"},
        )
        self.sprint_selection_requests.append(dict(body))
        story_id = body["story_id"]
        intent = body["intent"]
        assert isinstance(story_id, int)
        assert isinstance(intent, str)
        assert intent in {"select", "remove", "defer"}
        for story in self.stories:
            if isinstance(story, dict) and story.get("story_id") == story_id:
                assert (
                    body["expected_state_fingerprint"]
                    == story["sprint_selection_state_fingerprint"]
                )
                story["sprint_selection_state"] = {
                    "select": "selected",
                    "remove": "unselected",
                    "defer": "deferred",
                }[intent]
                story["sprint_selection_state_fingerprint"] = _fingerprint(
                    str(story_id + len(self.sprint_selection_requests))
                )
                story["dependency_safe"] = False
                story["sprint_candidate"] = False
                return {"ok": True, "data": {}, "errors": []}
        message = f"Story {story_id} not found"
        raise ValueError(message)

    def _apply_story_dependencies(self, body: JsonObject) -> None:
        self._assert_fields(
            body,
            {
                "selected_story_ids",
                "selected_scope_fingerprint",
                "reviewed_edges",
            },
        )
        assert (
            body["selected_scope_fingerprint"]
            == self._story_dependencies_projection()["selected_scope_fingerprint"]
        )
        reviewed_edges = body.get("reviewed_edges")
        assert isinstance(reviewed_edges, list)
        for edge in reviewed_edges:
            assert isinstance(edge, dict)
            assert set(edge.keys()) == {
                "dependent_story_id",
                "prerequisite_story_id",
                "reason",
            }
        self.dependency_apply_requests.append(dict(body))
        selected_ids = body["selected_story_ids"]
        assert isinstance(selected_ids, list)
        self.sprint_candidates = []
        for story in self.stories:
            if isinstance(story, dict):
                selected = story.get("story_id") in selected_ids
                story["dependency_safe"] = selected
                story["sprint_candidate"] = selected
                if selected:
                    self.sprint_candidates.append(story)

    def _generate_sprint_plan(self, body: JsonObject) -> None:
        if "team_name" in body:
            self._assert_fields(
                body,
                {"team_name", "selected_story_ids", "max_story_points"},
            )
        else:
            self._assert_fields(body, {"selected_story_ids", "max_story_points"})
        max_story_points = body["max_story_points"]
        assert isinstance(max_story_points, int)
        assert not isinstance(max_story_points, bool)
        assert max_story_points > 0
        projected_candidate_ids = [
            story["story_id"]
            for story in self.sprint_candidates
            if isinstance(story, dict) and isinstance(story.get("story_id"), int)
        ]
        assert body["selected_story_ids"] == projected_candidate_ids
        if self.delivery_generation_failure:
            raise ValueError(self.delivery_generation_failure)
        team_name = body.get(
            "team_name",
            "[agileforge:sprint-owner:solo-project:v1:project:1] "
            "Solo operator for Exact Project",
        )
        assert isinstance(team_name, str)
        owner_kind = "solo_project" if "team_name" not in body else "named_team"
        owner_key = (
            "agileforge:sprint-owner:solo-project:v1:project:1"
            if owner_kind == "solo_project"
            else (
                "agileforge:sprint-owner:named-team:v1:sha256:"
                f"{sha256(team_name.encode()).hexdigest()}"
            )
        )
        self.sprint_plan_candidate = {
            "team_name": team_name,
            "sprint_owner": {
                "kind": owner_kind,
                "key": owner_key,
                "label": team_name,
                "display_label": body.get(
                    "team_name",
                    "Solo operator for Exact Project",
                ),
            },
            "sprint_goal": "Deliver Sprint 1 MVP",
            "selected_stories": [
                {
                    "story_title": "Delivery story draft",
                    "statement": "As an operator, I want delivery generation.",
                    "persona": "Operator",
                    "acceptance_criteria": ["Controls render when available."],
                    "tasks": [
                        {
                            "description": "Expose dashboard actions",
                            "task_kind": "implementation",
                            "checklist_items": ["Add buttons"],
                        }
                    ],
                }
            ],
        }

    def _decide_sprint_plan(self, body: JsonObject) -> None:
        self._assert_fields(body, {"decision", "rationale"})
        assert body["decision"] == "accepted"
        self.sprint_plan_accepted = True

    def _phase_action(self) -> str:
        phases = (
            (
                self.vision_draft is None and self.vision_candidate is None,
                "generate_vision_bootstrap",
            ),
            (self.vision_candidate is None, "record_vision_interview_turn"),
            (not self.vision_accepted, "decide_vision_review"),
            (self.goal_candidate is None, "record_product_goal_interview_turn"),
            (not self.goal_accepted, "decide_product_goal_review"),
            (
                self.specification_source is None,
                "register_specification_source",
            ),
            (
                self.specification_feedback is not None or self.specification is None,
                "structure_specification",
            ),
            (not self.specification_accepted, "decide_specification"),
            (self.backlog_candidate is None, "record_backlog_draft"),
            (not self.backlog_accepted, "decide_backlog"),
            (self.roadmap_candidate is None, "record_roadmap_draft"),
            (not self.roadmap_accepted, "decide_roadmap"),
            (self.story_candidate is None, "record_story_draft"),
            (not self.story_accepted, "decide_story"),
            (self.sprint_plan_candidate is None, "record_sprint_plan"),
            (not self.sprint_plan_accepted, "decide_sprint_plan"),
            (True, "record_backlog_draft"),
        )
        return next(action for active, action in phases if active)

    def _position_projection(self) -> JsonObject:
        request_kind = self._phase_action()
        child = _ACTION_CHILDREN[request_kind]
        endpoint = _ACTION_ENDPOINTS[request_kind]
        node_id = {
            "register_specification_source": "specification.source.register",
            "structure_specification": "specification.structure",
            "record_backlog_draft": "backlog.generate",
            "decide_backlog": "backlog.review",
            "record_roadmap_draft": "planning.roadmap.generate",
            "decide_roadmap": "planning.roadmap.review",
            "record_story_draft": "planning.story.generate",
            "decide_story": "planning.story.review",
            "record_sprint_plan": "planning.sprint.plan",
            "decide_sprint_plan": "planning.sprint.review",
        }.get(request_kind, f"internal.{request_kind}")
        fact_references: list[JsonValue] = []
        if request_kind == "structure_specification":
            assert self.specification_source is not None
            fact_references.append(
                {
                    "fact_type": "specification_source",
                    "fact_id": str(
                        self.specification_source["specification_source_id"]
                    ),
                    "fingerprint": self.specification_source["source_fingerprint"],
                }
            )
            if self.specification_feedback is not None:
                fact_references.append(
                    {
                        "fact_type": "specification_candidate",
                        "fact_id": "32",
                        "fingerprint": "sha256:hidden-specification",
                    }
                )
            if self.specification_structure_reason == "SPECIFICATION_STRUCTURER_FAILED":
                fact_references.append(
                    {
                        "fact_type": "node_attempt",
                        "fact_id": "23",
                        "fingerprint": "sha256:hidden-failed-attempt",
                    }
                )
        specification_reason = self.specification_structure_reason
        if specification_reason is None and self.specification_feedback is not None:
            specification_reason = "SPECIFICATION_FEEDBACK_RETRY_AVAILABLE"
        decision_category = (
            "waiting" if request_kind.startswith("decide_") else "available"
        )
        decision_fingerprint = {
            "decide_backlog": self.backlog_decision_fingerprint,
            "decide_roadmap": self.roadmap_decision_fingerprint,
            "decide_story": self.story_decision_fingerprint,
            "decide_sprint_plan": self.sprint_plan_decision_fingerprint,
        }.get(request_kind, self.specification_structure_decision_fingerprint)
        instance_key = "backlog_item:PBI-000001" if "story" in request_kind else None
        decision: JsonObject = {
            "node_id": node_id,
            "child_graph_id": child,
            "request_kind": request_kind,
            "category": decision_category,
            "recommendation_kind": "required",
            "instance_key": instance_key,
            "reason_code": specification_reason or "INTERNAL_REASON_CODE",
            "decision_fingerprint": decision_fingerprint,
            "fact_references": fact_references,
        }
        decisions: list[JsonValue] = [decision]
        actions: list[JsonValue] = [
            {
                "node_id": decision["node_id"],
                "instance_key": instance_key,
                "request_kind": request_kind,
                "endpoint": endpoint,
                "transport": "semantic",
            }
        ]
        revision_registration_available = self.specification_source is not None and (
            self.specification is None or self.specification_feedback is not None
        )
        if revision_registration_available:
            registration_references: list[JsonValue] = [
                {
                    "fact_type": "specification_source",
                    "fact_id": str(
                        self.specification_source["specification_source_id"]
                    ),
                    "fingerprint": self.specification_source["source_fingerprint"],
                }
            ]
            if self.specification_feedback is not None:
                registration_references.append(
                    {
                        "fact_type": "specification_candidate",
                        "fact_id": "32",
                        "fingerprint": "sha256:hidden-specification",
                    }
                )
            decisions.append(
                {
                    "node_id": "specification.source.register",
                    "child_graph_id": "specification",
                    "request_kind": "register_specification_source",
                    "category": "available",
                    "recommendation_kind": "optional_reentry",
                    "instance_key": None,
                    "reason_code": (
                        "SPECIFICATION_FEEDBACK_SOURCE_REVISION_AVAILABLE"
                        if self.specification_feedback is not None
                        else "SPECIFICATION_SOURCE_REPLACEMENT_AVAILABLE"
                    ),
                    "decision_fingerprint": "sha256:hidden-source-revision",
                    "fact_references": registration_references,
                }
            )
            actions.append(
                {
                    "node_id": "specification.source.register",
                    "instance_key": None,
                    "request_kind": "register_specification_source",
                    "endpoint": "specifications/source",
                    "transport": "semantic",
                }
            )
        return {
            "graph_version": "agileforge.workflow.hidden",
            "fact_fingerprint": "sha256:hidden-facts",
            "decisions": decisions,
            "terminal": False,
            "actions": [],
        } | {"_actions": actions}

    def position_envelope(self) -> JsonObject:
        """Return position data and advertised actions in the HTTP shape."""
        projection = (
            dict(self.position_override)
            if self.position_override is not None
            else self._position_projection()
        )
        actions = projection.pop("_actions")
        projection.setdefault("project_id", _PROJECT_ID)
        assert isinstance(actions, list)
        return {
            "status": "success",
            "data": projection,
            "actions": actions,
        }


@dataclass
class RepositoryRecoveryLifecycle(FakeLifecycle):
    """Model saved binding observations and source capture independently."""

    observation_stale: bool = False
    refresh_failure_status: int | None = None
    source_preview_requests: list[JsonObject] = field(default_factory=list)
    source_registration_attempts: list[JsonObject] = field(default_factory=list)
    source_registration_headers: list[dict[str, str]] = field(default_factory=list)
    refresh_attempts: int = 0
    source_capture_count: int = 0
    accepted_specification: JsonObject | None = None
    accepted_source_identity: JsonObject | None = None

    def _binding_id(self) -> int:
        assert self.repository is not None
        binding_id = self.repository["repository_binding_id"]
        assert isinstance(binding_id, int)
        return binding_id

    def _source_is_current(self) -> bool:
        return self.specification_source is not None and (
            self.specification_source.get("repository_binding_id") == self._binding_id()
        )

    def _recovery(self) -> JsonObject:
        assert self.repository is not None
        return {
            "reason_code": "REPOSITORY_PROVENANCE_STALE",
            "cause": "WORKTREE_CHANGED",
            "recorded_binding_id": self._binding_id(),
            "recorded_dirty": self.repository["dirty"],
            "observed_dirty": True,
            "changed_fields": ["working_tree_status"],
            "action": "refresh_repository_binding",
        }

    def _preview_fingerprint(self, body: JsonObject) -> str:
        package = {
            key: body[key]
            for key in ("source_path", "preparation_capability", "adr_paths")
        }
        checked = json.dumps([self._binding_id(), package], sort_keys=True)
        return f"sha256:{sha256(checked.encode()).hexdigest()}"

    def _mutate(
        self,
        suffix: str,
        body: JsonObject,
        headers: dict[str, str],
    ) -> tuple[int, JsonObject]:
        if suffix == "/repository/refresh":
            self._assert_fields(body, set())
            self.refresh_attempts += 1
            if self.refresh_failure_status is not None:
                return self.refresh_failure_status, {
                    "detail": {"message": "Private fixture inspection diagnostic."}
                }
            self._refresh_repository(body)
            return _HTTP_OK, self._mutation_result()
        if suffix == "/specifications/source/preview":
            return self._source_preview_response(body, headers)
        if suffix == "/specifications/source":
            return self._source_registration_response(body, headers)
        return super()._mutate(suffix, body, headers)

    def _source_preview_response(
        self, body: JsonObject, headers: dict[str, str]
    ) -> tuple[int, JsonObject]:
        self.source_preview_requests.append(dict(body))
        if self.observation_stale:
            return 422, {
                "detail": {
                    "error": {
                        "code": "REPOSITORY_PROVENANCE_STALE",
                        "message": "The saved repository observation is stale.",
                    },
                    "limits": {
                        "document_limit_bytes": SPECIFICATION_SOURCE_MAX_DOCUMENT_BYTES,
                        "package_limit_bytes": SPECIFICATION_SOURCE_MAX_BUNDLE_BYTES,
                    },
                    "repository_recovery": self._recovery(),
                    "provider_run_performed": False,
                }
            }
        status, payload = super()._mutate(
            "/specifications/source/preview", body, headers
        )
        preview = payload["data"]
        assert isinstance(preview, dict)
        preview["source_fingerprint"] = self._preview_fingerprint(body)
        return status, payload

    def _source_registration_response(
        self, body: JsonObject, headers: dict[str, str]
    ) -> tuple[int, JsonObject]:
        self._assert_fields(
            body, {"source_path", "preparation_capability", "adr_paths"}
        )
        self.source_registration_attempts.append(dict(body))
        self.source_registration_headers.append(dict(headers))
        if self.observation_stale:
            return _HTTP_CONFLICT, {
                "detail": {
                    "error": {
                        "code": "REPOSITORY_PROVENANCE_STALE",
                        "message": "The saved repository observation is stale.",
                    },
                    "output": {"repository_recovery": self._recovery()},
                }
            }
        if headers.get("x-agileforge-expected-source") != self._preview_fingerprint(
            body
        ):
            return _HTTP_CONFLICT, {
                "detail": {
                    "error": {
                        "code": "STALE_SPECIFICATION_INPUT",
                        "message": "Check the package under the new binding.",
                    }
                }
            }
        self._register_specification_source(body)
        assert self.specification_source is not None
        self.specification_source.update(
            {
                "specification_source_id": (
                    31 + len(self.specification_source_registrations)
                ),
                "repository_binding_id": self._binding_id(),
                "source_fingerprint": self._preview_fingerprint(body),
            }
        )
        self.source_capture_count += 1
        self.specification = None
        return _HTTP_OK, self._mutation_result()

    def _refresh_repository(self, body: JsonObject) -> None:
        super()._refresh_repository(body)
        assert self.repository is not None
        self.repository = {
            **self.repository,
            "repository_binding_id": self._binding_id() + 1,
            "dirty": self.observation_stale or self.repository["dirty"],
            "inspected_at": "2026-10-07T12:01:00Z",
        }
        self.observation_stale = False

    def _phase_action(self) -> str:
        if not self._source_is_current():
            return "register_specification_source"
        return super()._phase_action()

    def _specification_projection(self) -> JsonObject:
        projection = super()._specification_projection()
        current = self._source_is_current()
        state = "current" if current else "not_registered"
        if not current:
            projection.update({"source": None, "candidate": None, "review": None})
            if self.accepted_source_identity is not None:
                state = "different_binding"
                projection["stale_reason"] = "SPECIFICATION_SOURCE_NOT_REGISTERED"
        return {
            **projection,
            "schema_version": "agileforge.specification_review.v2",
            "project_id": _PROJECT_ID,
            "current": self.accepted_specification,
            "source_binding": {
                "state": state,
                "active_repository_binding_id": self._binding_id(),
                "accepted_source": self.accepted_source_identity,
            },
        }

    def _position_projection(self) -> JsonObject:
        projection = super()._position_projection()
        decisions = projection["decisions"]
        actions = projection["_actions"]
        assert isinstance(decisions, list)
        assert isinstance(actions, list)
        for decision in decisions:
            if (
                isinstance(decision, dict)
                and decision["request_kind"] == "register_specification_source"
                and self.accepted_specification is not None
            ):
                decision["recommendation_kind"] = "optional_reentry"
        for action in actions:
            if (
                isinstance(action, dict)
                and action["request_kind"] == "register_specification_source"
            ):
                action["availability"] = (
                    "locked" if self.observation_stale else "available"
                )
                if self.observation_stale:
                    action["reason_code"] = "REPOSITORY_PROVENANCE_STALE"
                    action["repository_recovery"] = self._recovery()
        return projection


@dataclass
class SprintContinuityLifecycle(FakeLifecycle):
    """Synthetic accepted Sprint lifecycle for issue #227 browser coverage."""

    sprint_active: bool = False
    start_requests: list[JsonObject] = field(default_factory=list)

    def __post_init__(self) -> None:
        """Seed accepted product context around one immutable Sprint plan."""
        self.project = {
            "project_id": _PROJECT_ID,
            "name": "Issue 227 Sprint continuity",
            "description": "Provider-free accepted Sprint lifecycle.",
            "user_stories_count": 1,
            "sprint_count": 1,
        }
        self.vision_candidate = {
            "statement": "Keep accepted Sprint intent visible.",
            "review_fingerprint": _fingerprint("a"),
        }
        self.vision_accepted = True
        self.goal_candidate = {
            "statement": "Start only the exact accepted Sprint.",
            "fingerprint": _fingerprint("b"),
        }
        self.goal_accepted = True
        self.specification_source = {
            "specification_source_id": 31,
            "source_fingerprint": _fingerprint("c"),
            "producer_capability": "to-spec",
            "preparation_capability": "grill-with-docs",
            "context": {"state": "absent", "document": None},
        }
        self.specification = {
            "title": "Accepted Sprint continuity",
            "rendered_markdown": "# Accepted Sprint continuity",
        }
        self.specification_accepted = True
        self.backlog_candidate = {
            "backlog_items": [
                {
                    "backlog_item_id": "PBI-000001",
                    "requirement": "Keep accepted Sprint intent visible.",
                }
            ]
        }
        self.backlog_accepted = True
        self.roadmap_candidate = {"roadmap_summary": "Deliver continuity."}
        self.roadmap_accepted = True
        self.story_accepted = True
        self.sprint_plan_accepted = True
        _seed_progressive_stories(self, 101, 102)
        candidate = cast("JsonObject", self.stories[0])
        candidate["sprint_selection_state"] = "selected"
        candidate["dependency_safe"] = True
        candidate["sprint_candidate"] = True
        self.sprint_candidates = [candidate]

    @staticmethod
    def _plan_fingerprint() -> str:
        return _fingerprint("a")

    @staticmethod
    def _candidate_fingerprint() -> str:
        return _fingerprint("b")

    @staticmethod
    def _task_fingerprint() -> str:
        return _fingerprint("c")

    def _sprint_status_response(self) -> tuple[int, JsonObject]:
        status = "active" if self.sprint_active else "planned"
        plan: JsonObject = {
            "sprint_id": 31,
            "status": status,
            "goal": "Deliver accepted Sprint continuity.",
            "owner": {
                "kind": "solo_project",
                "key": "agileforge:sprint-owner:solo-project:v1:project:1",
                "label": (
                    "[agileforge:sprint-owner:solo-project:v1:project:1] "
                    "Solo operator for Exact Project"
                ),
                "display_label": "Solo operator for Exact Project",
            },
            "sprint_plan_artifact_id": 41,
            "sprint_plan_artifact_decision_id": 51,
            "plan_fingerprint": self._plan_fingerprint(),
            "candidate_set_fingerprint": self._candidate_fingerprint(),
            "task_content_fingerprint": self._task_fingerprint(),
            "acceptance": {
                "rationale": "The exact scope is ready.",
                "reviewer": "operator@example.com",
                "decided_at": "2026-08-30T12:00:00Z",
            },
            "selected_stories": [
                {
                    "story_id": 101,
                    "story_item_id": "US-0101",
                    "title": "Keep accepted Sprint intent visible",
                    "story_points": 3,
                    "task_count": 1,
                }
            ],
            "total_points": 3,
            "task_count": 1,
        }
        start: JsonObject | None = None
        if self.sprint_active:
            start = {
                "start_id": 61,
                "sprint_id": 31,
                "sprint_plan_artifact_id": 41,
                "sprint_plan_artifact_decision_id": 51,
                "plan_fingerprint": self._plan_fingerprint(),
                "candidate_set_fingerprint": self._candidate_fingerprint(),
                "task_content_fingerprint": self._task_fingerprint(),
            }
        data: JsonObject = {
            "project_id": _PROJECT_ID,
            "sprint": {"sprint_id": 31, "status": status, "completed_at": None},
            "accepted_plan": plan,
            "start": start,
            "tasks": [
                {
                    "task_id": 71,
                    "sprint_id": 31,
                    "story_id": 101,
                    "instance_key": "task:71",
                    "description": "Render the accepted Sprint and next Task.",
                    "status": "To Do",
                    "fact_fingerprint": _fingerprint("e"),
                }
            ],
            "review": None,
            "closure": None,
        }
        return _HTTP_OK, self._success(data)

    def _read(self, suffix: str) -> JsonObject:
        if suffix != "/sprints/31/tasks":
            return super()._read(suffix)
        _status, envelope = self._sprint_status_response()
        data = cast("JsonObject", envelope["data"])
        return {
            "project_id": _PROJECT_ID,
            "sprint_id": 31,
            "items": data["tasks"],
        }

    def _mutate(
        self,
        suffix: str,
        body: JsonObject,
        headers: dict[str, str],
    ) -> tuple[int, JsonObject]:
        if suffix != "/sprint/start":
            return super()._mutate(suffix, body, headers)
        self._assert_fields(body, {"idempotency_key"})
        assert isinstance(body["idempotency_key"], str)
        assert body["idempotency_key"]
        assert headers.get("x-agileforge-expected-decision") == _fingerprint("e")
        self.start_requests.append(dict(body))
        self.sprint_active = True
        return _HTTP_OK, self._mutation_result()

    def _position_projection(self) -> JsonObject:
        if self.sprint_active:
            decision: JsonObject = {
                "node_id": "execution.task.complete",
                "child_graph_id": "execution",
                "request_kind": "complete_task",
                "category": "available",
                "recommendation_kind": "required",
                "instance_key": "task:71",
                "reason_code": "NEXT_TASK_READY",
                "decision_fingerprint": _fingerprint("d"),
                "fact_references": [
                    {
                        "fact_type": "task",
                        "fact_id": "71",
                        "fingerprint": _fingerprint("e"),
                    }
                ],
            }
            action: JsonObject = {
                "node_id": "execution.task.complete",
                "instance_key": "task:71",
                "request_kind": "complete_task",
                "endpoint": "sprint/task/complete",
                "transport": "semantic",
            }
            return {
                "graph_version": "agileforge.workflow.hidden",
                "fact_fingerprint": _fingerprint("f"),
                "decisions": [decision],
                "terminal": False,
                "actions": [],
                "_actions": [action],
            }
        correction: JsonObject = {
            "node_id": "planning.sprint.plan",
            "child_graph_id": "planning",
            "request_kind": "record_sprint_plan",
            "category": "available",
            "recommendation_kind": "optional_reentry",
            "instance_key": None,
            "reason_code": "SPRINT_PLAN_CORRECTION_AVAILABLE",
            "decision_fingerprint": _fingerprint("d"),
            "fact_references": [],
        }
        start: JsonObject = {
            "node_id": "planning.sprint.start",
            "child_graph_id": "planning",
            "request_kind": "start_sprint",
            "category": "available",
            "recommendation_kind": "required",
            "instance_key": None,
            "reason_code": "SPRINT_READY_TO_START",
            "decision_fingerprint": _fingerprint("e"),
            "fact_references": [
                {
                    "fact_type": "sprint_plan",
                    "fact_id": "41",
                    "fingerprint": self._plan_fingerprint(),
                },
                {
                    "fact_type": "candidate_set",
                    "fact_id": str(_PROJECT_ID),
                    "fingerprint": self._candidate_fingerprint(),
                },
                {
                    "fact_type": "sprint_plan_tasks",
                    "fact_id": "31",
                    "fingerprint": self._task_fingerprint(),
                },
            ],
        }
        actions: list[JsonValue] = [
            {
                "node_id": "planning.sprint.plan",
                "instance_key": None,
                "request_kind": "record_sprint_plan",
                "endpoint": "sprint/generate",
                "transport": "semantic",
            },
            {
                "node_id": "planning.sprint.start",
                "instance_key": None,
                "request_kind": "start_sprint",
                "endpoint": "sprint/start",
                "transport": "semantic",
            },
        ]
        return {
            "graph_version": "agileforge.workflow.hidden",
            "fact_fingerprint": _fingerprint("f"),
            "decisions": [correction, start],
            "terminal": False,
            "actions": [],
            "_actions": actions,
        }


@dataclass
class Issue260RetryLifecycle(SprintContinuityLifecycle):
    """Synthetic completed Sprint with one optional retry attempt."""

    retry_state: str = "none"
    retry_preview_blockers: list[JsonValue] = field(default_factory=list)
    retry_stale_once: bool = False
    retry_preview_requests: int = 0
    retry_requests: list[JsonObject] = field(default_factory=list)
    retry_task_completed: bool = False
    retry_task_completion_requests: list[JsonObject] = field(default_factory=list)
    retry_story_closed: bool = False
    retry_story_close_requests: list[JsonObject] = field(default_factory=list)
    retry_triage_recorded: bool = False
    retry_triage_requests: list[JsonObject] = field(default_factory=list)

    def __post_init__(self) -> None:
        """Seed the immutable source Sprint without a pending next-plan review."""
        super().__post_init__()
        assert self.project is not None
        self.project["name"] = "Issue 260 Sprint retry"
        self.sprint_plan_candidate = None
        self.sprint_plan_accepted = True

    @staticmethod
    def _retry_fingerprint() -> str:
        return _fingerprint("d")

    @staticmethod
    def _retry_task_fingerprint() -> str:
        return _fingerprint("e")

    def _dispatch(self, route: Route) -> tuple[int, JsonObject]:
        """Expose the reviewed retry read and confirmed mutation routes."""
        request = route.request
        path = urlsplit(request.url).path
        prefix = f"/api/projects/{_PROJECT_ID}"
        if path == f"{prefix}/sprint/31/retry-preview":
            assert request.method == "GET"
            return _HTTP_OK, self._success(self._retry_preview())
        if path == f"{prefix}/sprint/retry":
            assert request.method == "POST"
            return self._retry_project_sprint(
                self._request_body(route),
                dict(request.headers),
            )
        return super()._dispatch(route)

    def _retry_preview(self) -> JsonObject:
        self.retry_preview_requests += 1
        preview: JsonObject = {
            "project_id": _PROJECT_ID,
            "sprint_id": 31,
            "predecessor_retry_attempt_id": None,
            "next_ordinal": 2,
            "story_ids": [101],
            "task_ids": [71],
            "preserved_history": "Original completion evidence remains immutable.",
            "repository_provenance": {
                "state": "bound",
                "repository_binding_id": 17,
                "worktree_path": (
                    "C:/worktrees/issue-260-retry-sprint/"
                    "with-a-deliberately-long-segment-for-dialog-wrapping"
                ),
                "branch_name": "feature/issue-260-retry-sprint",
                "head_sha": "a" * 40,
                "fingerprint": _fingerprint("b"),
            },
            "blockers": self.retry_preview_blockers,
            "expected_state_fingerprint": _fingerprint("f"),
        }
        return preview

    def _retry_project_sprint(
        self,
        body: JsonObject,
        headers: dict[str, str],
    ) -> tuple[int, JsonObject]:
        self._assert_fields(
            body,
            {
                "confirm",
                "expected_state_fingerprint",
                "rationale",
                "sprint_id",
            },
        )
        assert body["confirm"] is True
        assert body["sprint_id"] == _ISSUE_260_SPRINT_ID
        assert body["expected_state_fingerprint"] == _fingerprint("f")
        assert isinstance(body["rationale"], str)
        assert body["rationale"].strip()
        assert headers.get("x-agileforge-expected-decision") == _fingerprint("b")
        assert headers.get("x-agileforge-expected-instance") == "sprint:31"
        self.retry_requests.append(dict(body))
        if self.retry_stale_once:
            self.retry_stale_once = False
            return _HTTP_CONFLICT, {
                "detail": {
                    "errors": [
                        {
                            "code": "WORKFLOW_FACT_CONFLICT",
                            "message": "The retry preview is stale.",
                        }
                    ]
                }
            }
        self.retry_state = "planned"
        return _HTTP_OK, self._success(
            {"output": {"retry_attempt_id": 101, "status": "Planned"}}
        )

    def _sprint_status_response(self) -> tuple[int, JsonObject]:
        _status, envelope = super()._sprint_status_response()
        data = cast("JsonObject", envelope["data"])
        data["sprint"] = {
            "sprint_id": 31,
            "status": "completed",
            "completed_at": "2026-09-09T09:00:00Z",
        }
        accepted_plan = cast("JsonObject", data["accepted_plan"])
        accepted_plan["status"] = "completed"
        original_start: JsonObject = {
            "start_id": 61,
            "sprint_id": 31,
            "sprint_plan_artifact_id": 41,
            "sprint_plan_artifact_decision_id": 51,
            "plan_fingerprint": self._plan_fingerprint(),
            "candidate_set_fingerprint": self._candidate_fingerprint(),
            "task_content_fingerprint": self._task_fingerprint(),
        }
        data["start"] = dict(original_start)
        data["original_start"] = dict(original_start)
        data["original_review"] = None
        data["original_closure"] = None
        data["original_triage"] = []
        tasks = cast("list[JsonObject]", data["tasks"])
        task = tasks[0]
        task["instance_key"] = "task:71"
        task["status"] = "Done"
        data["stories"] = [
            {
                "story_id": 101,
                "status": "Done",
                "sprint_ids": [31],
                "source_story_item_id": "US-0101",
                "instance_key": "story:101",
            }
        ]
        data["current_retry"] = None
        data["effective_status"] = "completed"
        if self.retry_state == "none":
            return _HTTP_OK, self._success(data)

        retry_key = "retry:101:sprint:31"
        data["current_retry"] = {
            "retry_attempt_id": 101,
            "ordinal": 2,
            "status": self.retry_state,
            "predecessor_retry_attempt_id": None,
            "sprint_instance_key": retry_key,
        }
        data["effective_status"] = self.retry_state
        task["instance_key"] = "retry:101:task:71"
        task["status"] = (
            "Done"
            if self.retry_state == "completed" or self.retry_task_completed
            else "To Do"
        )
        task["fact_fingerprint"] = self._retry_task_fingerprint()
        data["stories"] = [
            {
                "story_id": 101,
                "status": (
                    "Done"
                    if self.retry_state == "completed" or self.retry_story_closed
                    else "To Do"
                ),
                "sprint_ids": [31],
                "source_story_item_id": "US-0101",
                "instance_key": "retry:101:story:101",
            }
        ]
        if self.retry_state == "planned":
            data["start"] = None
        else:
            data["start"] = {
                "start_id": 102,
                "retry_attempt_id": 101,
                "contract_fingerprint": _fingerprint("a"),
                "decision_fingerprint": self._retry_fingerprint(),
                "started_by": "dashboard-ui",
                "started_at": "2026-09-09T12:00:00Z",
            }
        return _HTTP_OK, self._success(data)

    def _position_projection(self) -> JsonObject:
        if self.retry_state == "planned":
            decision: JsonValue = {
                "node_id": "execution.sprint.retry.start",
                "child_graph_id": "execution",
                "request_kind": "start_sprint_retry",
                "category": "available",
                "recommendation_kind": "required",
                "instance_key": "retry:101:sprint:31",
                "reason_code": "SPRINT_RETRY_READY_TO_START",
                "decision_fingerprint": self._retry_fingerprint(),
                "fact_references": [
                    {
                        "fact_type": "sprint_retry",
                        "fact_id": "101",
                        "fingerprint": _fingerprint("a"),
                    }
                ],
            }
            action: JsonValue = {
                "node_id": "execution.sprint.retry.start",
                "instance_key": "retry:101:sprint:31",
                "request_kind": "start_sprint_retry",
                "endpoint": "sprint/start",
                "transport": "semantic",
            }
        elif self.retry_state == "active" and not self.retry_task_completed:
            decision = {
                "node_id": "execution.task.complete",
                "child_graph_id": "execution",
                "request_kind": "complete_task",
                "category": "available",
                "recommendation_kind": "required",
                "instance_key": "retry:101:task:71",
                "reason_code": "NEXT_TASK_READY",
                "decision_fingerprint": _fingerprint("c"),
                "fact_references": [
                    {
                        "fact_type": "task",
                        "fact_id": "71",
                        "fingerprint": self._retry_task_fingerprint(),
                    }
                ],
            }
            action = {
                "node_id": "execution.task.complete",
                "instance_key": "retry:101:task:71",
                "request_kind": "complete_task",
                "endpoint": "sprint/task/complete",
                "transport": "semantic",
            }
        elif self.retry_state == "active" and not self.retry_story_closed:
            decision = {
                "node_id": "execution.story.close",
                "child_graph_id": "execution",
                "request_kind": "close_story",
                "category": "available",
                "recommendation_kind": "required",
                "instance_key": "retry:101:story:101",
                "reason_code": "NEXT_STORY_READY",
                "decision_fingerprint": _fingerprint("f"),
                "fact_references": [
                    {
                        "fact_type": "story",
                        "fact_id": "101",
                        "fingerprint": _fingerprint("f"),
                    }
                ],
            }
            action = {
                "node_id": "execution.story.close",
                "instance_key": "retry:101:story:101",
                "request_kind": "close_story",
                "endpoint": "story/close",
                "transport": "semantic",
            }
        elif self.retry_state == "active":
            return {
                "graph_version": "agileforge.workflow.hidden",
                "fact_fingerprint": _fingerprint("a"),
                "decisions": [],
                "terminal": False,
                "actions": [],
                "_actions": [],
            }
        elif self.retry_state == "completed" and not self.retry_triage_recorded:
            decision = {
                "node_id": "execution.sprint.triage",
                "child_graph_id": "execution",
                "request_kind": "record_post_sprint_triage",
                "category": "available",
                "recommendation_kind": "required",
                "instance_key": "retry:101:sprint:31",
                "reason_code": "POST_SPRINT_TRIAGE_REQUIRED",
                "decision_fingerprint": _fingerprint("e"),
                "fact_references": [
                    {
                        "fact_type": "sprint",
                        "fact_id": "31",
                        "fingerprint": _fingerprint("e"),
                    }
                ],
            }
            action = {
                "node_id": "execution.sprint.triage",
                "instance_key": "retry:101:sprint:31",
                "request_kind": "record_post_sprint_triage",
                "endpoint": "sprint/triage",
                "transport": "semantic",
            }
        else:
            decision = {
                "node_id": "execution.sprint.retry",
                "child_graph_id": "execution",
                "request_kind": "retry_sprint",
                "category": "available",
                "recommendation_kind": "optional_reentry",
                "instance_key": "sprint:31",
                "reason_code": "SPRINT_RETRY_AVAILABLE",
                "decision_fingerprint": _fingerprint("b"),
                "fact_references": [
                    {
                        "fact_type": "sprint_retry_target",
                        "fact_id": "31",
                        "fingerprint": _fingerprint("f"),
                    }
                ],
            }
            action = {
                "node_id": "execution.sprint.retry",
                "instance_key": "sprint:31",
                "request_kind": "retry_sprint",
                "endpoint": "sprint/retry",
                "transport": "semantic",
            }
        decisions: list[JsonValue] = [cast("JsonValue", decision)]
        actions: list[JsonValue] = [cast("JsonValue", action)]
        return {
            "graph_version": "agileforge.workflow.hidden",
            "fact_fingerprint": _fingerprint("a"),
            "decisions": decisions,
            "terminal": False,
            "actions": [],
            "_actions": actions,
        }

    def _read(self, suffix: str) -> JsonObject:
        if suffix != "/sprints":
            return super()._read(suffix)
        attempts: list[JsonValue] = [
            {
                "sprint_id": 31,
                "retry_attempt_id": None,
                "ordinal": 1,
                "status": "completed",
                "predecessor_retry_attempt_id": None,
                "sprint_instance_key": "sprint:31",
                "task_instance_keys": ["task:71"],
                "start": {
                    "start_id": 61,
                    "sprint_id": 31,
                    "sprint_plan_artifact_id": 41,
                    "sprint_plan_artifact_decision_id": 51,
                    "plan_fingerprint": self._plan_fingerprint(),
                    "candidate_set_fingerprint": self._candidate_fingerprint(),
                    "task_content_fingerprint": self._task_fingerprint(),
                },
                "task_completions": [{"task_id": 71, "status": "Done"}],
                "story_completions": [{"story_id": 101, "status": "Done"}],
                "review": {"review_id": 81, "status": "completed"},
                "closure": {"closure_id": 91, "status": "completed"},
                "triage": [],
            }
        ]
        if self.retry_state != "none":
            attempts.append(
                {
                    "sprint_id": 31,
                    "retry_attempt_id": 101,
                    "ordinal": 2,
                    "status": self.retry_state,
                    "predecessor_retry_attempt_id": None,
                    "sprint_instance_key": "retry:101:sprint:31",
                    "task_instance_keys": ["retry:101:task:71"],
                    "start": (
                        None
                        if self.retry_state == "planned"
                        else {
                            "start_id": 102,
                            "retry_attempt_id": 101,
                            "contract_fingerprint": _fingerprint("a"),
                            "decision_fingerprint": self._retry_fingerprint(),
                            "started_by": "dashboard-ui",
                            "started_at": "2026-09-09T12:00:00Z",
                        }
                    ),
                    "task_completions": (
                        [{"task_id": 71, "status": "Done"}]
                        if self.retry_task_completed or self.retry_state == "completed"
                        else []
                    ),
                    "story_completions": (
                        [{"story_id": 101, "status": "Done"}]
                        if self.retry_story_closed or self.retry_state == "completed"
                        else []
                    ),
                    "review": None,
                    "closure": None,
                    "triage": (
                        [
                            {
                                "impact": "specification",
                                "canonical_payload": {
                                    "summary": (
                                        "Update the accepted Specification "
                                        "before the next Sprint."
                                    )
                                },
                            }
                        ]
                        if self.retry_triage_recorded
                        else []
                    ),
                }
            )
        return {"project_id": _PROJECT_ID, "execution_attempts": attempts}

    def _mutate(
        self,
        suffix: str,
        body: JsonObject,
        headers: dict[str, str],
    ) -> tuple[int, JsonObject]:
        if suffix == "/sprint/task/complete":
            self._task_completion_semantics(body)
            assert body["instance_key"] == "retry:101:task:71"
            self.retry_task_completion_requests.append(dict(body))
            self.retry_task_completed = True
            return _HTTP_OK, self._mutation_result()
        if suffix == "/story/close":
            self._assert_fields(
                body,
                {
                    "actor",
                    "delivered",
                    "evidence",
                    "idempotency_key",
                    "instance_key",
                    "known_gaps",
                    "resolution",
                },
            )
            assert body["instance_key"] == "retry:101:story:101"
            assert headers.get("x-agileforge-expected-decision") == _fingerprint("f")
            assert (
                headers.get("x-agileforge-expected-instance") == "retry:101:story:101"
            )
            self.retry_story_close_requests.append(dict(body))
            self.retry_story_closed = True
            return _HTTP_OK, self._mutation_result()
        if suffix == "/sprint/triage":
            self._assert_fields(
                body,
                {
                    "actor",
                    "canonical_payload",
                    "idempotency_key",
                    "impact",
                    "instance_key",
                },
            )
            assert body["instance_key"] == "retry:101:sprint:31"
            assert body["impact"] == "specification"
            assert body["canonical_payload"] == {
                "summary": "Update the accepted Specification before the next Sprint."
            }
            assert headers.get("x-agileforge-expected-decision") == _fingerprint("e")
            assert (
                headers.get("x-agileforge-expected-instance") == "retry:101:sprint:31"
            )
            self.retry_triage_requests.append(dict(body))
            self.retry_triage_recorded = True
            return _HTTP_OK, self._mutation_result()
        assert suffix == "/sprint/start", f"Unexpected mutation: {suffix}"
        self._assert_fields(body, {"instance_key"})
        assert body["instance_key"] == "retry:101:sprint:31"
        assert (
            headers.get("x-agileforge-expected-decision") == self._retry_fingerprint()
        )
        assert headers.get("x-agileforge-expected-instance") == "retry:101:sprint:31"
        self.start_requests.append(dict(body))
        self.retry_state = "active"
        return _HTTP_OK, self._mutation_result()


@dataclass
class Issue259Lifecycle(SprintContinuityLifecycle):
    """Synthetic lifecycle for issue #259 pending Sprint review."""

    review_requests: list[JsonObject] = field(default_factory=list)
    sprint_plan_decision_fingerprint: str = field(
        default_factory=lambda: _fingerprint("f")
    )
    pending_plan_id: int = 42
    sprint_plan_decision_state: str = "pending"

    def __post_init__(self) -> None:
        """Initialize synthetic issue #259 lifecycle state."""
        super().__post_init__()
        assert self.project is not None
        self.project["name"] = "Issue 259 Pending Sprint Review"
        self.sprint_plan_accepted = False
        self._seed_pending_plan_candidate()

    def _seed_pending_plan_candidate(self) -> None:
        owner: JsonObject = {
            "kind": "solo_project",
            "key": "agileforge:sprint-owner:solo-project:v1:project:1",
            "label": (
                "[agileforge:sprint-owner:solo-project:v1:project:1] "
                "Solo operator for Exact Project"
            ),
            "display_label": "Solo operator for Exact Project",
        }
        self.sprint_plan_candidate = {
            "sprint_plan_artifact_id": self.pending_plan_id,
            "artifact_fingerprint": _fingerprint("9"),
            "sprint_owner": owner,
            "sprint_goal": "Deliver the next distinct scope.",
            "selected_stories": [
                {
                    "story_id": 102,
                    "story_item_id": "US-0102",
                    "story_title": "Next distinct Story",
                    "persona": "Operator",
                    "requirement": "Review distinct pending plan.",
                    "acceptance_criteria": ["Verify the next scope."],
                    "specification_evidence": [],
                    "invest_assessment": _valid_invest_assessment_payload(),
                    "estimated_effort": "S",
                    "story_points": 5,
                    "effort_rationale": "Single focused increment.",
                    "order_rationale": "High priority increment.",
                    "tasks": [
                        {
                            "description": "Implement the next distinct Task.",
                            "task_kind": "implementation",
                            "checklist_items": ["Verify the next scope."],
                            "specification_evidence": [],
                        }
                    ],
                }
            ],
            "total_points": 5,
            "task_count": 1,
        }

    def _sprint_status_response(self) -> tuple[int, JsonObject]:
        if self.sprint_plan_decision_state == "accepted":
            owner: JsonObject = {
                "kind": "solo_project",
                "key": "agileforge:sprint-owner:solo-project:v1:project:1",
                "label": (
                    "[agileforge:sprint-owner:solo-project:v1:project:1] "
                    "Solo operator for Exact Project"
                ),
                "display_label": "Solo operator for Exact Project",
            }
            plan: JsonObject = {
                "sprint_id": 32,
                "status": "planned",
                "goal": "Deliver the next distinct scope.",
                "owner": owner,
                "sprint_plan_artifact_id": 42,
                "sprint_plan_artifact_decision_id": 52,
                "plan_fingerprint": _fingerprint("9"),
                "candidate_set_fingerprint": self._candidate_fingerprint(),
                "task_content_fingerprint": self._task_fingerprint(),
                "acceptance": {
                    "rationale": "Reviewed the distinct next plan.",
                    "reviewer": "operator@example.com",
                    "decided_at": "2026-09-08T12:00:00Z",
                },
                "selected_stories": [
                    {
                        "story_id": 102,
                        "story_item_id": "US-0102",
                        "title": "Next distinct Story",
                        "story_points": 5,
                        "task_count": 1,
                    }
                ],
                "total_points": 5,
                "task_count": 1,
            }
            data: JsonObject = {
                "project_id": _PROJECT_ID,
                "sprint": {
                    "sprint_id": 32,
                    "status": "planned",
                    "completed_at": None,
                },
                "accepted_plan": plan,
                "start": None,
                "tasks": [
                    {
                        "task_id": 81,
                        "sprint_id": 32,
                        "story_id": 102,
                        "description": "Implement the next distinct Task.",
                        "status": "To Do",
                        "fact_fingerprint": _fingerprint("e"),
                    }
                ],
                "review": None,
                "closure": None,
            }
            return _HTTP_OK, self._success(data)

        _status_code, envelope = super()._sprint_status_response()
        data = cast("JsonObject", envelope["data"])
        data["sprint"] = {
            "sprint_id": 31,
            "status": "completed",
            "completed_at": "2026-09-08T00:00:00Z",
        }
        accepted_plan = cast("JsonObject", data["accepted_plan"])
        accepted_plan["status"] = "completed"
        data["start"] = {
            "start_id": 61,
            "sprint_id": 31,
            "sprint_plan_artifact_id": 41,
            "sprint_plan_artifact_decision_id": 51,
            "plan_fingerprint": self._plan_fingerprint(),
            "candidate_set_fingerprint": self._candidate_fingerprint(),
            "task_content_fingerprint": self._task_fingerprint(),
        }
        return _HTTP_OK, self._success(data)

    def _mutate(
        self,
        suffix: str,
        body: JsonObject,
        headers: dict[str, str],
    ) -> tuple[int, JsonObject]:
        assert suffix not in {"/sprint/start", "/sprint/generate"}
        if suffix != "/sprint/decide":
            return super()._mutate(suffix, body, headers)

        self._assert_fields(body, {"decision", "rationale"})
        assert "x-agileforge-expected-instance" not in headers
        assert body["decision"] in {"accepted", "feedback", "rejected"}

        expected_decision = headers.get("x-agileforge-expected-decision")
        if expected_decision != self.sprint_plan_decision_fingerprint:
            return _HTTP_CONFLICT, {
                "detail": {
                    "error": {
                        "code": "STALE_POSITION",
                        "message": (
                            "The candidate changed after this review opened. "
                            "Reload and review the current candidate."
                        ),
                    }
                }
            }

        self.review_requests.append(dict(body))
        decision = cast("str", body["decision"])
        self.sprint_plan_decision_state = decision
        self.sprint_plan_accepted = True
        return _HTTP_OK, self._mutation_result()

    def _position_projection(self) -> JsonObject:
        if self.sprint_plan_decision_state == "accepted":
            decision: JsonObject = {
                "node_id": "planning.sprint.start",
                "child_graph_id": "planning",
                "request_kind": "start_sprint",
                "category": "available",
                "recommendation_kind": "required",
                "instance_key": None,
                "reason_code": "SPRINT_READY_TO_START",
                "decision_fingerprint": _fingerprint("d"),
                "fact_references": [
                    {
                        "fact_type": "sprint_plan",
                        "fact_id": "42",
                        "fingerprint": _fingerprint("9"),
                    },
                    {
                        "fact_type": "candidate_set",
                        "fact_id": str(_PROJECT_ID),
                        "fingerprint": self._candidate_fingerprint(),
                    },
                    {
                        "fact_type": "sprint_plan_tasks",
                        "fact_id": "32",
                        "fingerprint": self._task_fingerprint(),
                    },
                ],
            }
            action: JsonObject = {
                "node_id": "planning.sprint.start",
                "instance_key": None,
                "request_kind": "start_sprint",
                "endpoint": "sprint/start",
                "transport": "semantic",
            }
            return cast(
                "JsonObject",
                {
                    "graph_version": "agileforge.workflow.hidden",
                    "fact_fingerprint": _fingerprint("f"),
                    "decisions": [decision],
                    "terminal": False,
                    "actions": [],
                    "_actions": [action],
                },
            )
        if self.sprint_plan_decision_state == "pending":
            pending_decision: JsonObject = {
                "node_id": "planning.sprint.review",
                "child_graph_id": "planning",
                "request_kind": "decide_sprint_plan",
                "category": "available",
                "recommendation_kind": "required",
                "instance_key": None,
                "reason_code": "SPRINT_PLAN_REVIEW_REQUIRED",
                "decision_fingerprint": self.sprint_plan_decision_fingerprint,
                "fact_references": [],
            }
            pending_action: JsonObject = {
                "node_id": "planning.sprint.review",
                "instance_key": None,
                "request_kind": "decide_sprint_plan",
                "endpoint": "sprint/decide",
                "transport": "semantic",
            }
            return cast(
                "JsonObject",
                {
                    "graph_version": "agileforge.workflow.hidden",
                    "fact_fingerprint": _fingerprint("f"),
                    "decisions": [pending_decision],
                    "terminal": False,
                    "actions": [],
                    "_actions": [pending_action],
                },
            )
        return cast(
            "JsonObject",
            {
                "graph_version": "agileforge.workflow.hidden",
                "fact_fingerprint": _fingerprint("f"),
                "decisions": [],
                "terminal": False,
                "actions": [],
                "_actions": [],
            },
        )


@dataclass
class BacklogFeedbackLifecycle(FakeLifecycle):
    """Durable #213 Backlog correction lifecycle shared by routed pages."""

    correction_state: str = "pending"
    review_requests: list[JsonObject] = field(default_factory=list)
    correction_requests: list[JsonObject] = field(default_factory=list)
    provider_entry_count: int = 0
    backlog_read_failures: int = 0

    def __post_init__(self) -> None:
        """Seed the shared project projection required by every routed page."""
        self.project = {
            "project_id": _PROJECT_ID,
            "name": "Issue 213 Backlog Feedback",
            "description": "Provider-free durable correction lifecycle.",
            "user_stories_count": 0,
            "sprint_count": 0,
        }

    @staticmethod
    def _lineage() -> JsonObject:
        return {
            "specification": {
                "spec_version_id": 41,
                "spec_hash": "sha256:issue-213-specification",
            },
            "product_goal": {
                "product_goal_artifact_id": 11,
                "product_goal_fingerprint": "sha256:issue-213-goal",
            },
        }

    @staticmethod
    def _candidate(
        artifact_id: int,
        version: int,
        *,
        supersedes: int | None = None,
    ) -> JsonObject:
        return {
            "backlog_artifact_id": artifact_id,
            "artifact_fingerprint": f"sha256:issue-213-backlog-{artifact_id}",
            "version_number": version,
            "supersedes_backlog_artifact_id": supersedes,
            "backlog_items": [
                {
                    "backlog_item_id": "PBI-000001",
                    "requirement": "Keep the retry boundary visible.",
                    "priority": "high",
                    "value_driver": "operator confidence",
                    "estimated_effort": "small",
                    "justification": "The correction state must survive reload.",
                }
            ],
            "is_complete": True,
            "clarifying_questions": [],
        }

    def _decision_fingerprint(self) -> str:
        return {
            "pending": "sha256:issue-213-review-v1",
            "feedback": "sha256:issue-213-feedback-v1",
            "active": "sha256:issue-213-active-v1",
            "failed-retry": "sha256:issue-213-failed-v1",
            "expired-recovery": "sha256:issue-213-expired-v1",
            "replacement": "sha256:issue-213-replacement-v1",
            "success": "sha256:issue-213-review-v2",
        }[self.correction_state]

    def _candidate_for_state(self) -> JsonObject:
        if self.correction_state == "success":
            return self._candidate(8, 2, supersedes=7)
        return self._candidate(7, 1)

    @staticmethod
    def _correction_action() -> JsonObject:
        return {
            "node_id": "backlog.generate",
            "instance_key": None,
            "request_kind": "record_backlog_draft",
            "endpoint": "backlog/generate",
            "transport": "semantic",
        }

    def _references(self, *, attempt: bool) -> list[JsonValue]:
        candidate = self._candidate_for_state()
        references: list[JsonValue] = [
            {
                "fact_type": "backlog",
                "fact_id": str(candidate["backlog_artifact_id"]),
                "fingerprint": candidate["artifact_fingerprint"],
            },
            {
                "fact_type": "specification",
                "fact_id": "41",
                "fingerprint": "sha256:issue-213-specification",
            },
            {
                "fact_type": "product_goal",
                "fact_id": "11",
                "fingerprint": "sha256:issue-213-goal",
            },
        ]
        if attempt:
            references.append(
                {
                    "fact_type": "node_attempt",
                    "fact_id": "91",
                    "fingerprint": "sha256:issue-213-attempt",
                }
            )
        return references

    def _planning_review_data(self, suffix: str) -> JsonObject | None:
        if suffix != "/backlog/review":
            return super()._planning_review_data(suffix)
        candidate = self._candidate_for_state()
        if self.correction_state == "success":
            return {
                "binding": {
                    "decision_fingerprint": self._decision_fingerprint(),
                    "instance_key": None,
                },
                "review": {
                    "phase": "backlog",
                    "review": {"state": "pending"},
                    "candidate": candidate,
                    "lineage": self._lineage(),
                },
            }
        if self.correction_state == "pending":
            return {
                "binding": {
                    "decision_fingerprint": self._decision_fingerprint(),
                    "instance_key": None,
                },
                "review": {
                    "phase": "backlog",
                    "review": {"state": "pending"},
                    "candidate": candidate,
                    "lineage": self._lineage(),
                },
            }
        return {
            "continuation": {
                "binding": {
                    "node_id": "backlog.generate",
                    "decision_fingerprint": self._decision_fingerprint(),
                    "instance_key": None,
                },
                "review": {
                    "phase": "backlog",
                    "review": {
                        "state": "feedback",
                        "rationale": "Show the retry boundary.",
                    },
                    "candidate": candidate,
                    "lineage": self._lineage(),
                },
            }
        }

    def _planning_review_response(
        self,
        suffix: str,
    ) -> tuple[int, JsonObject] | None:
        if suffix == "/backlog/review" and self.backlog_read_failures:
            self.backlog_read_failures -= 1
            return _HTTP_CONFLICT, {
                "detail": {
                    "error": {
                        "code": "BACKLOG_RELOAD_FAILED",
                        "message": (
                            "The authoritative Backlog projection is temporarily "
                            "unavailable."
                        ),
                    }
                }
            }
        return super()._planning_review_response(suffix)

    def _position_projection(self) -> JsonObject:
        if self.correction_state == "success":
            decision = {
                "node_id": "backlog.review",
                "child_graph_id": "backlog",
                "request_kind": "decide_backlog",
                "category": "waiting",
                "recommendation_kind": "required",
                "instance_key": None,
                "reason_code": "BACKLOG_REVIEW_REQUIRED",
                "decision_fingerprint": self._decision_fingerprint(),
                "fact_references": self._references(attempt=False),
            }
            actions: list[JsonValue] = []
        else:
            mode = {
                "pending": ("waiting", "required", "BACKLOG_REVIEW_REQUIRED", False),
                "feedback": (
                    "available",
                    "recovery",
                    "BACKLOG_REVISION_REQUIRED",
                    False,
                ),
                "active": ("waiting", "required", "BACKLOG_GENERATION_ACTIVE", False),
                "failed-retry": (
                    "available",
                    "recovery",
                    "BACKLOG_GENERATION_FAILED",
                    True,
                ),
                "expired-recovery": (
                    "available",
                    "recovery",
                    "BACKLOG_GENERATION_RECOVERY_REQUIRED",
                    True,
                ),
                "replacement": (
                    "available",
                    "recovery",
                    "BACKLOG_REVISION_REQUIRED",
                    False,
                ),
            }[self.correction_state]
            if self.correction_state == "pending":
                decision = {
                    "node_id": "backlog.review",
                    "child_graph_id": "backlog",
                    "request_kind": "decide_backlog",
                    "category": mode[0],
                    "recommendation_kind": mode[1],
                    "instance_key": None,
                    "reason_code": mode[2],
                    "decision_fingerprint": self._decision_fingerprint(),
                    "fact_references": self._references(attempt=False),
                }
                actions = []
            else:
                decision = {
                    "node_id": "backlog.generate",
                    "child_graph_id": "backlog",
                    "request_kind": "record_backlog_draft",
                    "category": mode[0],
                    "recommendation_kind": mode[1],
                    "instance_key": None,
                    "reason_code": mode[2],
                    "decision_fingerprint": self._decision_fingerprint(),
                    "fact_references": self._references(attempt=mode[3]),
                }
                actions = (
                    []
                    if self.correction_state == "active"
                    else [self._correction_action()]
                )
        return cast(
            "JsonObject",
            {
                "graph_version": "agileforge.workflow.hidden",
                "fact_fingerprint": "sha256:issue-213-facts",
                "decisions": [decision],
                "terminal": False,
                "actions": [],
                "_actions": actions,
            },
        )

    def _mutate(
        self,
        suffix: str,
        body: JsonObject,
        headers: dict[str, str],
    ) -> tuple[int, JsonObject]:
        if suffix == "/backlog/decide":
            self._assert_fields(body, {"decision", "rationale"})
            assert body["decision"] == "feedback"
            assert body["rationale"] == "Show the retry boundary."
            assert (
                headers["x-agileforge-expected-decision"]
                == self._decision_fingerprint()
            )
            self.review_requests.append(dict(body))
            self.correction_state = "feedback"
            return _HTTP_OK, self._mutation_result()
        if suffix == "/backlog/generate":
            self._assert_fields(body, set())
            self.correction_requests.append(dict(body))
            if self.correction_state == "active":
                return _HTTP_CONFLICT, {
                    "detail": {
                        "error": {
                            "code": "TRANSITION_NOT_AVAILABLE",
                            "message": "A Backlog correction is already active.",
                        }
                    }
                }
            if self.correction_state == "replacement":
                return _HTTP_CONFLICT, {
                    "detail": {
                        "error": {
                            "code": "STALE_POSITION",
                            "message": "The Backlog correction action was replaced.",
                        }
                    }
                }
            self.provider_entry_count += 1
            return _HTTP_OK, self._mutation_result()
        return super()._mutate(suffix, body, headers)

    def begin_correction(self) -> None:
        """Persist a single simulated provider entry and its active lease."""
        assert self.correction_state in {"feedback", "failed-retry", "replacement"}
        self.provider_entry_count += 1
        self.correction_state = "active"


def test_sprint_review_browser_shows_accepted_invest_without_false_gate() -> None:
    """Render accepted INVEST evidence without changing profile or Sprint state."""
    source = (_PROJECT_ROOT / "frontend" / "project.js").read_text(encoding="utf-8")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport=_DESKTOP_VIEWPORT)
            page.set_content('<main id="review-root"></main>')
            page.add_script_tag(content=source)
            page.evaluate(
                """async (assessment) => {
                    const owner = {
                        kind: 'solo_project',
                        key: 'agileforge:sprint-owner:solo-project:v1:project:1',
                        label: [
                            '[agileforge:sprint-owner:solo-project:v1:project:1]',
                            'Solo operator for Exact Project',
                        ].join(' '),
                        display_label: 'Solo operator for Exact Project',
                    };
                    if (!await validateSprintOwnerProjection(owner, 1)) {
                        throw new Error('Sprint owner fixture is invalid.');
                    }
                    const selected = {
                        binding: {
                            decision_fingerprint: 'sha256:sprint-review-decision',
                            instance_key: null,
                        },
                        review: {
                            phase: 'sprint_plan',
                            review: {state: 'pending'},
                            project_id: 1,
                            candidate: {
                                sprint_owner: owner,
                                sprint_goal: 'Deliver exact accepted evidence.',
                                selected_stories: [{
                                    title: 'Delivery story draft',
                                    statement: (
                                        'As an operator, I want exact review '
                                        + 'evidence.'
                                    ),
                                    persona: 'operator',
                                    acceptance_criteria: [
                                        'Accepted evidence is visible.',
                                    ],
                                    specification_evidence: [],
                                    invest_assessment: assessment,
                                    reason_for_selection: 'Highest accepted value.',
                                    tasks: [{
                                        description: 'Render the accepted evidence',
                                        task_kind: 'implementation',
                                        checklist_items: ['Verify review output'],
                                        specification_evidence: [],
                                    }],
                                }],
                            },
                        },
                    };
                    document.querySelector('#review-root').innerHTML =
                        planningReviewCardMarkup(
                            'Sprint plan review', selected, 'sprint', 0,
                        );
                }""",
                _valid_invest_assessment_payload(),
            )

            review = page.locator('[data-planning-review-card="sprint"]')
            expect(review).to_be_visible()
            expect(review.locator('[data-invest-assessment="true"]')).to_be_visible()
            expect(review).to_contain_text("Self-contained Story increment.")
            expect(review).not_to_contain_text("Quality Assessment Incomplete")
            expect(review).not_to_contain_text("Acceptance is disabled.")
            expect(
                review.locator(
                    '[data-planning-review="sprint"][data-review-decision="accepted"]'
                )
            ).to_be_enabled()
        finally:
            browser.close()


@pytest.fixture(scope="module")
def dashboard_harness() -> Iterator[DashboardHarness]:
    """Start one clean isolated AgileForge profile with no provider credentials."""
    profile_name = f"task8-e2e-{uuid4().hex[:10]}"
    status = dev_main(
        ["init", "--profile", profile_name, "--mode", "development"],
        checkout_root=_PROJECT_ROOT,
    )
    assert status == 0
    profile = load_profile(_PROJECT_ROOT, profile_name)
    environment = _launcher_child_environment(profile)
    environment[LAUNCHER_CHILD_ENV] = LAUNCHER_CHILD_VALUE
    launch_nonce = uuid4().hex
    environment[UI_LAUNCH_NONCE_ENV] = launch_nonce
    environment.pop("OPEN_ROUTER_API_KEY", None)
    port = select_loopback_port()
    child = start_ui(
        checkout_root=_PROJECT_ROOT,
        environment=environment,
        port=port,
        reload=False,
    )
    expected = ExpectedUIRuntime(
        checkout_root=_PROJECT_ROOT,
        commit=profile.checkout.commit,
        business_database=profile.business_database,
        trace_database=profile.trace_database,
        process_id=child.process.pid,
        launch_nonce=launch_nonce,
    )
    wait_for_readiness(child, expected=expected, timeout=15)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            yield DashboardHarness(
                url=f"{child.url}/dashboard",
                profile=profile_name,
                browser=browser,
            )
        finally:
            browser.close()
            stop_ui(child)
            reset_profile(_PROJECT_ROOT, profile_name, profile_name)


def _repository_fixture(path: Path, *, dirty: bool) -> JsonObject:
    path.mkdir(parents=True)
    repository = Repo.init(path, initial_branch="main")
    source = path / "product-direction.txt"
    source.write_text("Durable product direction.\n", encoding="utf-8")
    repository.index.add([source.name])
    actor = Actor("AgileForge UI Test", "ui-test@example.invalid")
    repository.index.commit("Initial fixture", author=actor, committer=actor)
    if dirty:
        source.write_text(
            "Durable product direction.\nUncommitted operator note.\n",
            encoding="utf-8",
        )
    assert repository.is_dirty(untracked_files=True) is dirty
    warning: list[JsonValue] = (
        [
            {
                "message": (
                    "Working tree has uncommitted changes in a deliberately long "
                    "nested source path that must wrap on narrow screens."
                )
            }
        ]
        if dirty
        else []
    )
    return {
        "worktree_path": str(path),
        "common_git_dir": str(path / ".git"),
        "head_sha": repository.head.commit.hexsha,
        "branch_name": "main",
        "detached_head": False,
        "dirty": dirty,
        "inspected_at": "2026-08-10T12:00:00Z",
        "warnings": warning,
        "remotes": [],
        "status_fingerprint": "sha256:hidden-repository-status",
    }


def _create_project(
    page: Page,
    *,
    name: str,
    description: str,
    repository_path: str | None,
) -> None:
    page.goto(page.url or "about:blank")
    page.locator("#open-create-project").click()
    page.locator("#modal-project-name").fill(name)
    page.locator("#modal-project-description").fill(description)
    if repository_path is not None:
        page.locator("#modal-repository-path").fill(repository_path)
    page.locator("#btn-submit-project").click()
    page.wait_for_url(f"**/dashboard/project.html?id={_PROJECT_ID}")


def _accept_review(page: Page, scope: str) -> None:
    page.locator(
        f'[data-review-scope="{scope}"][data-review-decision="accepted"]'
    ).click()
    expect(page.locator("#human-action-dialog")).to_be_visible()
    page.locator("#human-action-submit").click()
    expect(page.locator("#human-action-dialog")).not_to_be_visible()


def _assert_no_horizontal_overflow(page: Page) -> None:
    fits = page.evaluate(
        "document.documentElement.scrollWidth === document.documentElement.clientWidth"
    )
    assert fits is True


def _assert_no_control_overlap(page: Page) -> None:
    overlaps = page.evaluate(
        """() => {
            const nodes = [...document.querySelectorAll(
                'header a, header button, main button, main input, main textarea'
            )].filter((node) => {
                const rect = node.getBoundingClientRect();
                const style = getComputedStyle(node);
                return rect.width > 0 && rect.height > 0
                    && style.visibility !== 'hidden' && style.display !== 'none';
            });
            const collisions = [];
            for (let leftIndex = 0; leftIndex < nodes.length; leftIndex += 1) {
                for (
                    let rightIndex = leftIndex + 1;
                    rightIndex < nodes.length;
                    rightIndex += 1
                ) {
                    const left = nodes[leftIndex];
                    const right = nodes[rightIndex];
                    if (left.contains(right) || right.contains(left)) continue;
                    const a = left.getBoundingClientRect();
                    const b = right.getBoundingClientRect();
                    const width = Math.min(a.right, b.right) - Math.max(a.left, b.left);
                    const height = Math.min(a.bottom, b.bottom)
                        - Math.max(a.top, b.top);
                    if (width > 1 && height > 1) {
                        const leftName = left.id || left.textContent.trim();
                        const rightName = right.id || right.textContent.trim();
                        collisions.push(`${leftName} / ${rightName}`);
                    }
                }
            }
            return collisions;
        }"""
    )
    assert overlaps == []


def _assert_human_only_surface(page: Page) -> None:
    body_text = page.locator("body").inner_text()
    for forbidden in (
        "INTERNAL_REASON_CODE",
        "agileforge.workflow.hidden",
    ):
        assert forbidden not in body_text
    assert (
        page.locator(
            'input[id*="fingerprint"], input[id*="commit"], '
            'input[id*="dirty"], select[id*="model"], textarea[id*="payload"]'
        ).count()
        == 0
    )


def _assert_screenshot_size(path: Path, expected: ViewportSize) -> None:
    payload = path.read_bytes()
    width = int.from_bytes(payload[_PNG_WIDTH_START:_PNG_WIDTH_END], "big")
    height = int.from_bytes(payload[_PNG_HEIGHT_START:_PNG_HEIGHT_END], "big")
    assert (width, height) == (expected["width"], expected["height"])


def _select_workspace_stage(page: Page, stage_id: int) -> None:
    """Navigate through the persistent lifecycle map before inspecting a stage."""
    stage = page.locator(f"#workspace-stage-{stage_id}")
    if "Viewing" not in stage.inner_text():
        stage.click()
    expect(stage).to_contain_text("Viewing")


def _complete_vision_and_goal(
    page: Page,
    fake: FakeLifecycle,
    *,
    replace_vision_during_review: bool = False,
) -> None:
    _select_workspace_stage(page, 2)
    expect(page.locator("#vision-response")).not_to_be_visible()
    expect(page.get_by_role("button", name="Generate Vision draft")).to_be_visible()
    page.get_by_role("button", name="Generate Vision draft").click()
    expect(page.locator("#vision-response")).to_be_visible()
    expect(page.get_by_text("Which product team should benefit first?")).to_be_visible()
    page.locator("#vision-response").fill(
        "Product teams need one durable place to review lifecycle decisions."
    )
    page.locator('form[data-interview-scope="vision"] button[type="submit"]').click()
    expect(page.get_by_text("Vision candidate", exact=True)).to_be_visible()
    expect(
        page.locator("#vision-panel").get_by_text(
            "Give product teams a durable, reviewable lifecycle.", exact=True
        )
    ).to_be_visible()
    if replace_vision_during_review:
        page.locator(
            '[data-review-scope="vision"][data-review-decision="accepted"]'
        ).click()
        expect(page.locator("#human-action-dialog")).to_be_visible()
        fake.vision_candidate = {
            "statement": "Give product teams a replacement lifecycle candidate.",
            "components": [
                {
                    "name": "target_user",
                    "value": "Replacement pilot team",
                    "source_kinds": ["human"],
                }
            ],
            "assumptions": [],
            "conflicts": [],
            "questions": [],
            "review_fingerprint": "sha256:hidden-vision-replacement",
        }
        page.locator("#human-action-submit").click()
        expect(page.locator("#human-action-error")).to_contain_text("candidate changed")
        assert fake.vision_accepted is False
        page.locator("#human-action-close").click()
        page.locator("#refresh-project").click()
        expect(
            page.locator("#vision-panel").get_by_text(
                "Give product teams a replacement lifecycle candidate.", exact=True
            )
        ).to_be_visible()
    _accept_review(page, "vision")
    _select_workspace_stage(page, 3)
    expect(page.locator("#goal-response")).to_be_visible()
    page.locator("#goal-response").fill(
        "One pilot team should finish the lifecycle with durable review evidence."
    )
    page.locator('form[data-interview-scope="goal"] button[type="submit"]').click()
    expect(page.get_by_text("Exact Product Goal candidate")).to_be_visible()
    _accept_review(page, "goal")
    expect(page.get_by_text("Active Product Goal")).to_be_visible()


def _record_and_review_definition(page: Page) -> None:
    _submit_specification_source(
        page,
        "specs/product-specification.md",
        "docs/adr/0004-registered-source.md",
    )
    expect(page.get_by_role("button", name="Structure Specification")).to_be_visible()
    page.locator('[data-direct-action="structure_specification"]').click()
    expect(page.get_by_text("Human lifecycle review")).to_be_visible()
    expect(
        page.get_by_text("Every candidate has a scoped human decision.")
    ).to_be_visible()
    _accept_review(page, "specification")


def _check_specification_source(
    page: Page,
    source_path: str,
    adr_path: str,
) -> Locator:
    _select_workspace_stage(page, 4)
    form = page.locator("#specification-panel").locator(
        'form[data-specification-source-form="true"]'
    )
    form.locator('[name="source_path"]').fill(source_path)
    form.locator('[name="adr_paths"]').fill(adr_path)
    form.locator('[name="preparation_capability"]').select_option("grill-with-docs")
    form.locator('[data-specification-source-preview="true"]').click()
    expect(form.locator('[data-specification-source-status="true"]')).to_contain_text(
        "Checked"
    )
    return form


def _submit_specification_source(
    page: Page,
    source_path: str,
    adr_path: str,
) -> None:
    form = _check_specification_source(page, source_path, adr_path)
    form.evaluate("form => form.requestSubmit()")


def _assert_specification_refresh_stays_locked(page: Page) -> None:
    page.evaluate(
        """() => {
            window.issue204OriginalStructureButton = document.querySelector(
                '[data-direct-action="structure_specification"]',
            );
        }"""
    )
    page.locator("#refresh-project").click()
    page.wait_for_function(
        """() => window.issue204OriginalStructureButton
            !== document.querySelector(
                '[data-direct-action="structure_specification"]',
            )"""
    )
    replacement = page.locator('[data-direct-action="structure_specification"]')
    expect(replacement).to_be_disabled()
    expect(replacement).to_have_attribute("aria-busy", "true")
    expect(
        page.locator('[data-specification-revision-registration="true"]')
    ).to_have_attribute("aria-disabled", "true")
    replacement.evaluate("button => button.click()")
    page.wait_for_timeout(_UI_SETTLE_MS)
    assert page.evaluate("window.issue204Requests.length") == 1


def _assert_issue_204_failure_restores_source_controls(page: Page) -> None:
    button = page.locator('[data-direct-action="structure_specification"]')
    status = page.locator('[data-specification-structuring-status="true"]')
    expect(button).to_be_enabled()
    expect(button).not_to_have_attribute("aria-busy", "true")
    expect(status).to_contain_text(
        "Specification structurer provider execution failed."
    )
    expect(status).to_contain_text("No new candidate was produced.")
    expect(status).to_contain_text("The prior candidate and Feedback remain current.")
    expect(page.get_by_text("Prior Feedback candidate", exact=False)).to_be_visible()
    expect(button).to_be_visible()
    current = page.locator('[data-current-specification-source="true"]')
    expect(current).to_be_visible()
    expect(current).to_contain_text("Current registered Specification source")
    expect(current).to_contain_text("specs/issue-204.md")
    revision = page.locator('[data-specification-revision-registration="true"]')
    expect(revision).to_be_visible()
    expect(revision).not_to_have_attribute("open", "")
    expect(
        revision.locator('form[data-specification-source-form="true"]')
    ).not_to_be_visible()
    expect(revision).not_to_have_attribute("aria-disabled", "true")
    assert revision.evaluate("details => !details.hasAttribute('inert')")
    assert (
        revision.locator("button, input, textarea, select").evaluate_all(
            "controls => controls.every((control) => !control.disabled)"
        )
        is True
    )


def _assert_workspace_viewing_current(
    viewing_stage: Locator,
    current_stage: Locator,
    *,
    same_stage: bool,
    reconciled_content: Locator | None = None,
) -> None:
    """Keep local Viewing distinct from the graph's current-stage marker."""
    if reconciled_content is not None:
        reconciled_content.wait_for(state="attached")
    expect(viewing_stage).to_contain_text("Viewing")
    expect(current_stage).to_have_attribute("aria-current", "step")
    if not same_stage:
        expect(current_stage).not_to_contain_text("Viewing")


def _assert_create_modal_keyboard_contract(page: Page) -> None:
    opener = page.locator("#open-create-project")
    opener.click()
    expect(page.locator("#create-project-modal")).to_be_visible()
    assert page.locator("#dashboard-content").evaluate("element => element.inert")
    page.keyboard.press("Escape")
    expect(page.locator("#create-project-modal")).not_to_be_visible()
    assert opener.evaluate("element => element === document.activeElement")

    opener.click()
    page.locator("#close-create-project").focus()
    page.keyboard.press("Shift+Tab")
    assert page.locator("#btn-submit-project").evaluate(
        "element => element === document.activeElement"
    )
    page.keyboard.press("Tab")
    assert page.locator("#close-create-project").evaluate(
        "element => element === document.activeElement"
    )
    page.keyboard.press("Escape")


def _attach_and_refresh_repository(
    page: Page,
    fake: FakeLifecycle,
    repository_path: Path,
) -> None:
    _select_workspace_stage(page, 1)
    page.locator('[data-repository-action="attach"]').click()
    page.locator("#human-action-path").fill(str(repository_path))
    page.locator("#human-action-submit").click()
    expect(
        page.locator("#repository-panel").get_by_text(str(repository_path))
    ).to_be_visible()
    stage_before_refresh = page.locator("#lifecycle-stage-strip").inner_text()
    page.locator("#repository-panel").locator(
        '[data-repository-action="refresh"]'
    ).click()
    page.wait_for_timeout(_UI_SETTLE_MS)
    assert fake.refresh_count == 1
    assert page.locator("#lifecycle-stage-strip").inner_text() == stage_before_refresh


def test_issue_204_structuring_reports_local_state_and_reloads_successor(
    dashboard_harness: DashboardHarness,
) -> None:
    """Keep deferred, failed, and successful structuring visible in place."""
    fake = FakeLifecycle(
        repositories={},
        project={
            "project_id": _PROJECT_ID,
            "name": "Issue 204 lifecycle",
            "description": "Provider-free Specification structuring coverage.",
        },
        vision_candidate={"statement": "Accepted Vision"},
        vision_accepted=True,
        goal_candidate={"statement": "Accepted Product Goal"},
        goal_accepted=True,
        specification_source={
            "specification_source_id": 31,
            "source_fingerprint": "sha256:issue-204-source",
            "producer_capability": "to-spec",
            "preparation_capability": "grill-with-docs",
            "source": {"relative_path": "specs/issue-204.md"},
            "context": {"state": "absent", "document": None},
            "adrs": [],
        },
        specification={"rendered_markdown": "# Prior Feedback candidate"},
        specification_feedback="Restore the exact observable contract.",
    )
    context = dashboard_harness.browser.new_context(viewport=_DESKTOP_VIEWPORT)
    context.route("**/api/**", fake.handle)
    page = context.new_page()
    page.goto(
        f"{dashboard_harness.url}/project.html?id={_PROJECT_ID}",
        wait_until="networkidle",
    )
    _select_workspace_stage(page, 4)
    page.evaluate(
        """() => {
            const originalFetch = window.fetch.bind(window);
            window.issue204Requests = [];
            window.resolveIssue204Structure = null;
            window.fetch = (input, init = {}) => {
                const url = String(input);
                if (url.endsWith('/specifications/structure')
                        && init.method === 'POST') {
                    window.issue204Requests.push({
                        headers: Object.fromEntries(new Headers(init.headers)),
                    });
                    return new Promise((resolve) => {
                        window.resolveIssue204Structure = (response) => {
                            window.resolveIssue204Structure = null;
                            resolve(new Response(JSON.stringify(response.body), {
                                status: response.status,
                                headers: { 'Content-Type': 'application/json' },
                            }));
                        };
                    });
                }
                return originalFetch(input, init);
            };
        }"""
    )

    button = page.locator('[data-direct-action="structure_specification"]')
    expect(button).to_be_visible()
    expect(button).to_contain_text("Retry structuring from unchanged source")
    specification_stage = page.locator("#workspace-stage-4")
    stories_stage = page.locator("#workspace-stage-7")
    _assert_workspace_viewing_current(
        specification_stage, specification_stage, same_stage=True
    )
    button.click()
    page.wait_for_function("window.resolveIssue204Structure !== null")

    status = page.locator('[data-specification-structuring-status="true"]')
    expect(button).to_be_disabled()
    expect(button).to_have_attribute("aria-busy", "true")
    expect(button).to_contain_text("Structuring Specification...")
    expect(status).to_be_visible()
    expect(status).to_have_text("Structuring Specification...")
    expect(page.locator('[data-current-specification-source="true"]')).to_be_visible()
    revision = page.locator('[data-specification-revision-registration="true"]')
    expect(revision).not_to_have_attribute("open", "")
    expect(revision).to_have_attribute("aria-disabled", "true")
    assert (
        revision.locator("button, input, textarea, select").evaluate_all(
            "controls => controls.every((control) => control.disabled)"
        )
        is True
    )
    assert page.evaluate("window.issue204Requests.length") == 1
    assert (
        page.evaluate(
            "window.issue204Requests[0].headers['x-agileforge-expected-decision']"
        )
        == "sha256:hidden-decision"
    )

    _assert_specification_refresh_stays_locked(page)

    fake.specification_structure_reason = "SPECIFICATION_STRUCTURER_FAILED"
    fake.specification_structure_decision_fingerprint = "sha256:failed-decision"
    page.evaluate(
        """window.resolveIssue204Structure({
            status: 409,
            body: {
                detail: {
                    error: {
                        code: 'SPECIFICATION_PRODUCER_FAILED',
                        message: 'Specification structurer provider execution failed.',
                    },
                },
            },
        })"""
    )
    _assert_issue_204_failure_restores_source_controls(page)
    assert page.evaluate("window.issue204Requests.length") == 1

    button.click()
    page.wait_for_function("window.resolveIssue204Structure !== null")
    expect(button).to_be_disabled()
    assert [
        request["headers"]["x-agileforge-expected-decision"]
        for request in page.evaluate("window.issue204Requests")
    ] == ["sha256:hidden-decision", "sha256:failed-decision"]
    fake.specification = {"rendered_markdown": "# Successor pending candidate"}
    fake.specification_feedback = None
    stories_stage.click()
    page.evaluate(
        """window.resolveIssue204Structure({
            status: 200,
            body: { status: 'success', data: { output: { recorded: true } } },
        })"""
    )

    _assert_workspace_viewing_current(
        stories_stage,
        specification_stage,
        same_stage=False,
        reconciled_content=page.get_by_text("Successor pending candidate", exact=False),
    )
    specification_stage.click()
    expect(page.get_by_text("Successor pending candidate", exact=False)).to_be_visible()
    expect(
        page.locator(
            '[data-review-scope="specification"][data-review-decision="accepted"]'
        )
    ).to_be_visible()
    expect(
        page.get_by_role(
            "button",
            name="Retry structuring from unchanged source",
        )
    ).not_to_be_visible()
    assert fake.api_errors == []
    context.close()


def test_issue_211_shows_current_source_through_specification_lifecycle(
    dashboard_harness: DashboardHarness,
) -> None:
    """Keep initial and revised source registration visibly distinct."""
    fake = FakeLifecycle(
        repositories={},
        project={
            "project_id": _PROJECT_ID,
            "name": "Issue 211 lifecycle",
            "description": "Provider-free registered source state coverage.",
        },
        vision_candidate={"statement": "Accepted Vision"},
        vision_accepted=True,
        goal_candidate={"statement": "Accepted Product Goal"},
        goal_accepted=True,
    )
    context, page = _open_project_page(dashboard_harness, fake)

    _submit_specification_source(
        page,
        "specs/current-specification.md",
        "docs/adr/0004-source.md",
    )

    current = page.locator('[data-current-specification-source="true"]')
    expect(current).to_be_visible()
    expect(current).to_have_attribute("role", "status")
    expect(current).to_contain_text("Current registered Specification source")
    expect(current).to_contain_text("specs/current-specification.md")
    expect(current).to_contain_text("docs/adr/0004-source.md")
    expect(current).to_contain_text("grill-with-docs")
    revision = page.locator('[data-specification-revision-registration="true"]')
    expect(revision).to_be_visible()
    expect(revision).not_to_have_attribute("open", "")
    expect(
        revision.locator('form[data-specification-source-form="true"]')
    ).not_to_be_visible()
    revision.locator("summary").click()
    expect(
        revision.locator('form[data-specification-source-form="true"]')
    ).to_be_visible()
    _submit_specification_source(
        page,
        "specs/revised-source.md",
        "docs/adr/0005-revised.md",
    )

    expect(current).to_contain_text("specs/revised-source.md")
    expect(current).to_contain_text("docs/adr/0005-revised.md")
    revision = page.locator('[data-specification-revision-registration="true"]')
    expect(revision).not_to_have_attribute("open", "")
    expect(
        revision.locator('form[data-specification-source-form="true"]')
    ).not_to_be_visible()
    assert [
        request["source_path"] for request in fake.specification_source_registrations
    ] == ["specs/current-specification.md", "specs/revised-source.md"]

    fake.specification = {"rendered_markdown": "# Pending source review"}
    page.locator("#refresh-project").click()
    expect(current).to_be_visible()
    expect(page.get_by_text("Pending source review", exact=False)).to_be_visible()
    expect(
        page.locator(
            '[data-review-scope="specification"][data-review-decision="accepted"]'
        )
    ).to_be_visible()

    fake.specification_feedback = "Use a more observable source contract."
    page.locator("#refresh-project").click()
    expect(current).to_be_visible()
    expect(
        page.get_by_text("Choose how to address Specification Feedback")
    ).to_be_visible()
    expect(revision).to_be_visible()
    expect(revision).not_to_have_attribute("open", "")
    expect(
        revision.locator('form[data-specification-source-form="true"]')
    ).not_to_be_visible()

    assert fake.specification_source is not None
    fake.specification_source["adrs"] = []
    page.locator("#refresh-project").click()
    expect(current).to_be_visible()
    expect(current).to_contain_text("No ADRs")
    assert fake.api_errors == []
    context.close()


def test_issue_211_fails_closed_for_malformed_and_hostile_source_projections(
    dashboard_harness: DashboardHarness,
) -> None:
    """Prevent malformed source evidence from exposing mutations or markup."""
    context = dashboard_harness.browser.new_context(viewport=_DESKTOP_VIEWPORT)
    page = context.new_page()
    page.goto(
        f"{dashboard_harness.url}/project.html?id={_PROJECT_ID}",
        wait_until="networkidle",
    )
    page.wait_for_function("typeof globalThis.specificationPanelMarkup === 'function'")
    _select_workspace_stage(page, 4)
    registration_action: JsonObject = {
        "request_kind": "register_specification_source",
        "endpoint": "specifications/source",
        "transport": "semantic",
    }
    structuring_action: JsonObject = {
        "request_kind": "structure_specification",
        "endpoint": "specifications/structure",
        "transport": "semantic",
    }
    valid_source: JsonObject = {
        "specification_source_id": 31,
        "source_fingerprint": "sha256:issue-211-source",
        "preparation_capability": "grill-with-docs",
        "source": {"relative_path": "specs/current-specification.md"},
        "adrs": [{"relative_path": "docs/adr/0004-source.md"}],
    }
    candidate: JsonObject = {"rendered_markdown": "# Candidate"}
    position: JsonObject = {
        "decisions": [
            {
                "node_id": "specification.structure",
                "request_kind": "structure_specification",
                "category": "available",
                "decision_fingerprint": "sha256:issue-211-structure",
                "fact_references": [
                    {
                        "fact_type": "specification_source",
                        "fact_id": "31",
                        "fingerprint": "sha256:issue-211-source",
                    }
                ],
            }
        ]
    }

    for review_state in ("rejected", "accepted"):
        page.evaluate(
            """({ projection, actions }) => {
                document.querySelector('#specification-panel').innerHTML =
                    specificationPanelMarkup(projection, actions, {});
            }""",
            {
                "projection": {
                    "source": valid_source,
                    "candidate": candidate,
                    "review": {"state": review_state},
                },
                "actions": [registration_action],
            },
        )
        revision = page.locator('[data-specification-revision-registration="true"]')
        expect(revision).to_be_visible()
        expect(revision).not_to_have_attribute("open", "")
        expect(
            revision.locator('form[data-specification-source-form="true"]')
        ).not_to_be_visible()

    malformed_sources = [
        {**valid_source, "source": {"relative_path": "   "}},
        {**valid_source, "preparation_capability": "   "},
        {**valid_source, "adrs": "docs/adr/not-an-array.md"},
        {**valid_source, "adrs": [{"relative_path": "   "}]},
    ]
    for source in malformed_sources:
        page.evaluate(
            """({ projection, actions, position }) => {
                document.querySelector('#specification-panel').innerHTML =
                    specificationPanelMarkup(projection, actions, position);
            }""",
            {
                "projection": {"source": source, "candidate": None, "review": None},
                "actions": [registration_action, structuring_action],
                "position": position,
            },
        )
        unavailable = page.locator(
            '[data-current-specification-source-unavailable="true"]'
        )
        expect(unavailable).to_be_visible()
        expect(unavailable).to_have_attribute("role", "alert")
        expect(
            page.locator('form[data-specification-source-form="true"]')
        ).to_have_count(0)
        expect(
            page.locator('[data-direct-action="structure_specification"]')
        ).to_have_count(0)

    hostile = '<img src=x onerror="window.issue211Xss=true">'
    hostile_source = {
        **valid_source,
        "source": {"relative_path": hostile},
        "preparation_capability": hostile,
        "adrs": [{"relative_path": hostile}],
    }
    page.evaluate(
        """({ projection }) => {
            window.issue211Xss = false;
            document.querySelector('#specification-panel').innerHTML =
                specificationPanelMarkup(projection, [], {});
        }""",
        {"projection": {"source": hostile_source, "candidate": None, "review": None}},
    )
    current = page.locator('[data-current-specification-source="true"]')
    expect(current).to_contain_text(hostile)
    assert current.locator("img").count() == 0
    assert "<img" not in current.inner_html()
    assert page.evaluate("window.issue211Xss") is False
    context.close()


def _source_recovery_fake(
    repository_path: Path,
    *,
    accepted: bool = False,
) -> RepositoryRecoveryLifecycle:
    repository: JsonObject = {
        **_repository_fixture(repository_path, dirty=False),
        "repository_binding_id": _SOURCE_RECOVERY_BINDING_ID,
    }
    fake = RepositoryRecoveryLifecycle(
        repositories={str(repository_path): repository},
        repository=repository,
        project={
            "project_id": _PROJECT_ID,
            "name": "Repository source recovery",
            "description": "Retained source package and accepted lineage.",
        },
        vision_candidate={"statement": "Accepted Vision"},
        vision_accepted=True,
        goal_candidate={"statement": "Accepted Product Goal"},
        goal_accepted=True,
    )
    if accepted:
        fake.specification_source = {
            "specification_source_id": 31,
            "source_fingerprint": _fingerprint("a"),
            "repository_binding_id": _SOURCE_RECOVERY_BINDING_ID,
            "producer_capability": "to-spec",
            "preparation_capability": "grill-with-docs",
            "source": {"relative_path": "specs/accepted-source.md"},
            "context": {"state": "absent", "document": None},
            "adrs": [{"relative_path": "docs/adr/0001-accepted.md"}],
        }
        fake.specification = {
            "rendered_markdown": (
                "# Accepted Specification content\n\nKeep exact lineage."
            )
        }
        fake.specification_accepted = True
        fake.accepted_specification = {
            "spec_version_id": 71,
            "candidate": fake._specification_projection()["candidate"],
            "acceptance": {"decision": "accepted", "rationale": "Keep exact lineage."},
        }
        fake.accepted_source_identity = {
            "specification_source_id": 31,
            "source_fingerprint": _fingerprint("a"),
            "repository_binding_id": _SOURCE_RECOVERY_BINDING_ID,
        }
    return fake


def _assert_retained_source_fields(
    form: Locator,
    source_path: str,
    adr_paths: str,
) -> None:
    expect(form.locator('[name="source_path"]')).to_have_value(source_path)
    expect(form.locator('[name="adr_paths"]')).to_have_value(adr_paths)
    expect(form.locator('[name="preparation_capability"]')).to_have_value(
        "grill-with-docs"
    )


def test_stale_source_registration_recovers_with_retained_fields(  # noqa: PLR0915
    dashboard_harness: DashboardHarness,
    tmp_path: Path,
) -> None:
    """Require an explicit refresh, a fresh package check, and a manual retry."""
    fake = _source_recovery_fake(tmp_path / "registration-recovery")
    context, page = _open_project_page(dashboard_harness, fake)
    source_path = "  specs/retained-source.md  "
    adr_paths = " docs/adr/0001-first.md \n\ndocs/adr/0002-second.md "
    form = _check_specification_source(page, source_path, adr_paths)
    checked_fingerprint = form.get_attribute("data-preview-fingerprint")
    assert checked_fingerprint is not None
    assert fake.specification_source is None

    fake.observation_stale = True
    form.evaluate("form => form.requestSubmit()")
    panel = page.locator("#specification-panel")
    recovery = panel.locator('[data-repository-binding-recovery="registration"]')
    expect(recovery).to_be_visible()
    expect(recovery.locator("[data-repository-recovery-outcome]")).to_have_text(
        "Specification source registration failed. "
        "No source was registered by this attempt."
    )
    expect(recovery.locator("[data-repository-recovery-recorded]")).to_have_text(
        "Recorded working tree: Clean"
    )
    expect(recovery.locator("[data-repository-recovery-observed]")).to_have_text(
        "At the failed check: Dirty"
    )
    expect(recovery.locator("[data-repository-recovery-cause]")).to_have_text(
        "The working tree changed since the saved repository inspection."
    )
    _assert_retained_source_fields(form, source_path, adr_paths)
    assert fake.source_capture_count == 0
    assert fake.specification_source_registrations == []
    assert fake.specification_source is None
    assert fake.refresh_attempts == 0

    refresh = recovery.locator('[data-repository-recovery-action="refresh"]')
    expect(refresh).to_be_enabled()
    expect(refresh).not_to_have_attribute("data-repository-action", "refresh")
    refresh.click()
    expect(form.locator('[data-specification-source-status="true"]')).to_contain_text(
        "Repository binding refreshed. Check the selected package again"
    )
    _assert_retained_source_fields(form, source_path, adr_paths)
    assert fake._binding_id() == _REFRESHED_SOURCE_BINDING_ID
    assert fake.refresh_count == 1
    assert fake.source_capture_count == 0
    expected_package: JsonObject = {
        "source_path": "specs/retained-source.md",
        "preparation_capability": "grill-with-docs",
        "adr_paths": ["docs/adr/0001-first.md", "docs/adr/0002-second.md"],
    }
    assert fake.source_preview_requests == [expected_package]
    assert form.get_attribute("data-preview-key") is None
    assert form.get_attribute("data-preview-fingerprint") is None
    form.evaluate("form => form.requestSubmit()")
    expect(form.locator('[data-specification-source-status="true"]')).to_contain_text(
        "Check the selected package before registration"
    )
    assert len(fake.source_registration_attempts) == 1

    form.locator('[data-specification-source-preview="true"]').click()
    expect(form.locator('[data-specification-source-status="true"]')).to_contain_text(
        "Checked"
    )
    fresh_fingerprint = form.get_attribute("data-preview-fingerprint")
    assert fresh_fingerprint is not None
    assert fresh_fingerprint != checked_fingerprint
    assert fake.source_preview_requests == [expected_package, expected_package]
    assert fake.source_capture_count == 0
    form.evaluate("form => form.requestSubmit()")
    current = panel.locator('[data-current-specification-source="true"]')
    expect(current).to_be_visible()
    expect(current).to_contain_text("specs/retained-source.md")
    expect(current).to_contain_text("docs/adr/0002-second.md")
    expect(
        panel.locator('[data-direct-action="structure_specification"]')
    ).to_be_enabled()
    expect(
        panel.locator('[data-direct-action="structure_specification"]')
    ).to_contain_text("Structure Specification")
    assert fake.source_capture_count == 1
    assert len(fake.specification_source_registrations) == 1
    assert fake.specification_source is not None
    assert (
        fake.specification_source["repository_binding_id"]
        == _REFRESHED_SOURCE_BINDING_ID
    )
    assert fake.specification_source["source_fingerprint"] == fresh_fingerprint
    assert [
        headers["x-agileforge-expected-source"]
        for headers in fake.source_registration_headers
    ] == [checked_fingerprint, fresh_fingerprint]
    expect(panel.locator("[data-repository-binding-recovery]")).to_have_count(0)
    assert fake.api_errors == []
    context.close()


@pytest.mark.parametrize("refresh_failure_status", [_HTTP_CONFLICT, 500])
def test_source_binding_refresh_failure_keeps_registration_selection(
    dashboard_harness: DashboardHarness,
    tmp_path: Path,
    refresh_failure_status: int,
) -> None:
    """A failed explicit refresh retains the draft and its visible recovery."""
    fake = _source_recovery_fake(tmp_path / "refresh-failure")
    context, page = _open_project_page(dashboard_harness, fake)
    source_path = "  specs/keep-selection.md  "
    adr_paths = "docs/adr/0001-keep.md\n docs/adr/0002-keep.md "
    form = _check_specification_source(page, source_path, adr_paths)
    fake.observation_stale = True
    form.evaluate("form => form.requestSubmit()")
    panel = page.locator("#specification-panel")
    expect(form).to_have_count(1)
    recovery = panel.locator("[data-repository-binding-recovery]")
    expect(recovery).to_have_count(1)
    expect(recovery).to_have_attribute(
        "data-repository-binding-recovery", "registration"
    )
    expect(recovery).to_be_visible()
    fake.refresh_failure_status = refresh_failure_status
    recovery.locator('[data-repository-recovery-action="refresh"]').click()
    feedback = recovery.locator("[data-repository-recovery-feedback]")
    expect(feedback).to_have_count(1)
    expect(feedback).to_have_text(
        "Repository binding refresh failed. Your entered fields are retained. "
        "Try refreshing again."
    )
    expect(feedback).to_have_attribute("role", "alert")
    expect(recovery).not_to_contain_text("Private fixture inspection diagnostic.")
    expect(
        recovery.locator('[data-repository-recovery-action="refresh"]')
    ).to_be_enabled()
    _assert_retained_source_fields(form, source_path, adr_paths)
    assert form.get_attribute("data-preview-fingerprint") is None
    assert fake._binding_id() == _SOURCE_RECOVERY_BINDING_ID
    assert fake.refresh_attempts == 1
    assert fake.refresh_count == 0
    assert fake.source_capture_count == 0
    assert fake.specification_source_registrations == []

    page.locator("#refresh-project").click()
    expect(recovery).to_have_attribute("data-repository-binding-recovery", "locked")
    expect(recovery.locator("[data-repository-recovery-outcome]")).to_have_text(
        "Specification source registration is locked because "
        "the repository observation is stale."
    )
    expect(form.locator('[data-specification-source-preview="true"]')).to_be_disabled()
    expect(form.locator('button[type="submit"]')).to_be_disabled()
    expect(recovery).to_be_visible()
    expect(feedback).to_have_text(
        "Repository binding refresh failed. Your entered fields are retained. "
        "Try refreshing again."
    )
    _assert_retained_source_fields(form, source_path, adr_paths)
    form.locator('[data-specification-source-preview="true"]').evaluate(
        "button => button.dispatchEvent(new MouseEvent('click', { bubbles: true }))"
    )
    form.evaluate("form => form.requestSubmit()")
    assert len(fake.source_preview_requests) == 1
    assert len(fake.source_registration_attempts) == 1
    assert fake.refresh_attempts == 1
    assert fake.refresh_count == 0
    assert fake.source_capture_count == 0
    assert fake.specification_source_registrations == []
    assert fake.api_errors == []
    context.close()


def test_rebound_accepted_specification_exposes_locked_source_recovery(  # noqa: PLR0915
    dashboard_harness: DashboardHarness,
    tmp_path: Path,
) -> None:
    """Keep accepted context visible and expose reconciled inline refresh success."""
    fake = _source_recovery_fake(tmp_path / "accepted-rebinding", accepted=True)
    accepted_snapshot = json.dumps(fake.accepted_specification, sort_keys=True)
    source_snapshot = json.dumps(fake.specification_source, sort_keys=True)
    context, page = _open_project_page(dashboard_harness, fake)
    _select_workspace_stage(page, 1)
    repository_card = page.locator("#repository-panel")
    expect(repository_card.get_by_text("Clean", exact=True)).to_be_visible()
    expect(
        repository_card.get_by_text("Recorded working tree", exact=True)
    ).to_be_visible()
    repository_card.locator('[data-repository-action="refresh"]').click()
    _select_workspace_stage(page, 4)
    expect(page.locator("#nav-specification-badge")).to_have_text("Source not current")
    assert fake.refresh_count == 1
    assert fake._binding_id() == _REFRESHED_SOURCE_BINDING_ID
    fake.observation_stale = True
    page.locator("#refresh-project").click()
    _select_workspace_stage(page, 4)

    panel = page.locator("#specification-panel")
    accepted = panel.locator('[data-accepted-specification-context="true"]')
    expect(accepted).to_have_count(1)
    expect(accepted).to_be_visible()
    expect(accepted.get_by_text("Accepted Specification", exact=True)).to_be_visible()
    expect(accepted.locator("pre")).to_have_text(
        "# Accepted Specification content\n\nKeep exact lineage."
    )
    expect(accepted).to_contain_text(
        "Its source was registered under an earlier repository binding "
        "and is not the current source for this binding."
    )
    expect(accepted).to_have_attribute("data-specification-source-id", "31")
    expect(accepted).to_have_attribute("data-source-fingerprint", _fingerprint("a"))
    expect(accepted).to_have_attribute("data-repository-binding-id", "61")
    expect(accepted).to_have_attribute("data-active-repository-binding-id", "62")
    expect(accepted.locator("[data-review-decision]")).to_have_count(0)
    expect(page.locator("#nav-specification-badge")).to_have_text("Source not current")

    revision = panel.locator('[data-specification-revision-registration="true"]')
    expect(revision).to_have_count(1)
    expect(revision).to_be_visible()
    expect(revision).not_to_have_attribute("open", "")
    form = revision.locator('form[data-specification-source-form="true"]')
    expect(form).to_have_count(1)
    expect(form).not_to_be_visible()
    for field_name in ("source_path", "adr_paths", "preparation_capability"):
        control = form.locator(f'[name="{field_name}"]')
        expect(control).to_have_count(1)
        expect(control).to_be_disabled()
    preview = form.locator('[data-specification-source-preview="true"]')
    expect(preview).to_be_disabled()
    expect(form.locator('button[type="submit"]')).to_be_disabled()
    recovery = panel.locator('[data-repository-binding-recovery="locked"]')
    expect(recovery).to_be_visible()
    expect(recovery.locator("[data-repository-recovery-outcome]")).to_have_text(
        "Specification source registration is locked because "
        "the repository observation is stale."
    )
    expect(recovery).to_have_attribute("data-recorded-binding-id", "62")
    refresh = recovery.locator('[data-repository-recovery-action="refresh"]')
    expect(refresh).to_have_count(1)
    expect(refresh).to_be_enabled()
    expect(revision.locator("[data-repository-binding-recovery]")).to_have_count(0)
    expect(panel.locator('[data-current-specification-source="true"]')).to_have_count(0)
    preview.evaluate(
        "button => button.dispatchEvent(new MouseEvent('click', { bubbles: true }))"
    )
    form.evaluate("form => form.requestSubmit()")
    assert fake.source_preview_requests == []
    assert fake.source_registration_attempts == []
    assert fake.source_capture_count == 0

    expected_refresh_count: int = 2
    refresh.click()
    expect(revision).to_have_attribute("open", "")
    expect(form).to_be_visible()
    confirmation = form.locator('[data-specification-source-status="true"]')
    expect(confirmation).to_have_count(1)
    expect(confirmation).to_have_attribute("role", "status")
    expect(confirmation).to_be_visible()
    expect(confirmation).to_contain_text(
        "Repository binding refreshed. Check the selected package again"
    )
    expect(panel.locator("[data-repository-binding-recovery]")).to_have_count(0)
    expect(accepted).to_be_visible()
    expect(accepted).to_have_attribute("data-specification-source-id", "31")
    expect(accepted).to_have_attribute("data-source-fingerprint", _fingerprint("a"))
    expect(accepted).to_have_attribute("data-repository-binding-id", "61")
    expect(accepted).to_have_attribute("data-active-repository-binding-id", "63")
    assert fake.refresh_count == expected_refresh_count
    assert fake._binding_id() == _REFRESHED_SOURCE_BINDING_ID + 1
    assert fake.source_preview_requests == []
    assert fake.source_registration_attempts == []
    assert fake.source_capture_count == 0
    assert json.dumps(fake.accepted_specification, sort_keys=True) == accepted_snapshot
    assert json.dumps(fake.specification_source, sort_keys=True) == source_snapshot
    projection = fake._specification_projection()
    assert projection["source"] is None
    assert projection["candidate"] is None
    assert projection["review"] is None
    assert fake.api_errors == []
    context.close()


def test_desktop_human_single_lifecycle(
    dashboard_harness: DashboardHarness,
    tmp_path: Path,
) -> None:
    """Complete the human definition lifecycle at 1440 by 900."""
    repository_path = tmp_path / "desktop-repository"
    repository = _repository_fixture(repository_path, dirty=False)
    fake = FakeLifecycle(repositories={str(repository_path): repository})
    context = dashboard_harness.browser.new_context(viewport=_DESKTOP_VIEWPORT)
    context.route("**/api/**", fake.handle)
    page = context.new_page()
    page.goto(dashboard_harness.url, wait_until="networkidle")
    _assert_create_modal_keyboard_contract(page)

    _create_project(
        page,
        name="Lifecycle Pilot",
        description="One durable product definition lifecycle.",
        repository_path=None,
    )
    _complete_vision_and_goal(
        page,
        fake,
        replace_vision_during_review=True,
    )
    _record_and_review_definition(page)
    _attach_and_refresh_repository(page, fake, repository_path)

    _assert_human_only_surface(page)
    _assert_no_horizontal_overflow(page)
    _select_workspace_stage(page, 5)
    page.locator("#delivery-panel").scroll_into_view_if_needed()
    _assert_no_control_overlap(page)
    screenshot = tmp_path / "desktop-1440x900.png"
    page.screenshot(path=screenshot, full_page=False, animations="disabled")
    _assert_screenshot_size(screenshot, _DESKTOP_VIEWPORT)
    assert fake.api_errors == []
    context.close()


def test_mobile_dirty_repository_wraps_without_overflow(
    dashboard_harness: DashboardHarness,
    tmp_path: Path,
) -> None:
    """Verify dirty repository provenance at 390 by 844."""
    repository_path = tmp_path / "mobile-repository-with-a-long-local-name"
    repository = _repository_fixture(repository_path, dirty=True)
    fake = FakeLifecycle(repositories={str(repository_path): repository})
    context = dashboard_harness.browser.new_context(viewport=_MOBILE_VIEWPORT)
    context.route("**/api/**", fake.handle)
    page = context.new_page()
    page.goto(dashboard_harness.url, wait_until="networkidle")

    _create_project(
        page,
        name="Mobile Lifecycle",
        description="Narrow viewport repository verification.",
        repository_path=str(repository_path),
    )
    expect(page.get_by_role("button", name="Generate Vision draft")).to_be_visible()
    _select_workspace_stage(page, 1)
    repository_card = page.locator("#repository-panel")
    expect(repository_card.get_by_text("Dirty", exact=True)).to_be_visible()
    warning = page.get_by_text(
        "Working tree has uncommitted changes in a deliberately long nested "
        "source path that must wrap on narrow screens."
    )
    expect(warning).to_be_visible()
    expect(
        page.locator("#repository-panel").get_by_text(str(repository_path))
    ).to_be_visible()
    stage_before_refresh = page.locator("#lifecycle-stage-strip").inner_text()
    repository_card.locator('[data-repository-action="refresh"]').click()
    page.wait_for_timeout(_UI_SETTLE_MS)
    assert fake.refresh_count == 1
    assert page.locator("#lifecycle-stage-strip").inner_text() == stage_before_refresh

    _assert_human_only_surface(page)
    _assert_no_horizontal_overflow(page)
    page.locator("#repository-panel").scroll_into_view_if_needed()
    _assert_no_control_overlap(page)
    screenshot = tmp_path / "mobile-390x844.png"
    page.screenshot(path=screenshot, full_page=False, animations="disabled")
    _assert_screenshot_size(screenshot, _MOBILE_VIEWPORT)
    assert fake.api_errors == []
    context.close()


_PROJECT_HTML = Path("frontend/project.html")
_PROJECT_JS = Path("frontend/project.js")


def test_single_project_dashboard_uses_direct_specification_lifecycle() -> None:
    """Keep the direct human lifecycle stages in their visible order."""
    source = _PROJECT_JS.read_text(encoding="utf-8")

    expected = (
        "Vision",
        "Product Goal",
        "Specification",
        "Backlog",
        "Roadmap",
        "Stories",
        "Sprint",
        "Execution",
        "Review",
    )
    positions = [source.index(f"'{stage}'") for stage in expected]
    assert positions == sorted(positions)


def test_single_project_dashboard_loads_every_exact_planning_review() -> None:
    """Load every planning review slot through the Project dashboard bundle."""
    source = _PROJECT_JS.read_text(encoding="utf-8")
    request_dashboard_start = source.index("async function requestDashboard")
    load_dashboard_start = source.index("async function loadDashboard")
    request_dashboard = source[request_dashboard_start:load_dashboard_start]
    slot_names_start = request_dashboard.index("const names = [")
    slot_names_end = request_dashboard.index("];", slot_names_start)
    slot_names = request_dashboard[slot_names_start:slot_names_end]
    load_dashboard = source[load_dashboard_start:]

    assert "requestJson(`${base}/dashboard`, options)" in request_dashboard
    for slot in (
        "backlogReview",
        "roadmapReview",
        "storyReviews",
        "sprintPlanReview",
        "sprintStatusResponse",
    ):
        assert f"'{slot}'" in slot_names
    assert "await requestDashboard(base, options)" in load_dashboard


def test_review_evidence_is_rendered_before_decision_controls() -> None:
    """Keep human evidence before planning decision controls."""
    source = _PROJECT_JS.read_text(encoding="utf-8")
    function = source[source.index("function planningReviewCardMarkup") :]

    assert function.index("${content}") < function.index("data-planning-review=")
    assert "escapeWorkflowText" in function
    assert "planningReviewContentMarkup" in function
    assert "specificationEvidenceMarkup" in source
    assert "<pre" not in function
    assert "visiblePlanningReview" not in source


def test_dashboard_sends_machine_binding_outside_semantic_body(
    dashboard_harness: DashboardHarness,
) -> None:
    """Keep review guard values in headers instead of semantic JSON."""
    instance = "backlog_item:PBI-000001"
    fake = _delivery_ready_fake([_story_generation_action("backlog_item:PBI-000002")])
    fake.planning_review_overrides["/story/reviews"] = {
        "items": [_story_review(instance)]
    }
    context, page = _open_project_page(dashboard_harness, fake)
    try:
        page.locator(
            '[data-planning-review="story"][data-review-decision="feedback"]'
        ).click()
        rationale = "Clarify the acceptance criteria."
        page.locator("#human-action-rationale").fill(rationale)
        request_id = str(uuid4())
        page.evaluate("(id) => { crypto.randomUUID = () => id; }", request_id)
        with page.expect_request("**/api/projects/1/story/decide") as pending:
            page.locator("#human-action-submit").click()

        request = pending.value
        assert request.method == "POST"
        headers = request.headers
        assert headers["x-agileforge-expected-decision"] == f"decision-{instance}"
        assert headers["x-agileforge-expected-instance"] == instance
        assert request.post_data_json == {
            "idempotency_key": f"dashboard-{request_id}",
            "actor": "dashboard-ui",
            "decision": "feedback",
            "rationale": rationale,
        }
    finally:
        context.close()


def test_dashboard_live_surface_has_no_retired_stage_or_copy() -> None:
    """Keep removed lifecycle terminology out of the live dashboard surface."""
    source = _PROJECT_HTML.read_text(encoding="utf-8").casefold()

    assert "auth" + "ority" not in source
    assert "invar" + "iant" not in source


def _verify_backlog_lifecycle_flow(page: Page, fake: FakeLifecycle) -> None:
    _select_workspace_stage(page, 5)
    backlog_card = page.locator('[data-lifecycle-card="Backlog"]')
    expect(backlog_card).to_contain_text("Ready")
    expect(backlog_card).to_contain_text("Ready for your input.")

    generate_backlog_btn = page.locator('[data-direct-action="record_backlog_draft"]')
    expect(generate_backlog_btn).to_be_visible()
    expect(generate_backlog_btn).to_contain_text("Generate Backlog")

    fake.delivery_generation_failure = "Transient generator timeout."
    generate_backlog_btn.click()
    page.wait_for_timeout(_UI_SETTLE_MS)
    expect(page.locator("#project-error")).to_contain_text(
        "Transient generator timeout."
    )
    status_locator = page.locator('[data-delivery-action-status="true"]')
    expect(status_locator).to_be_visible()
    expect(status_locator).to_contain_text("Transient generator timeout.")
    expect(generate_backlog_btn).to_be_enabled()

    fake.delivery_generation_failure = None
    generate_backlog_btn.click()
    review_card = page.locator('[data-planning-review-card="backlog"]')
    expect(review_card).to_be_visible()
    expect(review_card).to_contain_text("Backlog review")
    expect(review_card).to_contain_text("Delivery generation workflow")

    page.locator(
        '[data-planning-review="backlog"][data-review-decision="accepted"]'
    ).click()
    expect(page.locator("#human-action-dialog")).to_be_visible()
    page.locator("#human-action-submit").click()
    expect(page.locator("#human-action-dialog")).not_to_be_visible()
    page.wait_for_timeout(_UI_SETTLE_MS)


def _verify_roadmap_lifecycle_flow(page: Page) -> None:
    _select_workspace_stage(page, 6)
    roadmap_card = page.locator('[data-lifecycle-card="Roadmap"]')
    expect(roadmap_card).to_contain_text("Ready")
    generate_roadmap_btn = page.locator('[data-direct-action="record_roadmap_draft"]')
    expect(generate_roadmap_btn).to_be_visible()
    expect(generate_roadmap_btn).to_contain_text("Generate Roadmap")

    generate_roadmap_btn.click()
    review_card = page.locator('[data-planning-review-card="roadmap"]')
    expect(review_card).to_be_visible()
    expect(review_card).to_contain_text("Roadmap review")

    page.locator(
        '[data-planning-review="roadmap"][data-review-decision="accepted"]'
    ).click()
    expect(page.locator("#human-action-dialog")).to_be_visible()
    page.locator("#human-action-submit").click()
    expect(page.locator("#human-action-dialog")).not_to_be_visible()
    page.wait_for_timeout(_UI_SETTLE_MS)


def _verify_story_lifecycle_flow(page: Page) -> None:
    _select_workspace_stage(page, 7)
    stories_card = page.locator('[data-lifecycle-card="Stories"]')
    expect(stories_card).to_contain_text("Ready")
    generate_story_btn = page.locator('[data-direct-action="record_story_draft"]')
    expect(generate_story_btn).to_be_visible()
    expect(generate_story_btn).to_contain_text("Generate Stories")

    generate_story_btn.click()
    expect(page.locator("#human-action-dialog")).to_be_visible()
    page.locator("#human-action-submit").click()
    expect(page.locator("#human-action-dialog")).not_to_be_visible()
    page.wait_for_timeout(_UI_SETTLE_MS)

    review_card = page.locator('[data-planning-review-card="story"]')
    expect(review_card).to_be_visible()
    expect(review_card).to_contain_text("Story review")

    page.locator(
        '[data-planning-review="story"][data-review-decision="accepted"]'
    ).click()
    expect(page.locator("#human-action-dialog")).to_be_visible()
    page.locator("#human-action-submit").click()
    expect(page.locator("#human-action-dialog")).not_to_be_visible()
    page.wait_for_timeout(_UI_SETTLE_MS)


def _verify_sprint_lifecycle_flow(page: Page, fake: FakeLifecycle) -> None:
    _select_workspace_stage(page, 8)
    sprint_card = page.locator('[data-lifecycle-card="Sprint"]')
    expect(sprint_card).to_contain_text("Ready")
    sprint_form = page.locator('[data-delivery-generation-form="record_sprint_plan"]')
    team_name = sprint_form.locator('[name="team_name"]')
    expect(team_name).to_be_visible()
    expect(team_name).not_to_have_attribute("required", "")
    expect(sprint_form.get_by_text("Sprint owner", exact=True)).to_be_visible()
    expect(sprint_form.get_by_text("Solo operator for Exact Project")).to_be_visible()
    expect(sprint_form).not_to_contain_text("agileforge:sprint-owner:")
    expect(sprint_form).to_contain_text(
        "Generate the Sprint plan from the selected Sprint candidates."
    )
    generate_sprint_btn = sprint_form.locator('button[type="submit"]')
    expect(generate_sprint_btn).to_be_visible()
    expect(generate_sprint_btn).to_contain_text("Generate Sprint plan")

    generate_sprint_btn.click()
    review_card = page.locator('[data-planning-review-card="sprint"]')
    expect(review_card).to_be_visible()
    expect(review_card).to_contain_text("Sprint plan review")
    expect(review_card).to_contain_text("Sprint owner")
    expect(review_card).to_contain_text("Solo project")
    expect(review_card).to_contain_text("Solo operator for Exact Project")
    expect(review_card).not_to_contain_text("agileforge:sprint-owner:")
    assert "team_name" not in fake.delivery_requests[-1][1]


def test_issue_212_delivery_generation_lifecycle_flow(
    dashboard_harness: DashboardHarness,
    tmp_path: Path,
) -> None:
    """Verify delivery generation flow from Backlog through Sprint plan."""
    repository_path = tmp_path / "delivery-repository"
    repository = _repository_fixture(repository_path, dirty=False)
    fake = FakeLifecycle(repositories={str(repository_path): repository})
    context = dashboard_harness.browser.new_context(viewport=_DESKTOP_VIEWPORT)
    context.route("**/api/**", fake.handle)
    page = context.new_page()
    page.goto(dashboard_harness.url, wait_until="networkidle")

    _create_project(
        page,
        name="Delivery Lifecycle Pilot",
        description="One product definition and delivery generation lifecycle.",
        repository_path=None,
    )
    _complete_vision_and_goal(
        page,
        fake,
        replace_vision_during_review=False,
    )
    _record_and_review_definition(page)

    _verify_backlog_lifecycle_flow(page, fake)
    _verify_roadmap_lifecycle_flow(page)
    _verify_story_lifecycle_flow(page)

    _seed_progressive_stories(fake, 101, 102)
    fake.position_override = _delivery_position(
        [
            {
                "node_id": "planning.story_dependencies",
                "instance_key": None,
                "request_kind": "apply_story_dependencies",
                "endpoint": "story/dependencies/apply",
                "transport": "semantic",
            },
            _sprint_generation_action(),
        ]
    )
    page.locator("#refresh-project").click()
    page.wait_for_timeout(_UI_SETTLE_MS)
    page.locator(
        '[data-story-selection-id="101"][data-story-selection-intent="select"]'
    ).click()
    page.wait_for_timeout(_UI_SETTLE_MS)
    page.locator('[data-apply-dependencies="true"]').click()
    page.wait_for_timeout(_UI_SETTLE_MS)
    _verify_sprint_lifecycle_flow(page, fake)

    context.close()


def test_issue_227_accepted_sprint_survives_reload_and_starts_exactly_once(
    dashboard_harness: DashboardHarness,
) -> None:
    """Keep one accepted Sprint visible through reload, start, and Active follow-up."""
    fake = SprintContinuityLifecycle(repositories={})
    context, page = _open_project_page(dashboard_harness, fake)

    sprint_section = page.locator('[data-sprint-status="planned"]')
    expect(sprint_section).to_be_visible()
    expect(sprint_section).to_contain_text("Sprint #31 is planned")
    expect(sprint_section).to_contain_text("Deliver accepted Sprint continuity.")
    expect(sprint_section).to_contain_text("Solo operator for Exact Project")
    expect(sprint_section).to_contain_text("US-0101")
    expect(page.locator('[data-lifecycle-card="Sprint"]')).to_contain_text(
        "Ready to start"
    )
    expect(page.locator('[data-planning-review-card="sprint"]')).to_have_count(0)
    evidence = sprint_section.locator('[data-sprint-plan-evidence="true"]')
    assert evidence.get_attribute("open") is None
    expect(sprint_section.locator('[data-sprint-correction="true"]')).to_be_visible()

    page.reload(wait_until="networkidle")
    expect(page.locator('[data-sprint-status="planned"]')).to_contain_text(
        "Sprint #31 is planned"
    )
    second_page = context.new_page()
    second_page.goto(
        f"{dashboard_harness.url}/project.html?id={_PROJECT_ID}",
        wait_until="networkidle",
    )
    expect(second_page.locator('[data-sprint-status="planned"]')).to_contain_text(
        "Sprint #31 is planned"
    )
    second_page.close()

    page.evaluate(
        """() => {
            const originalFetch = window.fetch.bind(window);
            window.releaseIssue227Start = null;
            window.fetch = (input, init = {}) => {
                const url = String(input);
                if (url.endsWith('/sprint/start') && init.method === 'POST') {
                    return new Promise((_resolve, reject) => {
                        window.releaseIssue227Start = () => {
                            window.releaseIssue227Start = null;
                            originalFetch(input, init).then(
                                () => reject(new TypeError('Synthetic lost response')),
                                reject,
                            );
                        };
                    });
                }
                return originalFetch(input, init);
            };
        }"""
    )
    start_button = page.locator('[data-direct-action="start_sprint"]')
    start_button.click()
    dialog = page.locator("#human-action-dialog")
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("Start Sprint #31")
    expect(dialog).to_contain_text("exact accepted Sprint plan")
    page.locator("#human-action-submit").click()
    expect(start_button).to_be_disabled()
    expect(start_button).to_contain_text("Starting Sprint...")
    assert len(fake.start_requests) == 0

    page.evaluate("window.releaseIssue227Start()")
    expect(dialog).not_to_be_visible()
    active = page.locator('[data-sprint-status="active"]')
    expect(active).to_be_visible()
    expect(active).to_contain_text("Sprint #31 is active")
    expect(active).to_contain_text("Deliver accepted Sprint continuity.")
    expect(page.locator("#workspace-stage-8")).to_contain_text("Viewing")
    expect(page.locator('[data-direct-action="start_sprint"]')).to_have_count(0)

    _assert_issue_227_task_board(page)
    assert len(fake.start_requests) == 1
    assert fake.api_errors == []

    context.close()


def _assert_issue_227_task_board(page: Page) -> None:
    """Inspect the exact ready Task without leaving execution in the plan panel."""
    page.get_by_role("button", name="Inspect Sprint board", exact=True).click()
    board = page.locator('[data-workspace-task-board="true"]')
    expect(board).to_be_visible()
    expect(board).to_contain_text("0/1 Done")
    task = board.locator(".workspace-task-row").filter(has_text="Task #71")
    expect(task).to_have_count(1)
    expect(task).to_contain_text("Render the accepted Sprint and next Task.")
    expect(task).to_contain_text("To Do")
    expect(task).to_contain_text("Ready")


class CompactTaskLifecycle(SprintContinuityLifecycle):
    """Read three long Task tickets through the real board and detail controller."""

    @staticmethod
    def task_rows() -> list[JsonObject]:
        """Keep long instructions for two completed Tasks and one ready Task."""
        ready_task_id = 71
        descriptions = [
            "Implement an authorized protected-resource delivery boundary.",
            "Migrate supported job and review payloads and export delivery.",
            "Verify the assembled application and produce operator guidance.",
        ]
        return [
            {
                "task_id": task_id,
                "sprint_id": 31,
                "story_id": 101,
                "instance_key": f"task:{task_id}",
                "description": " ".join(
                    [description]
                    + [
                        "Authorize the current principal before opening protected "
                        "bytes, validate integrity, and record durable access evidence."
                    ]
                    * 8
                    + [f"Retain the complete final requirement for Task {task_id}."]
                ),
                "status": "To Do" if task_id == ready_task_id else "Done",
                "dependencies_satisfied": True,
                "fact_fingerprint": _fingerprint("e"),
                "metadata_json": json.dumps(
                    {"checklist_items": ["Verify protected access and audit evidence."]}
                ),
            }
            for task_id, description in zip(range(69, 72), descriptions, strict=True)
        ]

    def _sprint_status_response(self) -> tuple[int, JsonObject]:
        status, envelope = super()._sprint_status_response()
        data = cast("JsonObject", envelope["data"])
        data["tasks"] = cast("list[JsonValue]", self.task_rows())
        plan = cast("JsonObject", data["accepted_plan"])
        plan["task_count"] = 3
        story = cast("JsonObject", cast("list[JsonValue]", plan["selected_stories"])[0])
        story["task_count"] = 3
        return status, envelope

    def _read(self, suffix: str) -> JsonObject:
        if suffix == "/sprints":
            return {
                "project_id": _PROJECT_ID,
                "sprints": [
                    {"sprint_id": 31, "status": "active"},
                    {"sprint_id": 30, "status": "completed"},
                ],
                "execution_attempts": [],
            }
        match = re.fullmatch(r"/sprints/31/tasks/(69|70|71)(/execution)?", suffix)
        if not match:
            return super()._read(suffix)
        task = self.task_rows()[int(match[1]) - 69]
        data: JsonObject = {
            "project_id": _PROJECT_ID,
            "task": task,
            "completion": None,
            "current_retry": None,
            "effective_status": "active",
            "original_task": dict(task),
            "original_completion": None,
        }
        if match[2]:
            data.update({"items": [], "count": 0})
        return data


@dataclass
class CompletionRepositoryLifecycle(CompactTaskLifecycle):
    """Refuse dirty full acceptance until the human explicitly acknowledges it."""

    completion_requests: list[JsonObject] = field(default_factory=list)
    completion_headers: list[dict[str, str]] = field(default_factory=list)
    recorded_completion: JsonObject | None = None

    def _sprint_status_response(self) -> tuple[int, JsonObject]:
        """Keep the same selected Task after its completion becomes immutable."""
        status, envelope = super()._sprint_status_response()
        if self.recorded_completion is not None:
            data = cast("JsonObject", envelope["data"])
            rows = cast("list[JsonObject]", data["tasks"])
            rows[-1]["status"] = "Done"
        return status, envelope

    def _position_projection(self) -> JsonObject:
        position = super()._position_projection()
        if self.recorded_completion is not None:
            position["decisions"] = []
            position["_actions"] = []
        return position

    def _read(self, suffix: str) -> JsonObject:
        data = super()._read(suffix)
        match = re.fullmatch(r"/sprints/31/tasks/(69|70|71)(/execution)?", suffix)
        if match is not None:
            completion: JsonObject | None = None
            if match[1] == "71":
                completion = self.recorded_completion
                if completion is not None:
                    cast("JsonObject", data["task"])["status"] = "Done"
                    cast("JsonObject", data["original_task"])["status"] = "Done"
            elif match[1] == "69":
                completion = {
                    "acceptance_result": "fully_met",
                    "checklist_result": {"verification": "passed"},
                    "repository_evidence": None,
                    "revision_recording": "not_recorded",
                    "repository_warnings": [],
                    "repository_warning_messages": [],
                }
            data["completion"] = completion
            data["original_completion"] = completion
        return data

    def _mutate(
        self,
        suffix: str,
        body: JsonObject,
        headers: dict[str, str],
    ) -> tuple[int, JsonObject]:
        if suffix != "/sprint/task/complete":
            return super()._mutate(suffix, body, headers)
        acknowledged, worktree_path = self._task_completion_semantics(body)
        assert "uncommitted" in body
        assert body["instance_key"] == "task:71"
        assert headers.get("x-agileforge-expected-decision") == _fingerprint("d")
        assert headers.get("x-agileforge-expected-instance") == "task:71"
        self.completion_requests.append(dict(body))
        self.completion_headers.append(
            {
                name: headers[name]
                for name in (
                    "x-agileforge-expected-decision",
                    "x-agileforge-expected-instance",
                )
            }
        )
        if not acknowledged and body["acceptance_result"] == "fully_met":
            return _HTTP_CONFLICT, {
                "detail": {
                    "errors": [
                        {
                            "code": "WORKFLOW_FACT_CONFLICT",
                            "message": (
                                "UNCOMMITTED_WORKTREE: uncommitted work requires "
                                "uncommitted=true or CLI --uncommitted. "
                                "A changed request requires a new idempotency key."
                            ),
                        }
                    ]
                }
            }
        self.recorded_completion = {
            "acceptance_result": body["acceptance_result"],
            "outcome_summary": body["outcome_summary"],
            "artifact_refs": body["artifact_refs"],
            "checklist_result": body["checklist_result"],
            "repository_evidence": {
                "version": "agileforge.task-repository-evidence.v1",
                "state": "captured",
                "repository_binding_id": 17,
                "repository_binding_fingerprint": _fingerprint("b"),
                "worktree_path": worktree_path or "/fake/selected/worktree",
                "common_git_dir": "/fake/repository/.git",
                "head_sha": "abcdef0123456789abcdef0123456789abcdef0123",
                "branch_name": "delivery/evidence",
                "detached_head": False,
                "dirty": True,
                "dirty_path_count": 1,
                "dirty_paths": ["changed.txt"],
                "dirty_paths_truncated": False,
                "probed_path_matches_binding": False,
                "other_worktrees_present": False,
                "status_fingerprint": _fingerprint("c"),
                "probe_version": "agileforge.repository-probe.v1",
                "inspected_at": "2026-10-07T12:00:00Z",
                "uncommitted_acknowledged": acknowledged,
            },
            "revision_recording": "recorded",
            "repository_warnings": ["UNCOMMITTED_WORKTREE"],
            "repository_warning_messages": [
                "Uncommitted changes were present in the selected worktree."
            ],
        }
        return _HTTP_OK, self._mutation_result()


def _open_task_completion_form(page: Page) -> tuple[Locator, Locator]:
    """Open the selected inspector and verify default semantic controls."""
    _select_workspace_stage(page, 9)
    page.locator("#workspace-task-row-71").click()
    detail = page.locator('[data-workspace-task-detail="71"]')
    detail.get_by_role("tab", name="Checks", exact=True).click()
    expect(
        detail.get_by_role("tabpanel").get_by_text(
            "No persisted completion result.", exact=True
        )
    ).to_be_visible()
    disclosure = page.locator('[data-workspace-task-completion-disclosure="71"]')
    disclosure.get_by_text("Record completion for Task #71", exact=True).click()
    form = disclosure.locator('[data-workspace-task-completion="true"]')
    acknowledgement = form.get_by_role(
        "checkbox",
        name=("I acknowledge uncommitted changes or unavailable repository evidence."),
        exact=True,
    )
    expect(acknowledgement).to_have_count(1)
    expect(acknowledgement).not_to_be_checked()
    worktree = form.locator("#workspace-task-worktree-path")
    expect(worktree).to_have_attribute("type", "text")
    expect(worktree).to_have_value("")
    _assert_human_only_surface(page)
    return form, acknowledgement


def _assert_completion_repository_checks(page: Page, tmp_path: Path) -> None:
    """Scope recorded and legacy evidence to the selected visible Checks panel."""
    detail = page.locator('[data-workspace-task-detail="71"]')
    detail.get_by_role("tab", name="Checks", exact=True).click()
    panel = detail.get_by_role("tabpanel")
    expect(panel.get_by_text("Repository at completion", exact=True)).to_be_visible()
    expect(panel.get_by_text("Acknowledgement: Yes", exact=True)).to_be_visible()
    expect(panel.get_by_text("Dirty: Yes", exact=True)).to_be_visible()
    expect(panel).to_contain_text("abcdef0123456789abcdef0123456789abcdef0123")
    expect(panel).to_contain_text("/fake/selected/worktree")
    expect(panel.get_by_text("Acceptance: fully_met", exact=True)).to_be_visible()
    page.get_by_role("button", name="All Tasks", exact=True).click()
    page.locator("#workspace-task-row-69").click()
    legacy = page.locator('[data-workspace-task-detail="69"]')
    legacy.get_by_role("tab", name="Checks", exact=True).click()
    expect(
        legacy.get_by_role("tabpanel").get_by_text("Revision not recorded", exact=True)
    ).to_be_visible()
    expect(legacy.get_by_role("tabpanel")).not_to_contain_text("Dirty: No")
    _assert_human_only_surface(page)
    page.screenshot(
        path=str(tmp_path / "completion-repository-evidence.png"), full_page=True
    )


def test_task_completion_dirty_refusal_requires_explicit_acknowledgement(
    dashboard_harness: DashboardHarness,
    tmp_path: Path,
) -> None:
    """Retain semantic evidence and identity until a manually acknowledged POST."""
    fake = CompletionRepositoryLifecycle(repositories={}, sprint_active=True)
    context, page = _open_project_page(dashboard_harness, fake)
    try:
        expected_posts = 2
        selected = page.locator("#workspace-task-row-71")
        form, acknowledgement = _open_task_completion_form(page)
        worktree = form.locator("#workspace-task-worktree-path")
        evidence_fields = {
            "Outcome summary": "Completed the selected Task with retained dirty work.",
            "Artifact references (one per line)": (
                "artifact://task/71\nartifact://task/71/check"
            ),
            "Checklist evidence (criterion: result, one per line)": (
                "Verify protected access and audit evidence.: passed"
            ),
        }
        exact_path = " /fake/selected/worktree "
        for label, value in evidence_fields.items():
            form.get_by_label(label, exact=True).fill(value)
        form.get_by_label("Acceptance result", exact=True).select_option("fully_met")
        worktree.fill(exact_path)
        submit = form.get_by_role("button", name="Record Task completion", exact=True)
        submit.click()
        status = form.locator("[data-workspace-task-completion-status]")
        expect(status).to_contain_text(
            "A changed request requires a new idempotency key."
        )
        expect(submit).to_be_enabled()
        assert len(fake.completion_requests) == 1
        assert fake.completion_requests[0]["uncommitted"] is False
        assert fake.recorded_completion is None
        expect(acknowledgement).not_to_be_checked()
        expect(selected).to_have_attribute("aria-pressed", "true")
        expect(form).to_have_attribute("data-workspace-action-instance", "task:71")
        for label, value in evidence_fields.items():
            expect(form.get_by_label(label, exact=True)).to_have_value(value)
        expect(form.get_by_label("Acceptance result", exact=True)).to_have_value(
            "fully_met"
        )
        expect(worktree).to_have_value(exact_path)
        acknowledgement.check()
        submit.click()
        expect(page.locator("#refresh-project")).to_be_enabled()
        _assert_completion_repository_checks(page, tmp_path)
        assert len(fake.completion_requests) == expected_posts
        first, second = fake.completion_requests
        assert second["uncommitted"] is True
        assert first["worktree_path"] == second["worktree_path"] == exact_path
        assert first["idempotency_key"] != second["idempotency_key"]
        assert {
            **second,
            "uncommitted": False,
            "idempotency_key": first["idempotency_key"],
        } == first
        assert fake.completion_headers[0] == fake.completion_headers[1]
        assert fake.api_errors == []
    finally:
        context.close()


@pytest.mark.parametrize("viewport", [_DESKTOP_VIEWPORT, _MOBILE_VIEWPORT])
def test_long_task_queue_stays_compact_and_readable(
    dashboard_harness: DashboardHarness,
    tmp_path: Path,
    viewport: ViewportSize,
) -> None:
    """Long instructions must not consume the queue or introduce nested scrolling."""
    max_row_height = 120
    max_row_characters = 280
    fake = CompactTaskLifecycle(repositories={}, sprint_active=True)
    context, page = _open_project_page(dashboard_harness, fake)
    try:
        page.set_viewport_size(viewport)
        _select_workspace_stage(page, 9)
        board = page.locator('[data-workspace-task-board="true"]')
        expect(board).to_contain_text("2/3 Done")
        rows = board.locator(".workspace-task-row")
        expect(rows).to_have_count(3)
        for row in rows.all():
            box = row.bounding_box()
            assert box is not None
            assert box["height"] <= max_row_height
            assert len(row.inner_text()) < max_row_characters
        for task_id in (69, 70):
            row = rows.filter(has=page.locator(f"#workspace-task-row-{task_id}"))
            expect(row.get_by_text("Done", exact=True)).to_have_count(1)
        expect(board.get_by_text("Develop & verify", exact=True)).to_have_count(0)
        confirmed = board.locator("time")
        timestamp = confirmed.get_attribute("datetime")
        assert timestamp is not None
        expect(confirmed).to_have_attribute("title", timestamp)
        expect(confirmed).not_to_contain_text(timestamp)
        assert (
            board.evaluate("""element => [...element.querySelectorAll('*')]
            .filter(node => ['auto', 'scroll'].includes(
                getComputedStyle(node).overflowY)
                && node.scrollHeight > node.clientHeight).length""")
            == 0
        )
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        board.scroll_into_view_if_needed()
        expect(rows.first).to_be_in_viewport(ratio=1)
        expect(rows.last).to_be_in_viewport(ratio=1)
        page.screenshot(path=str(tmp_path / "compact-task-queue.png"), full_page=True)
        assert fake.delivery_requests == []
        assert fake.api_errors == []
    finally:
        context.close()


def test_compact_task_selection_preserves_full_details_tabs_and_refresh(
    dashboard_harness: DashboardHarness,
    tmp_path: Path,
) -> None:
    """Compact previews still open exact instructions and retain the selected work."""
    fake = CompactTaskLifecycle(repositories={}, sprint_active=True)
    context, page = _open_project_page(dashboard_harness, fake)
    try:
        _select_workspace_stage(page, 9)
        selected = page.locator("#workspace-task-row-71")
        selected.focus()
        expect(selected).to_be_focused()
        selected.press("Enter")
        expect(selected).to_have_attribute("aria-pressed", "true")
        detail = page.locator('[data-workspace-task-detail="71"]')
        description = cast("str", fake.task_rows()[2]["description"])
        expect(detail.get_by_text(description, exact=True)).to_be_visible()
        detail.get_by_role("tab", name="Checks", exact=True).click()
        expect(detail).to_contain_text("Verify protected access and audit evidence.")
        page.locator("#refresh-project").click()
        expect(page.locator("#refresh-project")).to_be_enabled()
        expect(selected).to_have_attribute("aria-pressed", "true")
        expect(detail.get_by_role("tab", name="Checks", exact=True)).to_have_attribute(
            "aria-selected", "true"
        )
        detail.get_by_role("tab", name="Activity", exact=True).click()
        expect(detail).to_contain_text("no retained execution records")
        page.get_by_role("button", name="Open Tasks", exact=True).click()
        expect(page.locator("[data-workspace-task-select]")).to_have_count(1)
        expect(selected).to_have_attribute("aria-pressed", "true")
        page.get_by_role("button", name="All Tasks", exact=True).click()
        page.locator("#workspace-task-row-69").press("Space")
        done_detail = page.locator('[data-workspace-task-detail="69"]')
        done_detail.get_by_role("tab", name="Details", exact=True).click()
        expect(done_detail).to_contain_text("complete final requirement for Task 69")
        expect(page.locator("[data-workspace-task-completion]")).to_have_count(0)
        page.screenshot(path=str(tmp_path / "compact-task-details.png"), full_page=True)
        assert fake.delivery_requests == []
        assert fake.api_errors == []
    finally:
        context.close()


def _issue_260_retry_controls(page: Page) -> tuple[Locator, Locator]:
    expect(page.locator("#workspace-stage-12")).to_have_attribute(
        "aria-current", "step"
    )
    _select_workspace_stage(page, 13)
    completed = page.locator('[data-sprint-status="completed"]')
    retry = page.locator('[data-direct-action="retry_sprint"]')
    expect(completed).to_contain_text("Sprint #31 is complete")
    expect(completed.locator('[data-sprint-execution-history="true"]')).to_contain_text(
        "Attempt 1"
    )
    expect(retry).to_be_enabled()
    return retry, page.locator("#human-action-dialog")


def _assert_issue_260_blocked_preview(
    fake: Issue260RetryLifecycle,
    retry: Locator,
    dialog: Locator,
) -> None:
    fake.retry_preview_blockers = [
        {
            "code": 'x" data-injected="true',
            "reason": "A retry attempt is already active.",
            "subject_type": "retry_attempt",
            "subject_id": 101,
        },
        {
            "code": "RETRY_PROVENANCE_MISSING",
            "reason": "No prior retry provenance was recorded.",
            "subject_type": "repository_provenance",
            "subject_id": None,
        },
    ]
    retry.click()
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("already active")
    expect(dialog).to_contain_text('x" data-injected="true')
    expect(dialog.locator('[data-injected="true"]')).to_have_count(0)
    expect(dialog).to_contain_text("retry_attempt #101")
    expect(dialog).to_contain_text("RETRY_PROVENANCE_MISSING")
    expect(dialog).to_contain_text("repository_provenance, no subject ID")
    expect(
        dialog.get_by_role("button", name="Retry Sprint", exact=True)
    ).to_be_disabled()
    assert fake.retry_requests == []
    assert fake.retry_preview_requests == 1
    dialog.get_by_role("button", name="Cancel", exact=True).click()
    expect(dialog).not_to_be_visible()


def _capture_issue_260_retry_preview(
    fake: Issue260RetryLifecycle,
    retry: Locator,
    dialog: Locator,
    tmp_path: Path,
) -> None:
    fake.retry_preview_blockers = []
    retry.click()
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("Sprint #31")
    expect(dialog).to_contain_text("Story #101")
    expect(dialog).to_contain_text("Task #71")
    expect(dialog).to_contain_text("Repository provenance")
    expect(dialog).to_contain_text("Binding ID")
    expect(dialog).to_contain_text("#17")
    expect(dialog).to_contain_text(
        "C:/worktrees/issue-260-retry-sprint/with-a-deliberately-long-segment-for-dialog-wrapping"
    )
    expect(dialog).to_contain_text("feature/issue-260-retry-sprint")
    expect(dialog).to_contain_text("a" * 40)
    expect(dialog).to_contain_text(_fingerprint("b"))
    preview_screenshot = tmp_path / "issue-260-retry-preview.png"
    dialog.screenshot(path=str(preview_screenshot))
    assert preview_screenshot.is_file()
    dialog.get_by_role("button", name="Cancel", exact=True).click()
    assert fake.retry_requests == []
    assert fake.retry_preview_requests == _ISSUE_260_PREVIEW_CANCEL_COUNT


def _refresh_issue_260_stale_retry_preview(
    fake: Issue260RetryLifecycle,
    retry: Locator,
    dialog: Locator,
) -> None:
    fake.retry_stale_once = True
    retry.click()
    dialog.get_by_label("Retry rationale", exact=True).fill(
        "Re-execute the approved work."
    )
    dialog.get_by_role("button", name="Retry Sprint", exact=True).click()
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("Sprint #31")
    expect(dialog.get_by_label("Retry rationale", exact=True)).to_have_value("")
    assert fake.retry_preview_requests == _ISSUE_260_PREVIEW_STALE_REFRESH_COUNT
    assert len(fake.retry_requests) == 1
    assert fake.retry_state == "none"


def _confirm_issue_260_retry(
    fake: Issue260RetryLifecycle,
    page: Page,
    dialog: Locator,
) -> Locator:
    dialog.get_by_label("Retry rationale", exact=True).fill(
        "Re-execute the approved work."
    )
    dialog.get_by_role("button", name="Retry Sprint", exact=True).click()
    planned = page.locator('[data-sprint-status="planned"]')
    expect(planned).to_contain_text("Attempt 2")
    expect(planned).to_contain_text("Start Sprint")
    assert len(fake.retry_requests) == _ISSUE_260_RETRY_REQUEST_COUNT
    retry_request = fake.retry_requests[-1]
    assert retry_request["sprint_id"] == _ISSUE_260_SPRINT_ID
    assert retry_request["confirm"] is True
    assert retry_request["expected_state_fingerprint"] == _fingerprint("f")
    assert retry_request["rationale"] == "Re-execute the approved work."
    assert retry_request["actor"] == "dashboard-ui"
    assert "target_branch" not in retry_request
    return page.locator('[data-direct-action="start_sprint"]')


def _start_issue_260_retry(
    fake: Issue260RetryLifecycle,
    start: Locator,
    dialog: Locator,
    page: Page,
    tmp_path: Path,
) -> None:
    start.click()
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text("Attempt 2")
    dialog.get_by_role("button", name="Start Sprint", exact=True).click()
    active = page.locator('[data-sprint-status="active"]')
    progress = active.locator('[data-sprint-retry-progress="true"]')
    expect(active).to_contain_text("Attempt 2")
    expect(progress.locator('[data-sprint-retry-task-id="71"]')).to_contain_text(
        "Status: To Do"
    )
    expect(progress.locator('[data-sprint-retry-story-id="101"]')).to_contain_text(
        "Status: To Do"
    )
    expect(active.locator('[data-sprint-execution-history="true"]')).to_contain_text(
        "Attempt 1"
    )
    active_screenshot = tmp_path / "issue-260-retry-active-history.png"
    active.screenshot(path=str(active_screenshot))
    assert active_screenshot.is_file()
    assert len(fake.start_requests) == 1
    assert fake.start_requests[0]["instance_key"] == "retry:101:sprint:31"
    assert "sprint_id" not in fake.start_requests[0]


def _assert_issue_260_retry_survives_reload(
    fake: Issue260RetryLifecycle,
    page: Page,
) -> None:
    completion_status = page.evaluate(
        """async () => (await fetch('/api/projects/1/sprint/task/complete', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({
                instance_key: 'retry:101:task:71',
                outcome_summary: 'Completed the retry-scoped Task.',
                artifact_refs: ['artifact://retry/101/task/71'],
                acceptance_result: 'fully_met',
                checklist_result: {verification: 'passed'},
                actor: 'dashboard-ui',
                idempotency_key: 'dashboard-issue-260-browser-task-complete',
            }),
        })).status"""
    )
    assert completion_status == _HTTP_OK
    assert len(fake.retry_task_completion_requests) == 1
    assert fake.retry_task_completion_requests[0]["instance_key"] == "retry:101:task:71"
    page.reload(wait_until="networkidle")
    _select_workspace_stage(page, 8)
    reloaded = page.locator('[data-sprint-status="active"]')
    progress = reloaded.locator('[data-sprint-retry-progress="true"]')
    expect(reloaded).to_contain_text("Attempt 2")
    expect(progress.locator('[data-sprint-retry-task-id="71"]')).to_contain_text(
        "Status: Done"
    )
    expect(progress.locator('[data-sprint-retry-story-id="101"]')).to_contain_text(
        "Status: To Do"
    )
    expect(reloaded.locator('[data-sprint-execution-history="true"]')).to_contain_text(
        "Attempt 1"
    )
    _select_workspace_stage(page, 10)
    story_disclosure = page.locator(
        'details[data-workspace-scoped-action-disclosure="close_story:retry:101:story:101"]'
    )
    story_disclosure.locator("summary").click()
    story_form = story_disclosure.locator(
        '[data-workspace-scoped-action-form="close_story"]'
    )
    story_form.locator('[name="resolution"]').select_option("Completed")
    story_form.locator('[name="delivered"]').fill(
        "The retry-scoped Story is now complete."
    )
    story_form.locator('[name="evidence"]').fill("artifact://retry/101/story/101")
    story_form.locator('[name="known_gaps"]').fill("No known gaps.")
    story_form.get_by_role("button", name="Record Story closure", exact=True).click()
    assert len(fake.retry_story_close_requests) == 1
    assert fake.retry_story_close_requests[0]["instance_key"] == "retry:101:story:101"
    page.reload(wait_until="networkidle")
    _select_workspace_stage(page, 8)
    reloaded_after_story_close = page.locator('[data-sprint-status="active"]')
    progress_after_story_close = reloaded_after_story_close.locator(
        '[data-sprint-retry-progress="true"]'
    )
    expect(
        progress_after_story_close.locator('[data-sprint-retry-task-id="71"]')
    ).to_contain_text("Status: Done")
    expect(
        progress_after_story_close.locator('[data-sprint-retry-story-id="101"]')
    ).to_contain_text("Status: Done")
    expect(
        reloaded_after_story_close.locator('[data-sprint-execution-history="true"]')
    ).to_contain_text("Attempt 1")

    # Review and Sprint closure are separate transitions; this fixture advances
    # only after their already-tested server state is explicitly represented.
    fake.retry_state = "completed"
    page.reload(wait_until="networkidle")
    _select_workspace_stage(page, 13)
    completed_retry = page.locator('[data-sprint-status="completed"]')
    expect(completed_retry).to_contain_text("Attempt 2 is completed")
    expect(
        completed_retry.locator('[data-sprint-execution-history="true"]')
    ).to_contain_text("Attempt 1")
    expect(
        completed_retry.locator('[data-sprint-execution-history="true"]')
    ).to_contain_text("Attempt 2")
    _select_workspace_stage(page, 12)
    triage_disclosure = page.locator(
        'details[data-workspace-scoped-action-disclosure="record_post_sprint_triage:retry:101:sprint:31"]'
    )
    triage_disclosure.locator("summary").click()
    triage_form = triage_disclosure.locator(
        '[data-workspace-scoped-action-form="record_post_sprint_triage"]'
    )
    triage_form.locator('[name="impact"]').select_option("specification")
    triage_form.locator('[name="summary"]').fill(
        "Update the accepted Specification before the next Sprint."
    )
    triage_form.get_by_role("button", name="Record Sprint triage", exact=True).click()
    assert len(fake.retry_triage_requests) == 1
    assert fake.retry_triage_requests[0]["instance_key"] == "retry:101:sprint:31"


def test_issue_260_retry_sprint_requires_preview_confirmation_and_preserves_history(
    dashboard_harness: DashboardHarness,
    tmp_path: Path,
) -> None:
    """Retry only the previewed completed Sprint and keep its original evidence."""
    fake = Issue260RetryLifecycle(repositories={})
    context, page = _open_project_page(dashboard_harness, fake)
    try:
        retry, dialog = _issue_260_retry_controls(page)
        assert fake.retry_requests == []
        assert fake.retry_preview_requests == 0
        _assert_issue_260_blocked_preview(fake, retry, dialog)
        _capture_issue_260_retry_preview(fake, retry, dialog, tmp_path)
        _refresh_issue_260_stale_retry_preview(fake, retry, dialog)
        start = _confirm_issue_260_retry(fake, page, dialog)
        _start_issue_260_retry(fake, start, dialog, page, tmp_path)
        _assert_issue_260_retry_survives_reload(fake, page)
        assert fake.api_errors == []
    finally:
        context.close()


@pytest.mark.parametrize("decision", ["accepted", "feedback", "rejected"])
def test_issue_259_pending_next_plan_survives_reload_and_confirms_decision(
    dashboard_harness: DashboardHarness,
    decision: str,
) -> None:
    """Pending next-Sprint plan survives reload and submits each human decision."""
    fake = Issue259Lifecycle(repositories={})
    context, page = _open_project_page(dashboard_harness, fake)
    try:
        completed = page.locator('[data-sprint-status="completed"]')
        review = page.locator('[data-planning-review-card="sprint"]')
        expect(completed).to_contain_text("Sprint #31 is complete")
        expect(review).to_contain_text("Plan #42")
        expect(review).to_contain_text("Pending review")
        expect(review).to_contain_text("Deliver the next distinct scope.")
        expect(review).to_contain_text("Next distinct Story")
        expect(review).to_contain_text("(derived: 5 pts)")
        expect(review).to_contain_text("Implement the next distinct Task.")
        expect(page.locator('[data-direct-action="start_sprint"]')).to_have_count(0)
        assert fake.review_requests == []
        page.reload(wait_until="networkidle")
        expect(completed).to_be_visible()
        expect(review).to_be_visible()
        for choice in ("accepted", "feedback", "rejected"):
            expect(review.locator(f'[data-review-decision="{choice}"]')).to_be_enabled()
        review.locator(f'[data-review-decision="{decision}"]').click()
        expect(page.locator("#human-action-dialog")).to_be_visible()
        assert fake.review_requests == []
        page.locator("#human-action-rationale").fill("Reviewed the distinct next plan.")
        page.locator("#human-action-submit").click()
        expect(page.locator("#human-action-dialog")).not_to_be_visible()
        expect(review).to_have_count(0)
        assert len(fake.review_requests) == 1
        assert fake.review_requests[0]["decision"] == decision
        assert (
            fake.review_requests[0]["rationale"] == "Reviewed the distinct next plan."
        )
        assert fake.api_errors == []
        assert fake.start_requests == []

        if decision == "accepted":
            planned = page.locator('[data-sprint-status="planned"]')
            expect(planned).to_be_visible()
            expect(planned).to_contain_text("Sprint #32 is planned")
            expect(planned).to_contain_text("Deliver the next distinct scope.")
            expect(page.locator('[data-sprint-status="active"]')).to_have_count(0)
        else:
            expect(completed).to_be_visible()
            expect(completed).to_contain_text("Sprint #31 is complete")
            expect(page.locator('[data-sprint-status="planned"]')).to_have_count(0)
            expect(page.locator('[data-sprint-status="active"]')).to_have_count(0)
    finally:
        context.close()


def test_issue_259_stale_confirmation_preserves_current_review(
    dashboard_harness: DashboardHarness,
) -> None:
    """Stale confirmation rejection preserves current review and refreshes."""
    fake = Issue259Lifecycle(repositories={})
    context, page = _open_project_page(dashboard_harness, fake)
    try:
        completed = page.locator('[data-sprint-status="completed"]')
        review = page.locator('[data-planning-review-card="sprint"]')
        expect(completed).to_contain_text("Sprint #31 is complete")
        expect(review).to_contain_text("Plan #42")
        expect(review).to_contain_text("Pending review")
        expect(page.locator('[data-direct-action="start_sprint"]')).to_have_count(0)

        review.locator('[data-review-decision="accepted"]').click()
        expect(page.locator("#human-action-dialog")).to_be_visible()
        assert fake.review_requests == []

        # Advance candidate to Plan 43 before human submit
        fake.pending_plan_id = 43
        fake.sprint_plan_decision_fingerprint = _fingerprint("8")
        fake._seed_pending_plan_candidate()

        page.locator("#human-action-rationale").fill("Reviewed the distinct next plan.")
        page.locator("#human-action-submit").click()

        expect(page.locator("#human-action-dialog")).not_to_be_visible()
        assert fake.review_requests == []
        assert fake.start_requests == []

        error_locator = page.locator("#project-error")
        expect(error_locator).to_be_visible()
        expect(error_locator).to_contain_text("This review changed")
        expect(error_locator).to_contain_text(
            "The candidate changed after this review opened"
        )

        expect(completed).to_be_visible()
        expect(completed).to_contain_text("Sprint #31 is complete")
        expect(review).to_be_visible()
        expect(review).to_contain_text("Plan #43")
        expect(review).to_contain_text("Pending review")
        expect(page.locator('[data-direct-action="start_sprint"]')).to_have_count(0)
    finally:
        context.close()


def _story_generation_action(instance_key: str) -> JsonObject:
    return {
        "node_id": "planning.story.generate",
        "instance_key": instance_key,
        "request_kind": "record_story_draft",
        "endpoint": "story/generate",
        "transport": "semantic",
    }


def _story_correction_action(instance_key: str) -> JsonObject:
    return {
        "node_id": "planning.story.generate",
        "instance_key": instance_key,
        "request_kind": "record_story_draft",
        "endpoint": "story/correct",
        "transport": "semantic",
    }


def _sprint_generation_action() -> JsonObject:
    return {
        "node_id": "planning.sprint.plan",
        "instance_key": None,
        "request_kind": "record_sprint_plan",
        "endpoint": "sprint/generate",
        "transport": "semantic",
    }


def _delivery_position(actions: list[JsonObject]) -> JsonObject:
    decisions: list[JsonValue] = [
        {
            "node_id": action["node_id"],
            "child_graph_id": "planning",
            "request_kind": action["request_kind"],
            "category": "available",
            "recommendation_kind": "required",
            "instance_key": action["instance_key"],
            "reason_code": "DELIVERY_GENERATION_AVAILABLE",
            "decision_fingerprint": f"decision-{index}",
            "fact_references": [],
        }
        for index, action in enumerate(actions)
    ]
    return {
        "graph_version": "agileforge.workflow.hidden",
        "fact_fingerprint": "sha256:hidden-facts",
        "decisions": decisions,
        "terminal": False,
        "actions": [],
        "_actions": [dict(action) for action in actions],
    }


def _story_review(
    instance_key: str,
    *,
    invest_assessment: JsonObject | None = None,
) -> JsonObject:
    assessment = (
        _valid_invest_assessment_payload()
        if invest_assessment is None
        else invest_assessment
    )
    story_item: JsonObject = {
        "story_title": "Exact Story review",
        "statement": "As an operator, I review the intended Story.",
        "persona": "Operator",
        "acceptance_criteria": ["The selector remains exact."],
        "specification_evidence": [],
        "estimated_effort": "M",
        "effort_rationale": "Clear bounded scope for UI test.",
        "order_rationale": "First priority in backlog item.",
        "order": 1,
        "rank": "101",
        "story_points": 3,
        "dependency_candidates": [],
    }
    if assessment:
        story_item["invest_assessment"] = assessment

    return {
        "binding": {
            "decision_fingerprint": f"decision-{instance_key}",
            "instance_key": instance_key,
        },
        "review": {
            "phase": "story",
            "review": {"state": "pending"},
            "lineage": {
                "backlog_item": {
                    "requirement": "Keep Story actions bound to their backlog item.",
                    "priority": "high",
                    "value_driver": "correctness",
                    "estimated_effort": "medium",
                    "justification": "The operator must select the intended item.",
                }
            },
            "candidate": {
                "story_items": [story_item],
                "is_complete": True,
                "clarifying_questions": [],
            },
        },
    }


def _delivery_ready_fake(actions: list[JsonObject]) -> FakeLifecycle:
    fake = FakeLifecycle(repositories={})
    fake.project = {
        "project_id": _PROJECT_ID,
        "name": "Delivery action contract",
        "description": "Provider-free browser fixture.",
        "user_stories_count": 0,
        "sprint_count": 0,
    }
    fake.vision_candidate = {
        "statement": "Expose exact delivery actions.",
        "review_fingerprint": "sha256:hidden-vision",
    }
    fake.vision_accepted = True
    fake.goal_candidate = {
        "statement": "Keep each operator action explicit.",
        "fingerprint": "sha256:hidden-goal",
    }
    fake.goal_accepted = True
    fake.specification_source = {
        "specification_source_id": 31,
        "source_fingerprint": "sha256:hidden-source",
        "producer_capability": "to-spec",
        "preparation_capability": "grill-with-docs",
        "context": {"state": "absent", "document": None},
    }
    fake.specification = {
        "title": "Delivery action contract",
        "rendered_markdown": "# Delivery action contract",
    }
    fake.specification_accepted = True
    fake.backlog_candidate = {
        "backlog_items": [
            {
                "backlog_item_id": "PBI-000001",
                "requirement": "Persist exact delivery lineage.",
            },
            {
                "backlog_item_id": "PBI-000002",
                "requirement": "Keep Story actions bound to their backlog item.",
            },
            {
                "backlog_item_id": "PBI-000003",
                "requirement": "Verify fresh retry after stale action rejection.",
            },
            {
                "backlog_item_id": "PBI-000004",
                "requirement": "Provide CLI calculation interface.",
            },
        ]
    }
    fake.position_override = _delivery_position(actions)
    return fake


def _open_project_page(
    dashboard_harness: DashboardHarness,
    fake: FakeLifecycle,
) -> tuple[BrowserContext, Page]:
    context = dashboard_harness.browser.new_context(viewport=_DESKTOP_VIEWPORT)
    context.route("**/api/**", fake.handle)
    page = context.new_page()
    page.goto(
        f"{dashboard_harness.url}/project.html?id={_PROJECT_ID}",
        wait_until="networkidle",
    )
    return context, page


def _capture_issue_285_vision_screenshot(
    page: Page,
    panel: Locator,
    viewport: ViewportSize,
    tmp_path: Path,
) -> None:
    if viewport["width"] not in {1536, 390}:
        return
    if viewport["width"] >= _ISSUE_285_DESKTOP_START:
        page.locator("#stage-workbench").evaluate(
            "element => { element.scrollTop = 0; }"
        )
    else:
        panel.scroll_into_view_if_needed()
    screenshot = tmp_path / f"issue-285-vision-{viewport['width']}.png"
    page.screenshot(path=str(screenshot))


@pytest.mark.parametrize(
    "viewport",
    [
        {"width": 1280, "height": 646},
        {"width": 1440, "height": 646},
        {"width": 1536, "height": 646},
        {"width": 1920, "height": 646},
        {"width": 980, "height": 900},
        {"width": 768, "height": 900},
        _MOBILE_VIEWPORT,
    ],
    ids=[
        "desktop-1280",
        "desktop-1440",
        "desktop-1536",
        "desktop-1920",
        "stacked-980",
        "stacked-768",
        "mobile-390",
    ],
)
def test_issue_285_vision_review_remains_readable_and_navigable(
    dashboard_harness: DashboardHarness,
    viewport: ViewportSize,
    tmp_path: Path,
) -> None:
    """Long Vision evidence must remain readable in the real inspector layout."""
    prose = (
        "Operators review the complete source evidence before choosing a "
        "product direction for the next delivery cycle."
    )
    identifier = "VISION_COMPONENT_" + "long_identifier_segment_" * 9
    fake = FakeLifecycle(repositories={})
    fake.project = {
        "project_id": _PROJECT_ID,
        "name": "Vision layout fixture",
        "description": "Synthetic review evidence for responsive layout checks.",
        "user_stories_count": 0,
        "sprint_count": 0,
    }
    fake.vision_candidate = {
        "statement": "A clear product direction with traceable review evidence.",
        "components": [
            {
                "name": "target_user",
                "value": prose,
                "source_kinds": ["human", "evidence"],
            },
            {
                "name": "differentiator",
                "value": identifier,
                "source_kinds": ["inference"],
            },
        ],
        "assumptions": [
            {
                "text": f"The first pilot team can review evidence {identifier}.",
                "affected_components": ["target_user"],
            }
        ],
        "conflicts": [
            {
                "text": "The source notes named two different pilot teams.",
                "affected_components": ["target_user"],
                "status": "resolved",
                "resolution": (
                    "The operator chose the team named in the latest interview "
                    f"and retained {identifier} for traceability."
                ),
            }
        ],
        "questions": [],
        "review_fingerprint": "sha256:hidden-vision-layout",
    }
    context, page = _open_project_page(dashboard_harness, fake)
    try:
        page.set_viewport_size(viewport)
        _select_workspace_stage(page, 2)
        panel = page.locator("#vision-panel")
        expect(panel.get_by_text("Vision candidate", exact=True)).to_be_visible()
        expect(panel).to_contain_text(prose)
        expect(panel).to_contain_text(identifier)
        expect(panel).to_contain_text("Human input")
        expect(panel).to_contain_text("Project evidence")
        expect(panel).to_contain_text("Inferred")
        expect(panel).to_contain_text("The first pilot team")
        expect(panel).to_contain_text("Resolution: The operator chose")

        rows = panel.locator("dl > div")
        expect(rows).to_have_count(2)
        geometry = rows.evaluate_all("""rows => rows.map(row => {
            const label = row.querySelector('dt').getBoundingClientRect();
            const value = row.querySelector('dd').getBoundingClientRect();
            const text = row.querySelector('dd p');
            const box = row.getBoundingClientRect();
            return {
                valueWidth: value.width,
                valueLeft: value.left,
                labelRight: label.right,
                labelBottom: label.bottom,
                valueTop: value.top,
                rowRight: box.right,
                valueRight: value.right,
                textOverflow: text.scrollWidth - text.clientWidth,
            };
        })""")
        for row in geometry:
            assert row["valueWidth"] >= _ISSUE_285_MIN_VALUE_WIDTH, (
                viewport,
                geometry,
            )
            assert row["textOverflow"] <= 1, (viewport, geometry)
            assert row["valueRight"] <= row["rowRight"] + 1, (viewport, geometry)
            assert (
                row["labelRight"] <= row["valueLeft"] + 1
                or row["labelBottom"] <= row["valueTop"] + 1
            ), (viewport, geometry)
        evidence_overflow = panel.locator(
            "dl dd li, section > ul > li, section > ul > li p"
        ).evaluate_all("""elements => elements.map(element => ({
            overflow: element.scrollWidth - element.clientWidth,
            right: element.getBoundingClientRect().right,
            panelRight: document.querySelector('#vision-panel')
                .getBoundingClientRect().right,
        }))""")
        assert evidence_overflow
        assert all(
            item["overflow"] <= 1 and item["right"] <= item["panelRight"] + 1
            for item in evidence_overflow
        ), (viewport, evidence_overflow)
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth + 1"
        ), viewport

        controls = panel.locator('[data-review-scope="vision"]')
        expect(controls).to_have_count(3)
        for decision in ("accepted", "feedback", "rejected"):
            control = panel.locator(
                f'[data-review-scope="vision"][data-review-decision="{decision}"]'
            )
            expect(control).to_be_enabled()
            control.scroll_into_view_if_needed()
            expect(control).to_be_in_viewport(ratio=0.99)
            control.click(trial=True)
        if viewport["width"] >= _ISSUE_285_DESKTOP_START:
            assert page.locator("#stage-workbench").evaluate(
                "element => element.scrollTop > 0"
            )
        else:
            assert controls.last.evaluate("""element => {
                for (let node = element; node; node = node.parentElement) {
                    if (node.scrollTop > 0) return true;
                }
                return window.scrollY > 0;
            }""")

        _capture_issue_285_vision_screenshot(page, panel, viewport, tmp_path)

        _select_workspace_stage(page, 3)
        _select_workspace_stage(page, 2)
        expect(panel).to_contain_text(prose)
        expect(panel.locator('[data-review-scope="vision"]')).to_have_count(3)
        assert fake.api_errors == []
    finally:
        context.close()


def test_story_generation_rejects_stale_rendered_selector_and_retries_fresh(
    dashboard_harness: DashboardHarness,
) -> None:
    """Bind each Story control to its rendered action, then reconcile stale state."""
    first = _story_generation_action("backlog_item:PBI-000001")
    stale = _story_generation_action("backlog_item:PBI-000002")
    fresh = _story_generation_action("backlog_item:PBI-000003")
    fake = _delivery_ready_fake([first, stale])
    fake.reject_stale_delivery_actions = True
    context, page = _open_project_page(dashboard_harness, fake)

    stale_control = page.locator(
        '[data-delivery-action-instance="backlog_item:PBI-000002"] button'
    )
    expect(stale_control).to_be_visible()
    fake.position_override = _delivery_position([first, fresh])

    stale_control.click()
    expect(page.locator("#human-action-dialog")).to_be_visible()
    page.locator("#human-action-submit").click()
    expect(page.locator("#human-action-dialog")).not_to_be_visible()
    page.wait_for_timeout(_UI_SETTLE_MS)
    assert fake.delivery_requests[-1][1]["instance_key"] == stale["instance_key"]
    assert fake.api_errors[-1] == (
        "This delivery action changed. Reload the current Story actions."
    )
    expect(page.locator("#project-error")).to_contain_text(
        "This delivery action changed."
    )
    expect(stale_control).not_to_be_attached()

    fresh_action = page.locator(
        '[data-delivery-action-instance="backlog_item:PBI-000003"]'
    )
    fresh_status = fresh_action.locator('[data-delivery-action-status="true"]')
    expect(fresh_status).to_be_hidden()
    expect(fresh_status).to_have_text("")
    fresh_control = fresh_action.locator("button")
    expect(fresh_control).to_be_visible()
    fresh_control.click()
    expect(page.locator("#human-action-dialog")).to_be_visible()
    page.locator("#human-action-submit").click()
    expect(page.locator("#human-action-dialog")).not_to_be_visible()
    page.wait_for_timeout(_UI_SETTLE_MS)
    assert fake.delivery_requests[-1][1]["instance_key"] == fresh["instance_key"]

    context.close()


def _non_contiguous_story_position(
    action_pbi2: JsonObject,
    action_pbi4: JsonObject,
) -> JsonObject:
    return {
        "graph_version": "agileforge.workflow.hidden",
        "fact_fingerprint": "sha256:hidden-facts",
        "decisions": [
            {
                "node_id": action_pbi2["node_id"],
                "child_graph_id": "planning",
                "request_kind": action_pbi2["request_kind"],
                "category": "available",
                "instance_key": action_pbi2["instance_key"],
                "reason_code": "STORY_GENERATION_REQUIRED",
                "recommendation_kind": "required",
                "decision_fingerprint": "decision-pbi2",
                "fact_references": [],
            },
            {
                "node_id": action_pbi4["node_id"],
                "child_graph_id": "planning",
                "request_kind": action_pbi4["request_kind"],
                "category": "available",
                "instance_key": action_pbi4["instance_key"],
                "reason_code": "STORY_CORRECTION_AVAILABLE",
                "recommendation_kind": "optional_reentry",
                "decision_fingerprint": _fingerprint("b"),
                "fact_references": [
                    {
                        "fact_type": "story",
                        "fact_id": "91",
                        "fingerprint": _fingerprint("a"),
                    }
                ],
            },
        ],
        "terminal": False,
        "actions": [],
        "_actions": [dict(action_pbi2), dict(action_pbi4)],
    }


def _non_contiguous_story_pending() -> JsonObject:
    return {
        "project_id": _PROJECT_ID,
        "accepted_backlog": {
            "backlog_artifact_id": 41,
            "artifact_fingerprint": _fingerprint("b"),
        },
        "items": [
            {
                "backlog_item_id": "PBI-000001",
                "requirement": "Persist exact delivery lineage.",
                "status": "accepted",
            },
            {
                "backlog_item_id": "PBI-000002",
                "requirement": "Support accepted Number List language.",
                "status": "pending",
            },
            {
                "backlog_item_id": "PBI-000003",
                "requirement": "Reject negative numeric values.",
                "status": "pending_review",
            },
            {
                "backlog_item_id": "PBI-000004",
                "requirement": "Provide the installed CLI.",
                "status": "pending",
            },
        ],
        "count": 4,
        "pending_count": 3,
    }


def _verify_dialog_content(
    page: Page,
    *,
    title: str,
    description: str,
    submit_label: str,
) -> Locator:
    dialog = page.locator("#human-action-dialog")
    expect(dialog).to_be_visible()
    expect(page.locator("#human-action-title")).to_have_text(title)
    expect(page.locator("#human-action-description")).to_have_text(description)
    expect(page.locator("#human-action-submit")).to_have_text(submit_label)
    return dialog


def test_story_generation_non_contiguous_labels_intent_confirmation_and_reconciliation(  # noqa: PLR0915
    dashboard_harness: DashboardHarness,
) -> None:
    """Verify non-contiguous labels and immediate accept reconciliation."""
    action_pbi2 = _story_generation_action("backlog_item:PBI-000002")
    action_pbi4 = _story_correction_action("backlog_item:PBI-000004")
    actions = [action_pbi2, action_pbi4]

    fake = _delivery_ready_fake(actions)
    fake.position_override = _non_contiguous_story_position(action_pbi2, action_pbi4)
    fake.story_pending_override = _non_contiguous_story_pending()
    binding_invalid_stories: list[JsonValue] = [
        {
            "story_id": 104,
            "source_story_artifact_id": _STORY_CORRECTION_ARTIFACT_ID,
            "source_story_item_id": "US-004",
            "backlog_item_id": None,
            "status": "to_do",
            "story_points": 3,
            "rank": "0|hzzzzz:4",
            "is_superseded": False,
            "structurally_eligible": False,
            "structural_eligibility_status": "ineligible",
            "sprint_selection_state": "unselected",
            "sprint_selection_state_fingerprint": _fingerprint("c"),
            "selected_scope_fingerprint": _fingerprint("d"),
            "dependency_safe": False,
            "sprint_candidate": False,
            "content_accepted": True,
            "readiness_blockers": ["STORY_ITEM_BINDING_INVALID"],
            "validation_status": "invalid",
            "validation_failures": [
                {
                    "code": "STORY_ITEM_BINDING_INVALID",
                    "message": "Operational Story binding does not match its artifact.",
                }
            ],
        }
    ]
    fake.planning_review_overrides["/story/reviews"] = {
        "items": [_story_review("backlog_item:PBI-000003")]
    }

    context, page = _open_project_page(dashboard_harness, fake)

    # 1. Verify Non-contiguous labels and review card header
    review_card = page.locator('[data-planning-review-card="story"]')
    expect(review_card).to_be_visible()
    expect(review_card).to_contain_text("Story review for PBI-000003")
    expect(review_card).to_contain_text("INVEST assessment")
    expect(review_card).to_contain_text("Independent")
    expect(review_card).to_contain_text("Pass")
    expect(
        review_card.locator('[data-review-error="invalid-story-evidence"]')
    ).not_to_be_attached()
    accept_review_btn = review_card.locator(
        '[data-planning-review="story"][data-review-decision="accepted"]'
    )
    expect(accept_review_btn).to_be_enabled()

    pbi2_btn = page.locator(
        '[data-delivery-action-instance="backlog_item:PBI-000002"] button'
    )
    expect(pbi2_btn).to_contain_text(
        "Generate Stories for PBI-000002: Support accepted Number List language."
    )

    pbi4_btn = page.locator(
        '[data-delivery-action-instance="backlog_item:PBI-000004"] button'
    )
    expect(pbi4_btn).to_contain_text(
        "Correct Stories for PBI-000004: Provide the installed CLI."
    )
    expect(
        page.locator('[data-delivery-action-instance="backlog_item:PBI-000004"]')
    ).to_have_attribute("data-story-correction-priority", "secondary")

    # Ensure no array ordinals appear in delivery panel
    delivery_panel = page.locator("#delivery-panel")
    expect(delivery_panel).not_to_contain_text("backlog item 1")
    expect(delivery_panel).not_to_contain_text("backlog item 2")

    # 2. Verify Confirmation Modal Cancel flow (PBI-000002)
    pbi2_btn.click()
    dialog = _verify_dialog_content(
        page,
        title="Generate Stories for PBI-000002",
        description=(
            "Confirm Story generation for PBI-000002: "
            "Support accepted Number List language."
        ),
        submit_label="Generate Stories",
    )
    page.locator("#human-action-cancel").click()
    expect(dialog).not_to_be_visible()
    assert len(fake.delivery_requests) == 0

    # 3. Verify Confirmation Modal Submit flow for Correction (PBI-000004)
    fake.stories = binding_invalid_stories
    page.reload(wait_until="networkidle")
    pbi4_btn = page.locator(
        '[data-delivery-action-instance="backlog_item:PBI-000004"] button'
    )
    expect(pbi4_btn).to_contain_text("Correct Stories for PBI-000004")
    expect(
        page.locator('[data-delivery-action-instance="backlog_item:PBI-000004"]')
    ).to_have_attribute("data-story-correction-priority", "recovery")
    pbi4_btn.click()
    dialog = _verify_dialog_content(
        page,
        title="Correct Stories for PBI-000004",
        description=(
            "Confirm Story correction for PBI-000004: Provide the installed CLI."
        ),
        submit_label="Correct Stories",
    )
    page.locator("#human-action-submit").click()
    expect(dialog).not_to_be_visible()
    page.wait_for_timeout(_UI_SETTLE_MS)
    assert len(fake.delivery_requests) == 1
    correction_suffix, correction_body = fake.delivery_requests[0]
    assert correction_suffix == "/story/correct"
    assert correction_body["instance_key"] == "backlog_item:PBI-000004"
    assert (
        correction_body["accepted_story_artifact_id"] == _STORY_CORRECTION_ARTIFACT_ID
    )
    assert correction_body["accepted_story_artifact_fingerprint"] == _fingerprint("a")
    assert correction_body["actor"] == "dashboard-ui"
    assert str(correction_body["idempotency_key"]).startswith("dashboard-")
    assert fake.api_errors == []

    # 4. Verify Immediate Post-Decision Reconciliation (Accepting review for PBI-000003)
    accept_review_btn.click()
    expect(dialog).to_be_visible()
    expect(page.locator("#human-action-title")).to_contain_text(
        "Accept Story review for PBI-000003"
    )
    page.locator("#human-action-submit").click()
    expect(dialog).not_to_be_visible()
    page.wait_for_timeout(_UI_SETTLE_MS)

    # Immediately reconciled: review card gone, PBI-000002 button remains exact
    expect(review_card).not_to_be_attached()
    expect(pbi2_btn).to_be_visible()
    expect(pbi2_btn).to_contain_text(
        "Generate Stories for PBI-000002: Support accepted Number List language."
    )
    assert len(fake.story_decisions) == 1
    assert fake.story_decisions[0]["decision"] == "accepted"

    context.close()


def test_unbuildable_pbi_000002_correction_is_locked_in_real_browser(
    dashboard_harness: DashboardHarness,
) -> None:
    """Render the API's unavailable correction without a clickable transport."""
    action = _story_correction_action("backlog_item:PBI-000002")
    action["availability"] = "locked"
    action["reason_code"] = "STORY_CORRECTION_INPUT_UNAVAILABLE"
    fake = _delivery_ready_fake([action])
    fake.story_pending_override = _non_contiguous_story_pending()
    fake.position_override = {
        "graph_version": "agileforge.workflow.hidden",
        "fact_fingerprint": "sha256:hidden-facts",
        "decisions": [
            {
                "node_id": action["node_id"],
                "child_graph_id": "planning",
                "request_kind": action["request_kind"],
                "category": "available",
                "instance_key": action["instance_key"],
                "reason_code": "STORY_CORRECTION_AVAILABLE",
                "recommendation_kind": "optional_reentry",
                "decision_fingerprint": _fingerprint("b"),
                "fact_references": [
                    {
                        "fact_type": "story",
                        "fact_id": "4",
                        "fingerprint": _fingerprint("a"),
                    }
                ],
            }
        ],
        "terminal": False,
        "actions": [],
        "_actions": [dict(action)],
    }

    context, page = _open_project_page(dashboard_harness, fake)

    expect(page.locator("#workbench-stage-title")).to_have_text("Select a stage")
    expect(page.locator("#workspace-stage-7")).not_to_have_attribute(
        "aria-current", "step"
    )
    _select_workspace_stage(page, 7)
    locked = page.locator('[data-story-correction-input-unavailable="true"]')
    expect(locked).to_be_visible()
    expect(locked).to_contain_text("Correction unavailable")
    expect(locked).to_contain_text("Support accepted Number List language")
    expect(
        page.locator('[data-delivery-action-instance="backlog_item:PBI-000002"] button')
    ).to_have_count(0)
    assert fake.delivery_requests == []

    context.close()


def test_story_generation_feedback_decision_reconciles_to_revision_intent(
    dashboard_harness: DashboardHarness,
) -> None:
    """Verify request-changes decision reconciles immediately to revision intent."""
    action_pbi2 = _story_generation_action("backlog_item:PBI-000002")
    action_pbi4 = _story_generation_action("backlog_item:PBI-000004")
    action_pbi3_rev = _story_generation_action("backlog_item:PBI-000003")
    actions = [action_pbi2, action_pbi4]

    fake = _delivery_ready_fake(actions)
    fake.position_override = _non_contiguous_story_position(action_pbi2, action_pbi4)
    fake.story_pending_override = _non_contiguous_story_pending()
    fake.planning_review_overrides["/story/reviews"] = {
        "items": [_story_review("backlog_item:PBI-000003")]
    }

    def on_decide(_body: JsonObject) -> None:
        fake.planning_review_overrides.pop("/story/reviews", None)
        fake.position_override = {
            "graph_version": "agileforge.workflow.hidden",
            "fact_fingerprint": "sha256:hidden-facts",
            "decisions": [
                {
                    "node_id": action_pbi2["node_id"],
                    "child_graph_id": "planning",
                    "request_kind": action_pbi2["request_kind"],
                    "category": "available",
                    "instance_key": action_pbi2["instance_key"],
                    "reason_code": "STORY_GENERATION_REQUIRED",
                    "recommendation_kind": "required",
                    "decision_fingerprint": "decision-pbi2",
                    "fact_references": [],
                },
                {
                    "node_id": action_pbi3_rev["node_id"],
                    "child_graph_id": "planning",
                    "request_kind": action_pbi3_rev["request_kind"],
                    "category": "available",
                    "instance_key": action_pbi3_rev["instance_key"],
                    "reason_code": "STORY_REVISION_REQUIRED",
                    "recommendation_kind": "required",
                    "decision_fingerprint": "decision-pbi3-rev",
                    "fact_references": [],
                },
            ],
            "terminal": False,
            "actions": [],
            "_actions": [dict(action_pbi2), dict(action_pbi3_rev)],
        }

    fake.on_story_decide = on_decide

    context, page = _open_project_page(dashboard_harness, fake)

    review_card = page.locator('[data-planning-review-card="story"]')
    expect(review_card).to_be_visible()

    # Click Request changes (feedback)
    feedback_btn = page.locator(
        '[data-planning-review="story"][data-review-decision="feedback"]'
    )
    feedback_btn.click()
    dialog = page.locator("#human-action-dialog")
    expect(dialog).to_be_visible()
    expect(page.locator("#human-action-title")).to_contain_text(
        "Request changes for Story review for PBI-000003"
    )
    rationale_input = page.locator("#human-action-rationale")
    expect(rationale_input).to_be_visible()
    rationale_input.fill("Add boundary tests for negative zero.")

    page.locator("#human-action-submit").click()
    expect(dialog).not_to_be_visible()
    page.wait_for_timeout(_UI_SETTLE_MS)

    # Immediately reconciled: review card gone, PBI-000003 is Revision
    expect(review_card).not_to_be_attached()
    assert len(fake.story_decisions) == 1
    assert fake.story_decisions[0]["decision"] == "feedback"
    assert (
        fake.story_decisions[0]["rationale"] == "Add boundary tests for negative zero."
    )

    pbi3_rev_btn = page.locator(
        '[data-delivery-action-instance="backlog_item:PBI-000003"] button'
    )
    expect(pbi3_rev_btn).to_be_visible()
    expect(pbi3_rev_btn).to_contain_text(
        "Revise Stories for PBI-000003: Reject negative numeric values."
    )

    # Clicking Revise opens modal with revision intent
    pbi3_rev_btn.click()
    _verify_dialog_content(
        page,
        title="Revise Stories for PBI-000003",
        description=(
            "Confirm Story revision for PBI-000003: Reject negative numeric values."
        ),
        submit_label="Revise Stories",
    )
    page.locator("#human-action-cancel").click()
    expect(dialog).not_to_be_visible()
    assert len(fake.delivery_requests) == 0

    context.close()


def test_story_generation_reject_decision_reconciles_immediately(
    dashboard_harness: DashboardHarness,
) -> None:
    """Verify reject decision reconciles immediately without manual refresh."""
    action_pbi2 = _story_generation_action("backlog_item:PBI-000002")
    action_pbi4 = _story_generation_action("backlog_item:PBI-000004")
    actions = [action_pbi2, action_pbi4]

    fake = _delivery_ready_fake(actions)
    fake.position_override = _non_contiguous_story_position(action_pbi2, action_pbi4)
    fake.story_pending_override = _non_contiguous_story_pending()
    fake.planning_review_overrides["/story/reviews"] = {
        "items": [_story_review("backlog_item:PBI-000003")]
    }

    context, page = _open_project_page(dashboard_harness, fake)

    review_card = page.locator('[data-planning-review-card="story"]')
    expect(review_card).to_be_visible()

    # Click Reject
    reject_btn = page.locator(
        '[data-planning-review="story"][data-review-decision="rejected"]'
    )
    reject_btn.click()
    dialog = page.locator("#human-action-dialog")
    expect(dialog).to_be_visible()
    expect(page.locator("#human-action-title")).to_contain_text(
        "Reject Story review for PBI-000003"
    )
    rationale_input = page.locator("#human-action-rationale")
    expect(rationale_input).to_be_visible()
    rationale_input.fill("Output does not conform to parent requirement.")

    page.locator("#human-action-submit").click()
    expect(dialog).not_to_be_visible()
    page.wait_for_timeout(_UI_SETTLE_MS)

    # Immediately reconciled without manual refresh: review card gone
    expect(review_card).not_to_be_attached()
    assert len(fake.story_decisions) == 1
    assert fake.story_decisions[0]["decision"] == "rejected"
    assert (
        fake.story_decisions[0]["rationale"]
        == "Output does not conform to parent requirement."
    )

    pbi2_btn = page.locator(
        '[data-delivery-action-instance="backlog_item:PBI-000002"] button'
    )
    expect(pbi2_btn).to_be_visible()
    expect(pbi2_btn).to_contain_text(
        "Generate Stories for PBI-000002: Support accepted Number List language."
    )

    context.close()


def test_pending_story_review_keeps_another_generation_action_visible(
    dashboard_harness: DashboardHarness,
) -> None:
    """Render a pending Story review without hiding another available selector."""
    action = _story_generation_action("backlog_item:PBI-000002")
    fake = _delivery_ready_fake([action])
    fake.planning_review_overrides["/story/reviews"] = {
        "items": [_story_review("backlog_item:PBI-000001")]
    }
    context, page = _open_project_page(dashboard_harness, fake)

    expect(page.locator('[data-planning-review-card="story"]')).to_be_visible()
    expect(
        page.locator('[data-delivery-action-instance="backlog_item:PBI-000002"]')
    ).to_be_visible()

    context.close()


def test_sprint_generation_defaults_to_solo_owner_and_blocks_duplicate_submission(
    dashboard_harness: DashboardHarness,
) -> None:
    """Show the resolved owner before one blank-override transport."""
    fake = _delivery_ready_fake([_sprint_generation_action()])
    _seed_progressive_stories(fake, 101, 102)
    candidate = cast("JsonObject", fake.stories[0])
    candidate["sprint_selection_state"] = "selected"
    candidate["dependency_safe"] = True
    candidate["sprint_candidate"] = True
    fake.sprint_candidates = [candidate]
    context, page = _open_project_page(dashboard_harness, fake)
    form = page.locator('[data-delivery-generation-form="record_sprint_plan"]')
    team_name = form.locator('[name="team_name"]')
    capacity = form.locator('[name="max_story_points"]')
    expect(team_name).to_be_visible()
    expect(team_name).not_to_have_attribute("required", "")
    expect(capacity).to_have_value("8")
    expect(form.get_by_text("Sprint owner", exact=True)).to_be_visible()
    expect(form.get_by_text("Solo operator for Exact Project")).to_be_visible()
    expect(form).not_to_contain_text("agileforge:sprint-owner:")
    expect(form).to_contain_text(
        "Generate the Sprint plan from the selected Sprint candidates."
    )

    busy_state = form.evaluate(
        """form => {
            form.requestSubmit();
            form.requestSubmit();
            const button = form.querySelector('button[type="submit"]');
            const status = form.querySelector('[data-delivery-action-status="true"]');
            return {
                submitting: form.dataset.submitting,
                disabled: button.disabled,
                busy: button.getAttribute('aria-busy'),
                status: status.textContent,
            };
        }"""
    )
    assert busy_state == {
        "submitting": "true",
        "disabled": True,
        "busy": "true",
        "status": "Generating Sprint plan...",
    }

    review_card = page.locator('[data-planning-review-card="sprint"]')
    expect(review_card).to_be_visible()
    expect(review_card).to_contain_text("Sprint owner")
    expect(review_card).to_contain_text("Solo project")
    expect(review_card).to_contain_text("Solo operator for Exact Project")
    expect(review_card).not_to_contain_text("agileforge:sprint-owner:")
    sprint_requests = [
        body for suffix, body in fake.delivery_requests if suffix == "/sprint/generate"
    ]
    assert len(sprint_requests) == 1
    assert "team_name" not in sprint_requests[0]
    assert sprint_requests[0]["selected_story_ids"] == [101]
    assert sprint_requests[0]["max_story_points"] == _SPRINT_CAPACITY_POINTS

    context.close()


def test_first_sprint_capacity_requires_manual_positive_integer(
    dashboard_harness: DashboardHarness,
) -> None:
    """Keep first-Sprint generation provider-free until capacity is supplied."""
    fake = _delivery_ready_fake([_sprint_generation_action()])
    _seed_progressive_stories(fake, 101, 102)
    candidate = cast("JsonObject", fake.stories[0])
    candidate["sprint_selection_state"] = "selected"
    candidate["dependency_safe"] = True
    candidate["sprint_candidate"] = True
    fake.sprint_candidates = [candidate]
    fake.sprint_capacity = {
        "status": "manual_required",
        "recommended_max_story_points": None,
        "source": None,
        "rationale": (
            "No completed Sprint capacity history is available. "
            "Enter a positive Maximum story points value."
        ),
    }
    context, page = _open_project_page(dashboard_harness, fake)
    form = page.locator('[data-delivery-generation-form="record_sprint_plan"]')
    capacity = form.locator('[name="max_story_points"]')
    submit = form.locator('button[type="submit"]')

    expect(capacity).to_be_visible()
    expect(capacity).to_have_value("")
    expect(submit).to_be_disabled()
    assert not [
        body for suffix, body in fake.delivery_requests if suffix == "/sprint/generate"
    ]

    capacity.fill("8")
    expect(submit).to_be_enabled()
    submit.click()

    sprint_requests = [
        body for suffix, body in fake.delivery_requests if suffix == "/sprint/generate"
    ]
    assert len(sprint_requests) == 1
    assert sprint_requests[0]["max_story_points"] == _SPRINT_CAPACITY_POINTS
    context.close()


@pytest.mark.parametrize("stale", [False, True])
def test_sprint_capacity_fit_reviews_deferrals_before_one_atomic_apply(
    dashboard_harness: DashboardHarness, stale: bool
) -> None:
    """Edit, dismiss, and apply a server-chosen cohort without generating a plan."""
    fake = _delivery_ready_fake([_sprint_generation_action()])
    _seed_progressive_stories(fake, 101, 102)
    for story in cast("list[JsonObject]", fake.stories):
        story.update(
            sprint_selection_state="selected",
            dependency_safe=True,
            sprint_candidate=True,
        )
    fake.sprint_candidates = list(fake.stories)
    archived = cast("JsonObject", fake.stories[0]) | {
        "story_id": 103,
        "source_story_item_id": "US-003",
        "status": "Done",
        "is_superseded": True,
        "sprint_candidate": False,
    }
    fake.stories.append(archived)
    fake.dependency_selected_story_ids = [101, 102]
    fake.capacity_fit_stale = stale
    fingerprint = _fingerprint("e")
    high_rank: JsonObject = {
        "story_id": 101,
        "story_item_id": "US-001",
        "backlog_item_id": "PBI-000001",
        "title": "Requires the larger prerequisite",
        "story_points": 3,
    }
    prerequisite: JsonObject = {
        "story_id": 102,
        "story_item_id": "US-002",
        "backlog_item_id": "PBI-000002",
        "title": "Retain the prerequisite",
        "story_points": 5,
    }
    fake.capacity_fit_previews = {
        6: {
            "project_id": _PROJECT_ID,
            "max_story_points": 6,
            "status": "fit",
            "selected_story_points": 8,
            "recommended_story_points": 5,
            "recommended": [prerequisite],
            "deferred": [high_rank],
            "fingerprint": fingerprint,
        },
        4: {
            "project_id": _PROJECT_ID,
            "max_story_points": 4,
            "status": "empty",
            "selected_story_points": 8,
            "recommended_story_points": 0,
            "recommended": [],
            "deferred": [high_rank, prerequisite],
            "fingerprint": _fingerprint("f"),
        },
    }
    context, page = _open_project_page(dashboard_harness, fake)
    try:
        capacity = page.get_by_label("Maximum story points")
        capacity.fill("6")
        recommendation = page.locator("[data-sprint-capacity-recommendation]")
        expect(recommendation).to_contain_text("5 of 6 points")
        expect(recommendation).to_contain_text("Keep selected")
        expect(recommendation).to_contain_text("Retain the prerequisite")
        expect(recommendation).to_contain_text("Defer")
        expect(recommendation).to_contain_text("Requires the larger prerequisite")
        recommendation.get_by_role("button", name="Dismiss").click()
        expect(
            recommendation.get_by_role("button", name="Apply capacity fit")
        ).to_have_count(0)
        assert fake.capacity_fit_requests == []

        capacity.fill("4")
        expect(recommendation).to_contain_text("No dependency-safe selection fits")
        expect(
            recommendation.get_by_role("button", name="Apply capacity fit")
        ).to_have_count(0)
        capacity.fill("6")
        recommendation.get_by_role("button", name="Apply capacity fit").click()

        if stale:
            expect(recommendation).to_contain_text("The selected scope changed")
            expect(
                recommendation.get_by_role("button", name="Apply capacity fit")
            ).to_have_count(0)
            assert len(fake.sprint_candidates) == 2  # noqa: PLR2004
        else:
            expect(page.locator("#sprint-capacity-fit-notice")).to_contain_text(
                "5 of 6 points selected. Confirm dependencies for the updated scope"
            )
            expect(
                page.get_by_role("button", name="Generate Sprint plan")
            ).to_have_count(0)
            assert fake.sprint_candidates == []
        assert len(fake.capacity_fit_requests) == 1
        assert archived["dependency_safe"] is True
        request = fake.capacity_fit_requests[0]
        assert request["expected_fingerprint"] == fingerprint
        assert request["max_story_points"] == 6  # noqa: PLR2004
        assert request["actor"] == "dashboard-ui"
        assert fake.delivery_requests == []
        assert fake.sprint_selection_requests == []
    finally:
        context.close()


def test_sprint_generation_posts_a_trimmed_named_team_override(
    dashboard_harness: DashboardHarness,
) -> None:
    """Transport only a meaningful, normalized named-Team override."""
    fake = _delivery_ready_fake([_sprint_generation_action()])
    _seed_progressive_stories(fake, 101, 102)
    candidate = cast("JsonObject", fake.stories[0])
    candidate["sprint_selection_state"] = "selected"
    candidate["dependency_safe"] = True
    candidate["sprint_candidate"] = True
    fake.sprint_candidates = [candidate]
    context, page = _open_project_page(dashboard_harness, fake)
    form = page.locator('[data-delivery-generation-form="record_sprint_plan"]')
    form.locator('[name="team_name"]').fill("  Delivery Team  ")
    form.locator('button[type="submit"]').click()

    expect(page.locator('[data-planning-review-card="sprint"]')).to_be_visible()
    expect(page.locator('[data-planning-review-card="sprint"]')).to_contain_text(
        "Delivery Team"
    )
    sprint_requests = [
        body for suffix, body in fake.delivery_requests if suffix == "/sprint/generate"
    ]
    assert len(sprint_requests) == 1
    assert sprint_requests[0]["team_name"] == "Delivery Team"
    assert sprint_requests[0]["selected_story_ids"] == [101]
    assert sprint_requests[0]["max_story_points"] == _SPRINT_CAPACITY_POINTS

    context.close()


def test_sprint_generation_blocks_torn_candidate_dependency_scope(
    dashboard_harness: DashboardHarness,
) -> None:
    """A stale candidate scope cannot expose or reach Sprint generation."""
    fake = _delivery_ready_fake([_sprint_generation_action()])
    _seed_progressive_stories(fake, 101, 102)
    current = cast("JsonObject", fake.stories[0])
    current["sprint_selection_state"] = "selected"
    current["dependency_safe"] = True
    current["sprint_candidate"] = True
    stale_candidate = dict(current)
    stale_candidate["selected_scope_fingerprint"] = _fingerprint("c")
    fake.sprint_candidates = [stale_candidate]

    context, page = _open_project_page(dashboard_harness, fake)

    expect(
        page.locator('[data-sprint-candidate-projection-error="true"]')
    ).to_be_visible()
    expect(
        page.locator('[data-delivery-generation-form="record_sprint_plan"]')
    ).not_to_be_attached()
    assert not [
        body for suffix, body in fake.delivery_requests if suffix == "/sprint/generate"
    ]

    context.close()


def test_sprint_generation_rejects_superseded_candidate_projection(
    dashboard_harness: DashboardHarness,
) -> None:
    """Reject a candidate row that contradicts its historical identity."""
    fake = _delivery_ready_fake([_sprint_generation_action()])
    _seed_progressive_stories(fake, 101, 102)
    current = cast("JsonObject", fake.stories[0])
    current["sprint_selection_state"] = "selected"
    current["dependency_safe"] = True
    current["sprint_candidate"] = True
    superseded_candidate = dict(current)
    superseded_candidate["is_superseded"] = True
    fake.sprint_candidates = [superseded_candidate]

    context, page = _open_project_page(dashboard_harness, fake)

    expect(
        page.locator('[data-sprint-candidate-projection-error="true"]')
    ).to_be_visible()
    expect(page.locator('[data-candidate-pool-section="true"]')).not_to_be_attached()
    expect(
        page.locator('[data-delivery-generation-form="record_sprint_plan"]')
    ).not_to_be_attached()

    context.close()


def _seed_progressive_stories(
    fake: FakeLifecycle,
    story1_id: int,
    story2_id: int,
) -> None:
    fake.backlog_candidate = {
        "backlog_items": [
            {"backlog_item_id": "PBI-000001", "requirement": "Spec workflow"},
            {"backlog_item_id": "PBI-000002", "requirement": "Story validation"},
            {"backlog_item_id": "PBI-000003", "requirement": "Sprint execution"},
        ]
    }
    story1: JsonObject = {
        "story_id": story1_id,
        "source_story_item_id": "US-001",
        "backlog_item_id": "PBI-000001",
        "status": "to_do",
        "story_points": 3,
        "rank": "0|hzzzzz:",
        "is_superseded": False,
        "structurally_eligible": True,
        "structural_eligibility_status": "eligible",
        "sprint_selection_state": "unselected",
        "sprint_selection_state_fingerprint": _fingerprint("a"),
        "selected_scope_fingerprint": _fingerprint("b"),
        "dependency_safe": False,
        "sprint_candidate": False,
        "content_accepted": True,
        "readiness_blockers": [],
        "validation_status": "validated",
        "validation_failures": [],
    }
    story2: JsonObject = {
        "story_id": story2_id,
        "source_story_item_id": "US-002",
        "backlog_item_id": "PBI-000002",
        "status": "to_do",
        "story_points": 5,
        "rank": "0|hzzzzz:1",
        "is_superseded": False,
        "structurally_eligible": True,
        "structural_eligibility_status": "eligible",
        "sprint_selection_state": "unselected",
        "sprint_selection_state_fingerprint": _fingerprint("c"),
        "selected_scope_fingerprint": _fingerprint("b"),
        "dependency_safe": False,
        "sprint_candidate": False,
        "content_accepted": True,
        "readiness_blockers": [],
        "validation_status": "validated",
        "validation_failures": [],
    }
    fake.stories = [story1, story2]
    fake.sprint_candidates = []
    fake.story_dependencies = [
        {
            "dependency_id": 1,
            "dependent_story_id": story1_id,
            "prerequisite_story_id": story2_id,
            "status": "proposed",
            "source": "story_writer",
            "confidence": "inferred",
            "reason": "US-001 requires external US-002 foundation",
        }
    ]


def _corrected_story_projection(story_id: int) -> JsonObject:
    """Build one row from accepted 4 + 7 + replacement-4 Story history."""
    is_superseded = story_id <= _CORRECTED_SUPERSEDED_STORY_COUNT
    is_replacement = story_id >= _CORRECTED_REPLACEMENT_FIRST_STORY_ID
    item_ordinal = ((story_id - 1) % _CORRECTED_SUPERSEDED_STORY_COUNT) + 1
    backlog_ordinal = 1 if is_superseded or is_replacement else story_id - 3
    return {
        "story_id": story_id,
        "source_story_item_id": f"US-{item_ordinal:03d}",
        "backlog_item_id": f"PBI-{backlog_ordinal:06d}",
        "status": "to_do",
        "story_points": 3,
        "rank": f"0|hzzzzz:{story_id:02d}",
        "is_superseded": is_superseded,
        "structurally_eligible": not is_superseded,
        "structural_eligibility_status": (
            "ineligible" if is_superseded else "eligible"
        ),
        "sprint_selection_state": "unselected",
        "sprint_selection_state_fingerprint": _fingerprint("a"),
        "selected_scope_fingerprint": _fingerprint("b"),
        "dependency_safe": False,
        "sprint_candidate": False,
        "content_accepted": not is_superseded,
        "readiness_blockers": ["STORY_SUPERSEDED"] if is_superseded else [],
        "validation_status": "failed" if is_superseded else "validated",
        "validation_failures": (
            [
                {
                    "code": "STORY_ITEM_BINDING_INVALID",
                    "message": "Historical Story item is no longer active.",
                }
            ]
            if is_superseded
            else []
        ),
    }


def test_corrected_story_set_dashboard_omits_superseded_history(
    dashboard_harness: DashboardHarness,
) -> None:
    """Render the 11 active Stories, not four retained historical ancestors."""
    fake = _delivery_ready_fake([])
    fake.stories = [_corrected_story_projection(story_id) for story_id in range(1, 16)]

    context, page = _open_project_page(dashboard_harness, fake)
    _select_workspace_stage(page, 7)

    readiness = page.locator('[data-story-readiness-section="true"]')
    expect(readiness).to_be_visible()
    expect(readiness).to_contain_text("11 accepted stories")
    assert (
        readiness.locator("[data-story-readiness-row]").count()
        == _CORRECTED_ACTIVE_STORY_COUNT
    )
    for story_id in range(1, 5):
        expect(
            readiness.locator(f'[data-story-readiness-row="{story_id}"]')
        ).not_to_be_attached()
    for story_id in range(12, 16):
        row = readiness.locator(f'[data-story-readiness-row="{story_id}"]')
        expect(row).to_be_visible()
        expect(row).to_contain_text("PBI-000001")
        expect(row).to_contain_text("Unselected")
        expect(row).to_contain_text("Dependencies not confirmed")
    expect(readiness).not_to_contain_text("STORY_ITEM_BINDING_INVALID")

    context.close()


def test_story_dashboard_locks_row_without_supersession_identity(
    dashboard_harness: DashboardHarness,
) -> None:
    """Fail closed when an active Story row omits its history discriminator."""
    fake = _delivery_ready_fake([])
    malformed = _corrected_story_projection(_CORRECTED_REPLACEMENT_FIRST_STORY_ID)
    malformed.pop("is_superseded")
    fake.stories = [malformed]

    context, page = _open_project_page(dashboard_harness, fake)
    _select_workspace_stage(page, 7)

    row = page.locator(
        f'[data-story-readiness-row="{_CORRECTED_REPLACEMENT_FIRST_STORY_ID}"]'
    )
    expect(row).to_be_visible()
    expect(row).to_contain_text("Story state unavailable")
    expect(row.locator("button")).to_be_disabled()

    context.close()


def test_story_dashboard_keeps_issue_188_stale_dependency_fail_closed(
    dashboard_harness: DashboardHarness,
) -> None:
    """Do not turn a retained historical prerequisite into a clean graph."""
    dependency_action: JsonObject = {
        "node_id": "planning.story_dependencies",
        "instance_key": None,
        "request_kind": "apply_story_dependencies",
        "endpoint": "story/dependencies/apply",
        "transport": "semantic",
    }
    fake = _delivery_ready_fake([dependency_action])
    fake.stories = [_corrected_story_projection(story_id) for story_id in range(1, 16)]
    active_story = cast("JsonObject", fake.stories[11])
    active_story["sprint_selection_state"] = "selected"
    fake.dependency_selected_story_ids = [_CORRECTED_REPLACEMENT_FIRST_STORY_ID]
    fake.dependency_selected_scope_fingerprint = _fingerprint("b")
    fake.story_dependencies = [
        {
            "dependency_id": 1,
            "dependent_story_id": _CORRECTED_REPLACEMENT_FIRST_STORY_ID,
            "prerequisite_story_id": 1,
            "status": "active",
            "source": "manual_review",
            "confidence": "reviewed",
            "reason": "Current work still points at historical Story #1.",
        }
    ]

    context, page = _open_project_page(dashboard_harness, fake)

    dependency_review = page.locator('[data-dependency-review-section="true"]')
    expect(dependency_review).to_be_visible()
    expect(dependency_review).to_contain_text(
        "Unavailable (current selected scope missing or malformed)"
    )
    expect(
        dependency_review.locator('[data-apply-dependencies="true"]')
    ).to_be_disabled()
    expect(
        page.locator('[data-delivery-generation-form="record_sprint_plan"]')
    ).not_to_be_attached()

    context.close()


def test_progressive_story_readiness_partial_refinement_to_sprint_planning(  # noqa: PLR0915
    dashboard_harness: DashboardHarness,
) -> None:
    """One selected Story advances while an accepted sibling stays outside scope."""
    story1_id, story2_id = 101, 102
    pbi3_action = _story_generation_action("backlog_item:PBI-000003")
    fake = _delivery_ready_fake(
        [
            pbi3_action,
            {
                "node_id": "planning.story_dependencies",
                "instance_key": None,
                "request_kind": "apply_story_dependencies",
                "endpoint": "story/dependencies/apply",
                "transport": "semantic",
            },
        ]
    )
    _seed_progressive_stories(fake, story1_id, story2_id)

    context, page = _open_project_page(dashboard_harness, fake)

    expect(
        page.locator('[data-delivery-action-instance="backlog_item:PBI-000003"]')
    ).to_be_visible()

    readiness = page.locator('[data-story-readiness-section="true"]')
    expect(readiness).to_be_visible()
    expect(readiness).to_contain_text("US-001")
    expect(readiness).to_contain_text("Structurally eligible")
    expect(readiness).to_contain_text("Unselected")
    expect(readiness).to_contain_text("US-002")
    expect(readiness).to_contain_text("exact Story identity")
    expect(readiness).to_contain_text("human Sprint selection")

    select_story1 = page.locator(
        f'[data-story-selection-id="{story1_id}"][data-story-selection-intent="select"]'
    )
    expect(select_story1).to_be_visible()
    select_story1.click()
    page.wait_for_timeout(_UI_SETTLE_MS)
    assert len(fake.sprint_selection_requests) == 1
    assert fake.sprint_selection_requests[0]["story_id"] == story1_id
    assert fake.sprint_selection_requests[0]["intent"] == "select"
    assert not [
        body for suffix, body in fake.delivery_requests if suffix == "/sprint/generate"
    ]

    expect(readiness).to_contain_text("Selected for Sprint")
    expect(readiness).to_contain_text("US-002")
    expect(readiness).to_contain_text("Unselected")
    focused_story_id = page.evaluate(
        """() => document.activeElement?.closest(
            '[data-story-readiness-row]'
        )?.dataset.storyReadinessRow ?? null"""
    )
    assert focused_story_id == str(story1_id)

    sprint_plan_action = _sprint_generation_action()
    fake.position_override = _delivery_position(
        [
            pbi3_action,
            {
                "node_id": "planning.story_dependencies",
                "instance_key": None,
                "request_kind": "apply_story_dependencies",
                "endpoint": "story/dependencies/apply",
                "transport": "semantic",
            },
            sprint_plan_action,
        ]
    )
    page.locator("#refresh-project").click()
    page.wait_for_timeout(_UI_SETTLE_MS)
    expect(page.locator("#workspace-stage-7")).to_contain_text("Viewing")
    _select_workspace_stage(page, 8)
    expect(
        page.locator('[data-sprint-candidate-projection-error="true"]')
    ).to_be_visible()
    expect(
        page.locator('[data-delivery-generation-form="record_sprint_plan"]')
    ).not_to_be_attached()
    assert not [
        body for suffix, body in fake.delivery_requests if suffix == "/sprint/generate"
    ]

    _select_workspace_stage(page, 7)
    dep_section = page.locator('[data-dependency-review-section="true"]')
    expect(dep_section).to_be_visible()
    expect(dep_section).to_contain_text("US-001")
    expect(dep_section).to_contain_text("US-002")
    expect(dep_section).to_contain_text("External/excluded prerequisite")

    confirm_dep_btn = page.locator('[data-apply-dependencies="true"]')
    expect(confirm_dep_btn).to_be_visible()
    confirm_dep_btn.click()
    page.wait_for_timeout(200)

    assert len(fake.dependency_apply_requests) == 1
    assert fake.dependency_apply_requests[0]["selected_story_ids"] == [story1_id]
    assert fake.dependency_apply_requests[0]["reviewed_edges"] == [
        {
            "dependent_story_id": story1_id,
            "prerequisite_story_id": story2_id,
            "reason": "US-001 requires external US-002 foundation",
        }
    ]

    page.locator("#refresh-project").click()
    page.wait_for_timeout(200)

    candidate_pool = page.locator('[data-candidate-pool-section="true"]')
    expect(candidate_pool).to_be_visible()
    expect(candidate_pool).to_contain_text("1 candidate ready")
    expect(candidate_pool).to_contain_text("US-001")
    expect(candidate_pool).not_to_contain_text("US-002")

    _select_workspace_stage(page, 8)
    sprint_form = page.locator('[data-delivery-generation-form="record_sprint_plan"]')
    expect(sprint_form).to_be_visible()

    _select_workspace_stage(page, 7)
    remove_story1 = page.locator(
        f'[data-story-selection-id="{story1_id}"][data-story-selection-intent="remove"]'
    )
    expect(remove_story1).to_be_visible()
    remove_story1.click()
    page.wait_for_timeout(200)
    assert len(fake.sprint_selection_requests) == _EXPECTED_REMOVE_SELECTION_REQUESTS
    defer_story1 = page.locator(
        f'[data-story-selection-id="{story1_id}"][data-story-selection-intent="defer"]'
    )
    expect(defer_story1).to_be_visible()
    defer_story1.click()
    page.wait_for_timeout(200)
    expect(readiness).to_contain_text("Deferred")
    reselect_story1 = page.locator(
        f'[data-story-selection-id="{story1_id}"][data-story-selection-intent="select"]'
    )
    expect(reselect_story1).to_be_visible()
    reselect_story1.click()
    page.wait_for_timeout(200)
    assert [request["intent"] for request in fake.sprint_selection_requests] == [
        "select",
        "remove",
        "defer",
        "select",
    ]

    expect(
        page.locator('[data-delivery-action-instance="backlog_item:PBI-000003"]')
    ).to_be_visible()

    assert not [
        body for suffix, body in fake.delivery_requests if suffix == "/sprint/generate"
    ]

    context.close()


def test_completed_sprint_next_scope_confirms_only_the_projected_future_story(
    dashboard_harness: DashboardHarness,
) -> None:
    """Historical selected intent cannot re-enter the next dependency submission."""
    completed_story_id, future_story_id = 101, 102
    fake = _delivery_ready_fake(
        [
            {
                "node_id": "planning.story_dependencies",
                "instance_key": None,
                "request_kind": "apply_story_dependencies",
                "endpoint": "story/dependencies/apply",
                "transport": "semantic",
            }
        ]
    )
    _seed_progressive_stories(fake, completed_story_id, future_story_id)
    completed = cast("JsonObject", fake.stories[0])
    completed["sprint_selection_state"] = "selected"
    fake.dependency_selected_story_ids = [future_story_id]
    fake.dependency_selected_scope_fingerprint = _fingerprint("b")

    context, page = _open_project_page(dashboard_harness, fake)
    page.locator(
        f'[data-story-selection-id="{future_story_id}"][data-story-selection-intent="select"]'
    ).click()
    page.wait_for_timeout(_UI_SETTLE_MS)

    confirm = page.locator('[data-apply-dependencies="true"]')
    expect(confirm).to_be_enabled()
    confirm.click()
    page.wait_for_timeout(_UI_SETTLE_MS)

    assert fake.sprint_selection_requests[0]["story_id"] == future_story_id
    assert fake.dependency_apply_requests[0]["selected_story_ids"] == [future_story_id]
    assert completed["sprint_selection_state"] == "selected"
    assert not [
        body for suffix, body in fake.delivery_requests if suffix == "/sprint/generate"
    ]

    context.close()


def test_story_stage_keeps_delivered_work_read_only_and_corrects_future_work(
    dashboard_harness: DashboardHarness,
) -> None:
    """Open the historical archive and the future Story correction dialog."""
    future = _story_correction_action("backlog_item:PBI-000002")
    fake = _delivery_ready_fake([future])
    _seed_progressive_stories(fake, 101, 102)
    delivered = cast("JsonObject", fake.stories[0])
    delivered.update({"status": "Done", "sprint_selection_state": "selected"})
    sibling = cast("JsonObject", fake.stories[1]) | {
        "story_id": 103,
        "source_story_item_id": "US-003",
        "backlog_item_id": "PBI-000001",
    }
    fake.stories.append(sibling)
    position = _non_contiguous_story_position(future, future)
    decisions = cast("list[JsonObject]", position["decisions"])
    reason = (
        "This Story set includes delivered work. Use a new Backlog item for changes."
    )
    decisions[0].update(
        {
            "instance_key": "backlog_item:PBI-000001",
            "category": "blocked",
            "reason_code": "STORY_REPLACEMENT_DELIVERED",
            "recommendation_kind": "required",
            "blockers": [{"code": "STORY_REPLACEMENT_DELIVERED", "message": reason}],
        }
    )
    position["_actions"] = [future]
    fake.position_override = position

    context, page = _open_project_page(dashboard_harness, fake)
    _select_workspace_stage(page, 7)
    archive = page.locator('[data-completed-stories-archive="true"]')
    archive.get_by_text("Completed Stories Archive (1 story)").click()
    expect(archive.get_by_text("PBI-000001")).to_be_visible()
    expect(page.locator('[data-story-selection-id="101"]')).to_have_count(0)
    expect(
        page.locator(
            '[data-story-selection-id="103"][data-story-selection-intent="select"]'
        )
    ).to_be_enabled()
    expect(
        page.get_by_role("button", name="Correct Stories for PBI-000001")
    ).to_have_count(0)
    expect(page.get_by_text(reason, exact=False).last).to_be_visible()
    page.get_by_role("button", name="Correct Stories for PBI-000002").click()
    expect(page.locator("#human-action-dialog")).to_be_visible()
    context.close()


def test_story_selection_stays_locked_through_409_until_current_projection_recovers(
    dashboard_harness: DashboardHarness,
) -> None:
    """A committed Story selection cannot be repeated after its reload conflicts."""
    fake = _delivery_ready_fake([])
    _seed_progressive_stories(fake, 101, 102)
    fake.story_reload_conflict = "Story authority projection conflicted."

    context, page = _open_project_page(dashboard_harness, fake)
    _select_workspace_stage(page, 7)
    page.locator(
        '[data-story-selection-id="101"][data-story-selection-intent="select"]'
    ).click()
    page.wait_for_timeout(_UI_SETTLE_MS)

    locked = page.locator(
        '[data-story-selection-id="101"][data-story-selection-intent="select"]'
    )
    expect(locked).to_be_disabled()
    expect(locked).to_have_attribute("aria-disabled", "true")
    expect(locked).to_have_attribute("aria-busy", "true")
    expect(page.locator("#project-error")).to_contain_text(
        "Story authority projection conflicted."
    )
    locked.evaluate("button => button.click()")
    page.wait_for_timeout(_UI_SETTLE_MS)
    assert len(fake.sprint_selection_requests) == 1

    fake.story_reload_conflict = None
    page.locator("#refresh-project").click()
    page.wait_for_timeout(_UI_SETTLE_MS)
    recovered = page.locator(
        '[data-story-selection-id="101"][data-story-selection-intent="remove"]'
    )
    expect(recovered).to_be_enabled()
    assert len(fake.sprint_selection_requests) == 1

    context.close()


def test_dependency_confirmation_stays_locked_when_authority_reload_fails(
    dashboard_harness: DashboardHarness,
) -> None:
    """A committed dependency review cannot be repeated on a stale projection."""
    fake = _delivery_ready_fake(
        [
            {
                "node_id": "planning.story_dependencies",
                "instance_key": None,
                "request_kind": "apply_story_dependencies",
                "endpoint": "story/dependencies/apply",
                "transport": "semantic",
            }
        ]
    )
    _seed_progressive_stories(fake, 101, 102)
    story = cast("JsonObject", fake.stories[0])
    story["sprint_selection_state"] = "selected"
    fake.dependency_reload_failure = "Dependency authority reload failed."

    context, page = _open_project_page(dashboard_harness, fake)
    confirm = page.locator('[data-apply-dependencies="true"]')
    expect(confirm).to_be_visible()
    confirm.click()
    page.wait_for_timeout(_UI_SETTLE_MS)

    expect(confirm).to_be_disabled()
    expect(confirm).to_have_attribute("aria-busy", "true")
    expect(page.locator("#project-error")).to_contain_text(
        "Dependency authority reload failed."
    )
    confirm.evaluate("button => button.click()")
    page.wait_for_timeout(_UI_SETTLE_MS)
    assert len(fake.dependency_apply_requests) == 1
    assert fake.api_errors

    fake.dependency_reload_failure = None
    page.locator("#refresh-project").click()
    page.wait_for_timeout(_UI_SETTLE_MS)
    refreshed_confirm = page.locator('[data-apply-dependencies="true"]')
    expect(refreshed_confirm).to_be_enabled()
    refreshed_confirm.click()
    page.wait_for_timeout(_UI_SETTLE_MS)
    assert len(fake.dependency_apply_requests) == _EXPECTED_RETRIED_DEPENDENCY_REQUESTS
    assert not [
        body for suffix, body in fake.delivery_requests if suffix == "/sprint/generate"
    ]

    context.close()


def test_dependency_confirmation_replacement_stays_locked_on_reload_conflict(
    dashboard_harness: DashboardHarness,
) -> None:
    """A 409 rerender cannot replace a committed control with an inert enabled one."""
    fake = _delivery_ready_fake(
        [
            {
                "node_id": "planning.story_dependencies",
                "instance_key": None,
                "request_kind": "apply_story_dependencies",
                "endpoint": "story/dependencies/apply",
                "transport": "semantic",
            }
        ]
    )
    _seed_progressive_stories(fake, 101, 102)
    story = cast("JsonObject", fake.stories[0])
    story["sprint_selection_state"] = "selected"
    fake.dependency_reload_conflict = "Dependency authority projection conflicted."

    context, page = _open_project_page(dashboard_harness, fake)
    page.locator('[data-apply-dependencies="true"]').click()
    page.wait_for_timeout(_UI_SETTLE_MS)

    replacement = page.locator('[data-apply-dependencies="true"]')
    expect(replacement).to_be_disabled()
    expect(replacement).to_have_attribute("aria-disabled", "true")
    expect(replacement).to_have_attribute("aria-busy", "true")
    expect(page.locator("#project-error")).to_contain_text(
        "Dependency authority projection conflicted."
    )
    replacement.evaluate("button => button.click()")
    page.wait_for_timeout(_UI_SETTLE_MS)
    assert len(fake.dependency_apply_requests) == 1

    fake.dependency_reload_conflict = None
    page.locator("#refresh-project").click()
    page.wait_for_timeout(_UI_SETTLE_MS)
    refreshed_confirm = page.locator('[data-apply-dependencies="true"]')
    expect(refreshed_confirm).to_be_enabled()
    refreshed_confirm.click()
    page.wait_for_timeout(_UI_SETTLE_MS)
    assert len(fake.dependency_apply_requests) == _EXPECTED_RETRIED_DEPENDENCY_REQUESTS

    context.close()


def test_dependency_submission_survives_manual_refresh_race(
    dashboard_harness: DashboardHarness,
) -> None:
    """A refresh begun while POST is pending cannot release its mutation token."""
    fake = _delivery_ready_fake(
        [
            {
                "node_id": "planning.story_dependencies",
                "instance_key": None,
                "request_kind": "apply_story_dependencies",
                "endpoint": "story/dependencies/apply",
                "transport": "semantic",
            }
        ]
    )
    _seed_progressive_stories(fake, 101, 102)
    story = cast("JsonObject", fake.stories[0])
    story["sprint_selection_state"] = "selected"

    context, page = _open_project_page(dashboard_harness, fake)
    page.evaluate(
        """() => {
            const originalFetch = window.fetch.bind(window);
            window.issue223DependencyRace = { requests: [], resolvers: [] };
            window.fetch = (input, init = {}) => {
                const url = String(input);
                if (url.endsWith('/story/dependencies/apply')
                        && init.method === 'POST') {
                    window.issue223DependencyRace.requests.push(JSON.parse(init.body));
                    return new Promise((resolve) => {
                        window.issue223DependencyRace.resolvers.push(resolve);
                    });
                }
                return originalFetch(input, init);
            };
        }"""
    )

    page.locator('[data-apply-dependencies="true"]').click()
    page.wait_for_function("window.issue223DependencyRace.requests.length === 1")
    page.locator("#refresh-project").click()
    expect(page.locator("#refresh-project")).to_be_enabled()

    replacement = page.locator('[data-apply-dependencies="true"]')
    submitting_snapshot = replacement.evaluate(
        """button => ({
            disabled: button.disabled,
            ariaDisabled: button.getAttribute('aria-disabled'),
            ariaBusy: button.getAttribute('aria-busy'),
            status: button.closest('[data-dependency-review-section]')
                .querySelector('[data-delivery-action-status="true"]').textContent,
        })"""
    )
    replacement.evaluate("button => button.click()")
    page.wait_for_timeout(_UI_SETTLE_MS)
    page.evaluate(
        """() => {
            const payload = JSON.stringify({
                status: 'success',
                data: { output: { recorded: true } },
            });
            for (const resolve of window.issue223DependencyRace.resolvers.splice(0)) {
                resolve(new Response(payload, {
                    status: 200,
                    headers: { 'Content-Type': 'application/json' },
                }));
            }
        }"""
    )
    page.wait_for_timeout(_UI_SETTLE_MS * 2)

    requests = page.evaluate("window.issue223DependencyRace.requests")
    assert submitting_snapshot == {
        "disabled": True,
        "ariaDisabled": "true",
        "ariaBusy": "true",
        "status": "Dependency review is being submitted; controls remain locked.",
    }
    assert len(requests) == 1
    assert len({request["idempotency_key"] for request in requests}) == 1
    expect(page.locator('[data-apply-dependencies="true"]')).to_be_enabled()

    context.close()


def test_progressive_story_readiness_failure_diagnostics_persist_on_reload(
    dashboard_harness: DashboardHarness,
) -> None:
    """Only stale operational evidence offers structural reconciliation."""
    story_id = 101
    pbi1_action = _story_generation_action("backlog_item:PBI-000001")
    fake = _delivery_ready_fake([pbi1_action])

    fake.backlog_candidate = {
        "backlog_items": [
            {
                "backlog_item_id": "PBI-000001",
                "requirement": "Specification authoring workflow",
            },
        ]
    }

    fake.stories = [
        {
            "story_id": story_id,
            "source_story_item_id": "US-001",
            "backlog_item_id": "PBI-000001",
            "status": "to_do",
            "story_points": 3,
            "rank": "0|hzzzzz:",
            "is_superseded": False,
            "structurally_eligible": False,
            "structural_eligibility_status": "stale",
            "sprint_selection_state": "selected",
            "sprint_selection_state_fingerprint": _fingerprint("d"),
            "selected_scope_fingerprint": _fingerprint("e"),
            "dependency_safe": False,
            "sprint_candidate": False,
            "content_accepted": True,
            "readiness_blockers": [],
            "validation_status": "validated",
            "validation_failures": [],
        }
    ]

    context, page = _open_project_page(dashboard_harness, fake)

    readiness_section = page.locator('[data-story-readiness-section="true"]')
    expect(readiness_section).to_be_visible()
    expect(readiness_section).to_contain_text("Structural evidence stale")
    expect(readiness_section).to_contain_text("Selected for Sprint")

    validate_button = page.locator(f'[data-story-structural-reconcile-id="{story_id}"]')
    expect(validate_button).to_have_text("Re-run structural checks")

    validate_button.click()
    page.wait_for_timeout(300)

    assert len(fake.structural_reconcile_requests) == 1
    assert fake.structural_reconcile_requests[0]["story_ids"] == [story_id]
    expect(readiness_section).to_contain_text("Selected for Sprint")
    assert not [
        body for suffix, body in fake.delivery_requests if suffix == "/sprint/generate"
    ]

    context.close()


def test_story_review_disables_acceptance_when_required_evidence_is_malformed(
    dashboard_harness: DashboardHarness,
) -> None:
    """Verify incomplete Story evidence disables acceptance."""
    action_pbi2 = _story_generation_action("backlog_item:PBI-000002")
    action_pbi4 = _story_generation_action("backlog_item:PBI-000004")
    actions = [action_pbi2, action_pbi4]

    fake = _delivery_ready_fake(actions)
    fake.position_override = _non_contiguous_story_position(action_pbi2, action_pbi4)
    fake.story_pending_override = _non_contiguous_story_pending()
    # Missing invest_assessment
    fake.planning_review_overrides["/story/reviews"] = {
        "items": [_story_review("backlog_item:PBI-000003", invest_assessment={})]
    }

    context, page = _open_project_page(dashboard_harness, fake)

    review_card = page.locator('[data-planning-review-card="story"]')
    expect(review_card).to_be_visible()
    expect(review_card).to_contain_text("Story review for PBI-000003")

    # Visible evidence error banner
    error_banner = review_card.locator('[data-review-error="invalid-story-evidence"]')
    expect(error_banner).to_be_visible()
    expect(error_banner).to_contain_text(
        "Story proposal cannot be accepted: required INVEST, sizing, or ordering "
        "evidence is missing or malformed. Acceptance is disabled."
    )

    # Incomplete INVEST assessment section rendered
    invalid_invest = review_card.locator('[data-invest-assessment="invalid"]')
    expect(invalid_invest).to_be_visible()
    expect(invalid_invest).to_contain_text("Quality Assessment Incomplete")

    # Accept button is disabled
    accept_btn = review_card.locator(
        '[data-planning-review="story"][data-review-decision="accepted"]'
    )
    expect(accept_btn).to_be_disabled()

    # Request changes and Reject buttons remain enabled
    changes_btn = review_card.locator(
        '[data-planning-review="story"][data-review-decision="feedback"]'
    )
    expect(changes_btn).to_be_enabled()
    reject_btn = review_card.locator(
        '[data-planning-review="story"][data-review-decision="rejected"]'
    )
    expect(reject_btn).to_be_enabled()

    context.close()


def test_story_review_disables_acceptance_for_exact_authoring_sentinels(
    dashboard_harness: DashboardHarness,
) -> None:
    """Block the exact three-Story issue #229 candidate in a real browser."""
    action = _story_generation_action("backlog_item:PBI-000003")
    fake = _delivery_ready_fake([action])
    review = _story_review("backlog_item:PBI-000003")
    review_data = cast("JsonObject", review["review"])
    candidate = cast("JsonObject", review_data["candidate"])
    candidate["story_items"] = []
    candidate["is_complete"] = False
    review_data["candidate_available"] = False
    review_data["invalid_fields"] = [
        "story_items[2].story_title",
        "story_items[2].invest_assessment.independent.rationale",
        "story_items[2].invest_assessment.testable.evidence",
    ]
    fake.planning_review_overrides["/story/reviews"] = {"items": [review]}

    context, page = _open_project_page(dashboard_harness, fake)

    review_card = page.locator('[data-planning-review-card="story"]')
    expect(review_card).to_be_visible()
    banner = review_card.locator('[data-review-error="invalid-story-evidence"]')
    expect(banner).to_be_visible()
    expect(banner).to_contain_text("story_items[2].story_title")
    expect(banner).to_contain_text(
        "story_items[2].invest_assessment.independent.rationale"
    )
    expect(banner).to_contain_text("story_items[2].invest_assessment.testable.evidence")
    expect(
        review_card.locator(
            '[data-planning-review="story"][data-review-decision="accepted"]'
        )
    ).to_be_disabled()
    expect(
        review_card.locator(
            '[data-planning-review="story"][data-review-decision="feedback"]'
        )
    ).to_be_enabled()
    expect(
        review_card.locator(
            '[data-planning-review="story"][data-review-decision="rejected"]'
        )
    ).to_be_enabled()

    context.close()


def _defer_issue_213_correction(page: Page) -> None:
    """Hold only the Backlog correction POST in the browser, never the route."""
    page.evaluate(
        """(projectId) => {
            const originalFetch = window.fetch.bind(window);
            window.issue213CorrectionRequests = [];
            window.resolveIssue213Correction = null;
            window.fetch = (input, init = {}) => {
                const requestUrl = new URL(
                    input instanceof Request ? input.url : String(input),
                    window.location.href,
                );
                const correctionPath =
                    `/api/projects/${projectId}/backlog/generate`;
                if (requestUrl.origin === window.location.origin
                        && requestUrl.pathname === correctionPath
                        && requestUrl.search === ''
                        && init.method === 'POST') {
                    window.issue213CorrectionRequests.push({
                        headers: Object.fromEntries(new Headers(init.headers)),
                    });
                    return new Promise((resolve) => {
                        window.resolveIssue213Correction = (response) => {
                            window.resolveIssue213Correction = null;
                            resolve(new Response(JSON.stringify(response.body), {
                                status: response.status,
                                headers: { 'Content-Type': 'application/json' },
                            }));
                        };
                    });
                }
                return originalFetch(input, init);
            };
        }""",
        _PROJECT_ID,
    )


def _assert_issue_213_feedback(page: Page, *, status: str) -> Locator:
    continuation = page.locator('[data-backlog-feedback-continuation="true"]')
    expect(continuation).to_be_visible()
    expect(continuation).to_contain_text(status)
    expect(continuation).to_contain_text("Backlog candidate v1 (#7)")
    expect(continuation).to_contain_text("Keep the retry boundary visible.")
    expect(continuation).to_contain_text("Priority")
    expect(continuation).to_contain_text("high")
    expect(continuation).to_contain_text("Value driver")
    expect(continuation).to_contain_text("operator confidence")
    expect(continuation).to_contain_text("Estimated effort")
    expect(continuation).to_contain_text("small")
    expect(continuation).to_contain_text("Justification")
    expect(continuation).to_contain_text("The correction state must survive reload.")
    expect(continuation).to_contain_text("Show the retry boundary.")
    correction = continuation.locator('[data-backlog-correction-action="true"]')
    if "in progress" in status:
        expect(correction).not_to_be_attached()
    else:
        expect(correction).to_be_visible()
        action = correction.locator('button[data-direct-action="record_backlog_draft"]')
        expect(action).to_be_enabled()
        expect(action).to_contain_text("Regenerate Backlog from feedback")
    return continuation


def _request_issue_213_feedback(page: Page) -> None:
    page.locator(
        '[data-planning-review="backlog"][data-review-decision="feedback"]'
    ).click()
    page.locator("#human-action-rationale").fill("Show the retry boundary.")
    page.locator("#human-action-submit").dblclick()
    expect(page.locator("#human-action-dialog")).not_to_be_visible()


def _assert_focus(page: Page, selector: str) -> None:
    assert (
        page.locator(selector).evaluate("element => element === document.activeElement")
        is True
    )


def _assert_issue_213_deferred_endpoint_is_exact(page: Page) -> None:
    """Prove wrong project and prefix POSTs cannot consume the deferred slot."""
    intercepted = page.evaluate(
        f"""() => {{
            const init = {{ method: 'POST', body: JSON.stringify({{}}) }};
            const wrongPrefix =
                '/wrong-api/projects/{_PROJECT_ID}/backlog/generate';
            void window.fetch('/api/projects/{_PROJECT_ID + 1}/backlog/generate', init);
            void window.fetch(wrongPrefix, init);
            return window.issue213CorrectionRequests.length;
        }}"""
    )
    assert intercepted == 0


def _assert_issue_213_corrected_pending(page: Page) -> Locator:
    """Verify corrected review authority has no residual Feedback controls."""
    corrected = page.locator('[data-planning-review-card="backlog"]')
    expect(corrected).to_be_visible()
    expect(corrected).to_contain_text(
        "Corrected Backlog candidate v2 (#8), replacing #7"
    )
    expect(
        corrected.locator(
            '[data-planning-review="backlog"][data-review-decision="accepted"]'
        )
    ).to_be_enabled()
    expect(
        page.locator('[data-backlog-feedback-continuation="true"]')
    ).not_to_be_attached()
    expect(page.locator('[data-backlog-correction-action="true"]')).not_to_be_attached()
    return corrected


def test_issue_213_feedback_context_survives_refresh_and_new_tab(
    dashboard_harness: DashboardHarness,
) -> None:
    """Rebuild durable Feedback context without leaking initiating-tab focus."""
    fake = BacklogFeedbackLifecycle(repositories={})
    context, page = _open_project_page(dashboard_harness, fake)

    _request_issue_213_feedback(page)
    assert len(fake.review_requests) == 1
    continuation = _assert_issue_213_feedback(
        page,
        status="Backlog Feedback recorded",
    )
    correction = page.locator('[data-backlog-correction-action="true"]')
    expect(correction).to_contain_text("Regenerate Backlog from feedback")
    _assert_focus(page, '[data-backlog-correction-action="true"]')

    _defer_issue_213_correction(page)
    _assert_issue_213_deferred_endpoint_is_exact(page)

    page.locator("#refresh-project").click()
    _assert_issue_213_feedback(page, status="Backlog Feedback recorded")

    second = context.new_page()
    second.goto(
        f"{dashboard_harness.url}/project.html?id={_PROJECT_ID}",
        wait_until="networkidle",
    )
    _assert_issue_213_feedback(second, status="Backlog Feedback recorded")
    assert (
        second.evaluate(
            """() => !document.activeElement?.matches(
            '[data-backlog-correction-action="true"], '
            + '[data-backlog-feedback-continuation="true"]'
        )"""
        )
        is True
    )
    assert len(fake.api_errors) == 1
    assert fake.api_errors[0].startswith(
        "Unexpected API path: /api/projects/2/backlog/generate"
    )
    assert continuation.is_visible()
    context.close()


def _assert_issue_213_active_duplicate(
    context: BrowserContext,
    page: Page,
    fake: BacklogFeedbackLifecycle,
    dashboard_harness: DashboardHarness,
) -> None:
    """Verify active state reconstructs and rejects an extra provider entry."""
    page.locator("#refresh-project").click()
    _assert_issue_213_feedback(page, status=_ISSUE_213_ACTIVE_STATUS)
    expect(page.locator('[data-backlog-correction-action="true"]')).not_to_be_attached()

    second = context.new_page()
    second.goto(
        f"{dashboard_harness.url}/project.html?id={_PROJECT_ID}",
        wait_until="networkidle",
    )
    _select_workspace_stage(second, 5)
    _assert_issue_213_feedback(second, status=_ISSUE_213_ACTIVE_STATUS)
    duplicate = second.evaluate(
        f"""async () => {{
            const url = '/api/projects/{_PROJECT_ID}/backlog/generate';
            const response = await fetch(url, {{
                method: 'POST',
                headers: {{ 'Content-Type': 'application/json' }},
                body: JSON.stringify({{
                    actor: 'dashboard-ui', idempotency_key: 'dashboard-duplicate',
                }}),
            }});
            return {{ status: response.status, body: await response.json() }};
        }}"""
    )
    assert duplicate == {
        "status": _HTTP_CONFLICT,
        "body": {
            "detail": {
                "error": {
                    "code": "TRANSITION_NOT_AVAILABLE",
                    "message": "A Backlog correction is already active.",
                }
            }
        },
    }
    assert fake.provider_entry_count == 1
    expect(
        second.locator('[data-backlog-correction-action="true"]')
    ).not_to_be_attached()
    second.reload(wait_until="networkidle")
    _assert_issue_213_feedback(second, status=_ISSUE_213_ACTIVE_STATUS)
    assert fake.provider_entry_count == 1


def test_issue_213_active_failure_and_expiry_are_durable(
    dashboard_harness: DashboardHarness,
) -> None:
    """Retain durable active, failed, and expired Feedback recovery state."""
    fake = BacklogFeedbackLifecycle(repositories={})
    context, page = _open_project_page(dashboard_harness, fake)
    _request_issue_213_feedback(page)
    _defer_issue_213_correction(page)

    original = page.locator('[data-backlog-correction-action="true"] button')
    original_element = original.element_handle()
    assert original_element is not None
    original.click()
    page.wait_for_function("window.resolveIssue213Correction !== null")
    expect(original).to_be_disabled()
    expect(original).to_have_attribute("aria-busy", "true")
    expect(original).to_contain_text("Regenerating Backlog from feedback...")
    assert page.evaluate("window.issue213CorrectionRequests.length") == 1
    fake.begin_correction()
    assert fake.provider_entry_count == 1

    _assert_issue_213_active_duplicate(context, page, fake, dashboard_harness)

    fake.correction_state = "failed-retry"
    page.evaluate(
        """window.resolveIssue213Correction({
            status: 409,
            body: { detail: { error: {
                code: 'EXTERNAL_EXECUTION_FAILED',
                message: 'The Backlog correction provider failed.',
            } } },
        })"""
    )
    _assert_issue_213_feedback(
        page,
        status=_ISSUE_213_FAILED_STATUS,
    )
    retry = page.locator('[data-backlog-correction-action="true"] button')
    expect(retry).to_be_enabled()
    _assert_focus(page, '[data-backlog-correction-action="true"]')
    assert original_element.evaluate("element => element.disabled") is True
    assert original_element.evaluate("element => element.isConnected") is False

    page.reload(wait_until="networkidle")
    _assert_issue_213_feedback(
        page,
        status=_ISSUE_213_FAILED_STATUS,
    )
    expect(
        page.locator('[data-backlog-correction-action="true"] button')
    ).to_be_enabled()
    third = context.new_page()
    third.goto(
        f"{dashboard_harness.url}/project.html?id={_PROJECT_ID}",
        wait_until="networkidle",
    )
    _assert_issue_213_feedback(
        third,
        status=_ISSUE_213_FAILED_STATUS,
    )
    expect(
        third.locator('[data-backlog-correction-action="true"] button')
    ).to_be_enabled()

    _defer_issue_213_correction(page)
    retry = page.locator('[data-backlog-correction-action="true"] button')
    retry.click()
    page.wait_for_function("window.resolveIssue213Correction !== null")
    fake.begin_correction()
    fake.correction_state = "expired-recovery"
    page.reload(wait_until="networkidle")
    _assert_issue_213_feedback(
        page,
        status=_ISSUE_213_EXPIRED_STATUS,
    )
    expect(
        page.locator('[data-backlog-correction-action="true"] button')
    ).to_be_enabled()
    fourth = context.new_page()
    fourth.goto(
        f"{dashboard_harness.url}/project.html?id={_PROJECT_ID}",
        wait_until="networkidle",
    )
    _assert_issue_213_feedback(
        fourth,
        status=_ISSUE_213_EXPIRED_STATUS,
    )
    expect(
        fourth.locator('[data-backlog-correction-action="true"] button')
    ).to_be_enabled()
    assert fake.api_errors == []
    context.close()


def test_issue_213_correction_reconciles_stale_and_successful_outcomes(
    dashboard_harness: DashboardHarness,
) -> None:
    """Discard stale actions only after authority and retain success uncertainty."""
    fake = BacklogFeedbackLifecycle(repositories={})
    context, page = _open_project_page(dashboard_harness, fake)
    _request_issue_213_feedback(page)
    _defer_issue_213_correction(page)

    stale = page.locator('[data-backlog-correction-action="true"] button')
    stale_element = stale.element_handle()
    assert stale_element is not None
    stale.click()
    page.wait_for_function("window.resolveIssue213Correction !== null")
    fake.correction_state = "replacement"
    page.evaluate(
        """window.resolveIssue213Correction({
            status: 409,
            body: { detail: { error: {
                code: 'STALE_POSITION',
                message: 'The Backlog correction action was replaced.',
            } } },
        })"""
    )
    replacement = page.locator('[data-backlog-correction-action="true"] button')
    expect(replacement).to_be_enabled()
    _assert_focus(page, '[data-backlog-correction-action="true"]')
    assert stale_element.evaluate("element => element.isConnected") is False

    _defer_issue_213_correction(page)
    replacement = page.locator('[data-backlog-correction-action="true"] button')
    replacement.click()
    page.wait_for_function("window.resolveIssue213Correction !== null")
    fake.begin_correction()
    fake.correction_state = "success"
    fake.backlog_read_failures = 1
    page.evaluate(
        """window.resolveIssue213Correction({
            status: 200,
            body: { status: 'success', data: { output: { recorded: true } } },
        })"""
    )
    expect(page.locator("#project-error")).to_contain_text(
        "The authoritative Backlog projection is temporarily unavailable."
    )
    expect(
        page.locator('[data-backlog-correction-action="true"] button')
    ).not_to_be_attached()
    expect(replacement).not_to_be_attached()

    page.locator("#refresh-project").click()
    _assert_issue_213_corrected_pending(page)
    _assert_focus(page, '[data-planning-review-card="backlog"]')

    page.reload(wait_until="networkidle")
    _assert_issue_213_corrected_pending(page)
    second = context.new_page()
    second.goto(
        f"{dashboard_harness.url}/project.html?id={_PROJECT_ID}",
        wait_until="networkidle",
    )
    _assert_issue_213_corrected_pending(second)
    assert fake.api_errors == []
    context.close()


@pytest.mark.parametrize("viewport_width", [1280, 390])
def test_story_readiness_renders_distinct_sibling_story_content(
    dashboard_harness: DashboardHarness,
    viewport_width: int,
) -> None:
    """Preserve distinct accepted text and whitespace at desktop and mobile widths."""
    accepted_title: str = "  Parse comma separated numbers\t "
    accepted_statement: str = (
        "\nAs a user, I want comma parsing so that totals compute.\n"
    )
    accepted_criterion: str = "  Returns sum for 1,2\n  " + "X" * 160 + "\t "
    fake = _delivery_ready_fake([])
    fake.backlog_candidate = {
        "backlog_items": [
            {
                "backlog_item_id": "PBI-000001",
                "requirement": "Calculate operations for strings",
            },
        ]
    }
    story_1: JsonObject = {
        "story_id": 101,
        "source_story_item_id": "US-001",
        "backlog_item_id": "PBI-000001",
        "title": accepted_title,
        "statement": accepted_statement,
        "description": accepted_statement,
        "acceptance_criteria": [
            accepted_criterion,
            "Returns 0 for empty string",
        ],
        "content_status": "consistent",
        "content_error": None,
        "status": "to_do",
        "story_points": 3,
        "rank": "0|hzzzzz:01",
        "is_superseded": False,
        "structurally_eligible": True,
        "structural_eligibility_status": "eligible",
        "sprint_selection_state": "unselected",
        "sprint_selection_state_fingerprint": _fingerprint("a"),
        "selected_scope_fingerprint": _fingerprint("b"),
        "dependency_safe": False,
        "sprint_candidate": False,
        "content_accepted": True,
        "readiness_blockers": [],
        "validation_status": "validated",
        "validation_failures": [],
    }
    story_2: JsonObject = {
        "story_id": 102,
        "source_story_item_id": "US-002",
        "backlog_item_id": "PBI-000001",
        "title": "Support custom delimiters",
        "statement": "As a user, I want custom delimiters so that semicolons work.",
        "description": "As a user, I want custom delimiters so that semicolons work.",
        "acceptance_criteria": [
            "Handles //;\\n1;2 delimiter syntax",
        ],
        "content_status": "consistent",
        "content_error": None,
        "status": "to_do",
        "story_points": 5,
        "rank": "0|hzzzzz:02",
        "is_superseded": False,
        "structurally_eligible": True,
        "structural_eligibility_status": "eligible",
        "sprint_selection_state": "unselected",
        "sprint_selection_state_fingerprint": _fingerprint("c"),
        "selected_scope_fingerprint": _fingerprint("b"),
        "dependency_safe": False,
        "sprint_candidate": False,
        "content_accepted": True,
        "readiness_blockers": [],
        "validation_status": "validated",
        "validation_failures": [],
    }
    fake.stories = [story_1, story_2]

    context, page = _open_project_page(dashboard_harness, fake)
    page.set_viewport_size({"width": viewport_width, "height": 900})
    _select_workspace_stage(page, 7)

    readiness = page.locator('[data-story-readiness-section="true"]')
    expect(readiness).to_be_visible()

    row_1 = readiness.locator('[data-story-readiness-row="101"]')
    row_2 = readiness.locator('[data-story-readiness-row="102"]')
    expect(row_1).to_be_visible()
    expect(row_2).to_be_visible()

    # Story identifiers and parent PBI
    expect(row_1).to_contain_text("US-001")
    expect(row_1).to_contain_text("PBI-000001")
    expect(row_2).to_contain_text("US-002")
    expect(row_2).to_contain_text("PBI-000001")

    # Distinct titles and statements rendered in each row
    expect(row_1).to_contain_text("Parse comma separated numbers")
    expect(row_1).to_contain_text(
        "As a user, I want comma parsing so that totals compute."
    )
    expect(row_2).to_contain_text("Support custom delimiters")
    expect(row_2).to_contain_text(
        "As a user, I want custom delimiters so that semicolons work."
    )

    # Distinct titles not swapped
    expect(row_1).not_to_contain_text("Support custom delimiters")
    expect(row_2).not_to_contain_text("Parse comma separated numbers")

    # Retained parent requirement is labeled as parent context,
    # not standalone story description
    expect(row_1).to_contain_text("Parent Backlog context")
    expect(row_2).to_contain_text("Parent Backlog context")

    # Acceptance criteria accessible via expandable details
    details_1 = row_1.locator('[data-story-criteria-details="true"]')
    expect(details_1).to_be_visible()
    expect(details_1).to_contain_text("Returns sum for 1,2")
    expect(details_1).to_contain_text("Returns 0 for empty string")

    details_2 = row_2.locator('[data-story-criteria-details="true"]')
    expect(details_2).to_be_visible()
    expect(details_2).to_contain_text("Handles //;\\n1;2 delimiter syntax")

    # Selection controls operational
    expect(
        row_1.locator('button[data-story-selection-intent="select"]')
    ).to_be_enabled()
    expect(
        row_2.locator('button[data-story-selection-intent="select"]')
    ).to_be_enabled()

    # Expand acceptance criteria accordion and capture visual evidence
    row_1.locator('[data-story-criteria-details="true"] summary').click()
    expect(row_1.locator('[data-story-criteria-details="true"] ul')).to_be_visible()
    for locator, accepted_text in (
        (row_1.locator('[data-story-title="true"]'), accepted_title),
        (row_1.locator('[data-story-statement="true"]'), accepted_statement),
        (details_1.locator("li").first, accepted_criterion),
    ):
        expect(locator).to_have_css("white-space", "pre-wrap")
        assert locator.text_content() == accepted_text
        assert locator.evaluate(
            "element => element.scrollWidth <= element.clientWidth + 1"
        )
    screenshot_path = Path(tempfile.gettempdir()) / "story_readiness_panel.png"
    readiness.screenshot(path=str(screenshot_path))

    context.close()


def test_story_readiness_explicitly_reports_missing_content(
    dashboard_harness: DashboardHarness,
) -> None:
    """Report missing Story content explicitly without substituting parent wording."""
    fake = _delivery_ready_fake([])
    fake.backlog_candidate = {
        "backlog_items": [
            {
                "backlog_item_id": "PBI-000001",
                "requirement": "Parent requirement text",
            },
        ]
    }
    missing_story: JsonObject = {
        "story_id": 105,
        "source_story_item_id": "US-005",
        "backlog_item_id": "PBI-000001",
        "title": None,
        "statement": None,
        "description": None,
        "acceptance_criteria": None,
        "content_status": "missing",
        "content_error": "Accepted Story content is missing from the database.",
        "status": "to_do",
        "story_points": 3,
        "rank": "0|hzzzzz:05",
        "is_superseded": False,
        "structurally_eligible": True,
        "structural_eligibility_status": "eligible",
        "sprint_selection_state": "unselected",
        "sprint_selection_state_fingerprint": _fingerprint("a"),
        "selected_scope_fingerprint": _fingerprint("b"),
        "dependency_safe": False,
        "sprint_candidate": False,
        "content_accepted": False,
        "readiness_blockers": [],
        "validation_status": "validated",
        "validation_failures": [],
    }
    fake.stories = [missing_story]

    context, page = _open_project_page(dashboard_harness, fake)
    _select_workspace_stage(page, 7)

    row = page.locator('[data-story-readiness-row="105"]')
    expect(row).to_be_visible()
    expect(row.locator('[data-story-content-error="true"]')).to_be_visible()
    expect(row).to_contain_text("Accepted Story content is missing from the database.")
    # Controls remain preserved
    expect(row.locator('button[data-story-selection-intent="select"]')).to_be_enabled()

    context.close()


def _issue_271_accepted_roadmap() -> JsonObject:
    """Keep five ordered milestones and exact Backlog membership in a UI fixture."""
    releases: list[JsonValue] = [
        {
            "release_name": f"Milestone {number}",
            "theme": f"Stored theme {number}",
            "focus_area": "User Value",
            "reasoning": f"Stored delivery reason {number}",
            "backlog_items": [
                {
                    "backlog_item_id": f"PBI-{number:06d}",
                    "requirement": f"Deliverable {number}",
                    "priority": number,
                    "specification_evidence": [],
                }
            ],
        }
        for number in range(1, 6)
    ]
    return {
        "state": "accepted",
        "project_id": _PROJECT_ID,
        "phase": "roadmap",
        "lineage": {
            "backlog": {
                "backlog_artifact_id": 41,
                "backlog_artifact_fingerprint": _fingerprint("b"),
            }
        },
        "roadmap": {
            "roadmap_artifact_id": 51,
            "artifact_fingerprint": _fingerprint("a"),
            "version_number": 1,
            "roadmap_summary": "Five accepted milestones in their stored order.",
            "roadmap_releases": releases,
            "is_complete": True,
            "clarifying_questions": [],
        },
        "acceptance": {"state": "accepted", "reviewer": "Fixture reviewer"},
        "progress": {"state": "unavailable"},
        "milestone_completion": "not_established",
    }


def _issue_271_fake(*, accepted: bool, pending: bool) -> FakeLifecycle:
    """Offer accepted content independently from a pending revision or action."""
    fake = _delivery_ready_fake([])
    fake.backlog_accepted = True
    fake.position_override = _delivery_position([])
    fake.position_override["decisions"] = [
        {
            "node_id": "planning.backlog.generate",
            "category": "blocked",
            "reason_code": "BACKLOG_CORRECTION_UNAVAILABLE",
            "reason": "Guided Backlog correction is unavailable during Sprint work.",
            "fact_references": [],
        }
    ]
    if accepted:
        fake.accepted_roadmap_override = _issue_271_accepted_roadmap()
    if pending:
        candidate = cast("JsonObject", _issue_271_accepted_roadmap()["roadmap"])
        candidate["roadmap_artifact_id"] = 52
        candidate["artifact_fingerprint"] = _fingerprint("c")
        candidate["roadmap_summary"] = "Pending revision needs a separate review."
        fake.roadmap_candidate = candidate
    return fake


@pytest.mark.parametrize("pending", [False, True])
def test_issue_271_accepted_milestones_survive_review_absence_and_refresh(
    dashboard_harness: DashboardHarness,
    tmp_path: Path,
    pending: bool,
) -> None:
    """Keep milestone details collapsed until opened and preserve that choice."""
    fake = _issue_271_fake(accepted=True, pending=pending)
    before = json.dumps(fake.accepted_roadmap_override, sort_keys=True)
    context, page = _open_project_page(dashboard_harness, fake)
    try:
        _select_workspace_stage(page, 6)
        accepted = page.locator('[data-accepted-roadmap="accepted"]')
        expect(accepted).to_be_visible()
        milestones = accepted.locator("details[data-roadmap-milestone]")
        expect(milestones).to_have_count(5)
        expect(accepted.locator("details[open]")).to_have_count(0)
        expect(accepted).to_contain_text("Five accepted milestones")
        expect(accepted).to_contain_text("Roadmap #51")
        for number in range(1, 6):
            milestone = milestones.nth(number - 1)
            expect(milestone.locator("summary")).to_contain_text(f"Milestone {number}")
            expect(
                milestone.get_by_text(f"Deliverable {number}", exact=True)
            ).to_be_hidden()
            expect(milestone).to_contain_text(f"PBI-{number:06d}")
        page.screenshot(path=str(tmp_path / "roadmap-milestones-collapsed.png"))
        second = milestones.nth(1)
        second.locator("summary").click()
        expect(accepted.locator("details[open]")).to_have_count(1)
        expect(second.get_by_text("Deliverable 2", exact=True)).to_be_visible()
        expect(second).to_contain_text("Stored delivery reason 2")
        expect(accepted).not_to_contain_text("Pending revision")
        pending_card = page.locator('[data-planning-review-card="roadmap"]')
        expect(pending_card).to_have_count(1 if pending else 0)
        if pending:
            expect(pending_card).to_contain_text("Pending revision")
            expect(
                pending_card.get_by_role("button", name="Accept", exact=True)
            ).to_be_visible()
            expect(
                pending_card.get_by_role("button", name="Request changes")
            ).to_be_visible()
            expect(
                pending_card.get_by_role("button", name="Reject", exact=True)
            ).to_be_visible()
        page.locator("#refresh-project").click()
        expect(page.locator("#refresh-project")).to_be_enabled()
        expect(page.locator("#workspace-stage-6")).to_contain_text("Viewing")
        expect(accepted).to_be_visible()
        expect(accepted.locator("details[open]")).to_have_count(1)
        expect(second.get_by_text("Deliverable 2", exact=True)).to_be_visible()
        expect(page.locator("#delivery-panel")).not_to_contain_text(
            "Guided Backlog correction"
        )
        page.screenshot(
            path=str(tmp_path / "issue-271-accepted-roadmap.png"), full_page=True
        )
        assert json.dumps(fake.accepted_roadmap_override, sort_keys=True) == before
        assert fake.delivery_requests == []
        assert fake.specification_source_registrations == []
        assert fake.api_errors == []
    finally:
        context.close()


def test_accepted_roadmap_revision_starts_with_collapsed_milestones(
    dashboard_harness: DashboardHarness,
) -> None:
    """An opened milestone must not leak into a newly accepted Roadmap revision."""
    fake = _issue_271_fake(accepted=True, pending=False)
    context, page = _open_project_page(dashboard_harness, fake)
    try:
        _select_workspace_stage(page, 6)
        accepted = page.locator('[data-accepted-roadmap="accepted"]')
        first = accepted.locator("details[data-roadmap-milestone]").first
        first.locator("summary").click()
        expect(first.get_by_text("Deliverable 1", exact=True)).to_be_visible()
        _select_workspace_stage(page, 5)
        _select_workspace_stage(page, 6)
        expect(first.get_by_text("Deliverable 1", exact=True)).to_be_visible()
        first.locator("summary").focus()
        first.locator("summary").press("Enter")
        expect(accepted.locator("details[open]")).to_have_count(0)
        page.locator("#refresh-project").click()
        expect(page.locator("#refresh-project")).to_be_enabled()
        expect(accepted.locator("details[open]")).to_have_count(0)
        first.locator("summary").press("Space")
        expect(first.get_by_text("Deliverable 1", exact=True)).to_be_visible()
        revision = _issue_271_accepted_roadmap()
        roadmap = cast("JsonObject", revision["roadmap"])
        roadmap["roadmap_artifact_id"] = 52
        roadmap["artifact_fingerprint"] = _fingerprint("c")
        fake.accepted_roadmap_override = revision
        page.locator("#refresh-project").click()
        expect(page.locator("#refresh-project")).to_be_enabled()
        expect(accepted).to_contain_text("Roadmap #52")
        expect(accepted.locator("details[data-roadmap-milestone]")).to_have_count(5)
        expect(accepted.locator("details[open]")).to_have_count(0)
        expect(first.get_by_text("Deliverable 1", exact=True)).to_be_hidden()
        assert fake.delivery_requests == []
        assert fake.api_errors == []
    finally:
        context.close()


@pytest.mark.parametrize("state", ["absent", "pending", "invalid", "error"])
def test_issue_271_roadmap_empty_and_failure_states_stay_in_selected_stage(
    dashboard_harness: DashboardHarness,
    state: str,
) -> None:
    """A missing accepted read must neither hide review nor borrow Backlog status."""
    fake = _issue_271_fake(accepted=False, pending=state == "pending")
    if state == "invalid":
        fake.accepted_roadmap_error = "Accepted Roadmap lineage is invalid."
    elif state == "error":
        fake.accepted_roadmap_error = "Accepted Roadmap read failed."
        fake.accepted_roadmap_error_code = "ROADMAP_READ_FAILED"
    context, page = _open_project_page(dashboard_harness, fake)
    try:
        _select_workspace_stage(page, 6)
        expected = state if state in {"invalid", "error"} else "absent"
        expect(page.locator(f'[data-accepted-roadmap="{expected}"]')).to_be_visible()
        expect(page.locator('[data-planning-review-card="roadmap"]')).to_have_count(
            1 if state == "pending" else 0
        )
        expect(page.locator("#delivery-panel")).not_to_contain_text(
            "Guided Backlog correction"
        )
        assert fake.delivery_requests == []
        assert fake.api_errors == []
    finally:
        context.close()


def _accepted_roadmap_with_sprint_history() -> JsonObject:
    """Link two milestones to the current Sprint and a completed original Sprint."""
    accepted = _issue_271_accepted_roadmap()
    milestones: list[JsonValue] = []
    for ordinal in range(1, 6):
        stories: list[JsonValue] = []
        if ordinal in {1, 2}:  # The live Sprint spans the first two milestones.
            stories.append(
                {
                    "story_id": 100 + ordinal,
                    "source_story_artifact_id": 60 + ordinal,
                    "source_story_artifact_fingerprint": _fingerprint("d"),
                    "source_story_item_id": f"US-{ordinal:04d}",
                    "source_story_item_fingerprint": _fingerprint("e"),
                    "backlog_item_id": f"PBI-{ordinal:06d}",
                    "is_superseded": False,
                    "sprints": [
                        {
                            "sprint_id": 30,
                            "retry_attempt_id": None,
                            "status": "completed",
                        },
                        {"sprint_id": 31, "retry_attempt_id": None, "status": "active"},
                    ],
                }
            )
        milestones.append(
            {
                "release_name": f"Milestone {ordinal}",
                "backlog_item_ids": [f"PBI-{ordinal:06d}"],
                "stories": stories,
                "completion": "not_established",
                "evidence_state": "available",
            }
        )
    accepted["progress"] = {
        "state": "available",
        "active_sprint": {
            "sprint_id": 31,
            "retry_attempt_id": None,
            "status": "active",
        },
        "milestones": milestones,
        "evidence": [],
    }
    return accepted


def test_issue_271_current_roadmap_progress_survives_historical_sprint_inspection(
    dashboard_harness: DashboardHarness,
    tmp_path: Path,
) -> None:
    """Refresh historical Sprint 30 while Roadmap progress stays on live Sprint 31."""
    historical_sprint_id = 30
    fake = SprintContinuityLifecycle(repositories={}, sprint_active=True)
    fake.accepted_roadmap_override = _accepted_roadmap_with_sprint_history()
    context = dashboard_harness.browser.new_context(viewport=_DESKTOP_VIEWPORT)
    context.route("**/api/**", fake.handle)
    history_reads: list[str] = []

    def historical_sprint(route: Route) -> None:
        history_reads.append(route.request.method)
        _status, current_envelope = fake._sprint_status_response()
        historical = cast(
            "JsonObject", json.loads(json.dumps(current_envelope["data"]))
        )
        historical["sprint"] = {"sprint_id": 30, "status": "completed"}
        historical["start"] = None
        historical["tasks"] = []
        route.fulfill(
            status=200,
            json={
                "status": "success",
                "data": historical,
            },
        )

    context.route("**/api/projects/1/sprints/30", historical_sprint)
    context.add_init_script("""window.history.replaceState({
        agileForgeWorkspace: {stageId: 6, sprintId: 30, taskId: null,
            tab: 'details', filter: 'all', scopeKey: null}
    }, '', window.location.href);""")
    page = context.new_page()
    try:
        page.goto(
            f"{dashboard_harness.url}/project.html?id={_PROJECT_ID}",
            wait_until="networkidle",
        )
        current = page.locator("[data-roadmap-active-sprint]")
        assert fake.api_errors == []
        expect(page.locator("#project-error")).to_be_empty()
        page.screenshot(path=str(tmp_path / "issue-271-historical-before.png"))
        expect(current).to_contain_text("Sprint #31")
        expect(page.locator("[data-roadmap-active-milestone]")).to_have_count(2)
        expect(page.locator("[data-roadmap-active-milestone]").first).to_be_visible()
        milestones = page.locator("details[data-roadmap-milestone]")
        expect(page.locator("details[data-roadmap-milestone][open]")).to_have_count(0)
        expect(milestones.first.get_by_text(re.compile("Story #101"))).to_be_hidden()
        milestones.first.locator("summary").click()
        expect(milestones.first.get_by_text(re.compile("Story #101"))).to_be_visible()
        expect(milestones.first).to_contain_text("#30 (completed, original attempt)")
        expect(milestones.first).to_contain_text("#31 (active, original attempt)")
        page.locator("#refresh-project").click()
        expect(page.locator("#refresh-project")).to_be_enabled()
        expect(page.locator("#workspace-stage-6")).to_contain_text("Viewing")
        expect(current).to_contain_text("Sprint #31")
        expect(page.locator("[data-roadmap-active-milestone]")).to_have_count(2)
        expect(milestones.first.get_by_text(re.compile("Story #101"))).to_be_visible()
        assert (
            page.evaluate("window.history.state.agileForgeWorkspace.sprintId")
            == historical_sprint_id
        )
        assert history_reads == ["GET", "GET"]
        assert fake.delivery_requests == []
        assert fake.api_errors == []
        page.screenshot(
            path=str(tmp_path / "issue-271-current-roadmap-progress.png"),
            full_page=True,
        )
    finally:
        context.close()


def test_provider_retry_progress_in_pending_panel(
    dashboard_harness: DashboardHarness,
) -> None:
    """Show provider activity only while the exact dashboard mutation is pending."""
    action = _story_generation_action("backlog_item:PBI-000001")
    fake = _delivery_ready_fake([action])
    context, page = _open_project_page(dashboard_harness, fake)
    pending: list[Route] = []
    progress_calls: list[str] = []
    retry_scheduled = False
    canary = "private raw provider response"

    def activity_read(route: Route) -> None:
        key = route.request.headers["x-agileforge-activity-key"]
        progress_calls.append(key)
        call: JsonObject = {
            "activity_id": 99,
            "state": "retry_scheduled" if retry_scheduled else "sending",
            "try_ordinal": 1,
            "max_attempts": 3,
            "next_eligible_retry_at": "2026-12-12T12:00:05Z",
            "selected_delay_seconds": 4,
            "outcome": None,
            "message": canary,
        }
        route.fulfill(
            json={
                "status": "success",
                "data": {"project_id": _PROJECT_ID, "settled": False, "calls": [call]},
            }
        )

    def hold_mutation(route: Route) -> None:
        pending.append(route)

    context.route("**/api/projects/1/story/generate", hold_mutation)
    context.route("**/api/projects/1/provider-activity", activity_read)
    try:
        page.locator(
            '[data-delivery-action-instance="backlog_item:PBI-000001"] button'
        ).click()
        dialog = page.locator("#human-action-dialog")
        expect(dialog).to_be_visible()
        dialog.locator("#human-action-submit").click()
        expect(dialog).to_be_hidden()
        status = page.locator("#provider-activity-status")
        expect(status).to_have_text("Attempt 1 of 3 · Waiting for provider.")
        expect(status).to_be_visible()
        retry_scheduled = True
        expect(status).to_contain_text("Waiting for provider retry. Eligible at")
        expect(status).not_to_contain_text(canary)
        (mutation,) = pending
        key = fake._request_body(mutation)["idempotency_key"]
        assert set(progress_calls) == {key}

        fake.handle(mutation)
        expect(status).to_be_hidden()
        expect(status).to_have_text("")
        assert fake.api_errors == []
    finally:
        context.close()
