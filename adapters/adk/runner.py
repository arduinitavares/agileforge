# adapters/adk/runner.py
"""Run one ADK recipe inside durable domain attempt boundaries."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from hashlib import sha256
from typing import TYPE_CHECKING, Literal, Protocol
from uuid import uuid4

from google.adk.agents.run_config import RunConfig
from google.adk.apps import App, ResumabilityConfig
from google.adk.errors.already_exists_error import AlreadyExistsError
from google.adk.events import Event, EventActions
from google.adk.runners import Runner
from google.adk.sessions import BaseSessionService, DatabaseSessionService
from google.adk.workflow import NodeTimeoutError
from google.adk.workflow._errors import DynamicNodeFailError
from google.genai import types
from openai import OpenAIError
from pydantic import TypeAdapter
from sqlalchemy.exc import SQLAlchemyError

from adapters.adk.errors import (
    AttemptRevalidationError,
    AttemptRevalidationInfrastructureError,
    GenerationExecutionError,
    ProductGoalOutputValidationError,
    SpecificationAgenticExecutionError,
    SpecificationOutputValidationError,
    VisionAgenticPreflightError,
    VisionOutputValidationError,
)
from adapters.adk.preflight import (
    SpecificationAttemptRevalidator,
    bind_specification_attempt_revalidator,
)
from adapters.adk.provider_retry import (
    ProviderActionContext,
    ProviderAttemptStopped,
    bind_provider_action,
)
from adapters.adk.recipes import (
    AdkRecipe,
    AdkRecipeRegistry,
    AttemptCompletionContext,
    RecipeInput,
    RecipeOutput,
)
from services.contracts.provider_retry import (
    ProviderAttemptAudit,
    ProviderAuditError,
    ProviderFailureSummary,
    ProviderRetryConfig,
    ProviderTransientFailure,
    node_attempt_action_id,
    provider_failure_message,
)
from utils.generation_policy import RETIRED_GENERATION_ARGUMENTS, get_generation_policy
from utils.runtime_config import (
    ADK_EXECUTION_TRACE_IDENTITY,
    RunnerIdentity,
    get_adk_execution_trace_db_target,
    get_provider_retry_config,
)
from workflow.attempt_ownership import (
    AttemptOwnershipGuard,
    AttemptOwnershipLostError,
    bind_attempt_ownership,
    current_attempt_ownership,
    notify_attempt_admission,
)
from workflow.contracts import (
    JsonObject,
    NodeDecision,
    TransitionResult,
    WorkflowError,
    WorkflowErrorCode,
    WorkflowPosition,
)
from workflow.requests import (
    FailNodeAttempt,
    ObsoleteNodeAttempt,
    RevalidateNodeAttempt,
    StartNodeAttempt,
    TransitionRequest,
)

logger: logging.Logger = logging.getLogger(name=__name__)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator


class WorkflowDomainRunnerPort(Protocol):
    """Domain methods required by durable ADK execution."""

    def claim_provider_attempt(
        self,
        *,
        project_id: int,
        attempt_id: int,
        attempt_fingerprint: str,
    ) -> AttemptOwnershipGuard:
        """Acquire one host generation after durable reservation."""
        ...

    def renew_provider_attempt(self, guard: AttemptOwnershipGuard) -> None:
        """Renew exact live authority under the domain transaction boundary."""
        ...

    def position(self, project_id: int) -> WorkflowPosition:
        """Return the current durable position."""
        ...

    def transition(self, request: TransitionRequest) -> TransitionResult:
        """Apply one typed transition."""
        ...

    def replay_provider_attempt(
        self, request: StartNodeAttempt
    ) -> TransitionResult | None:
        """Replay complete caller identity with persisted host settings."""
        ...

    def provider_attempt_audit(self) -> ProviderAttemptAudit:
        """Return an independently committed audit port."""
        ...

    def check_provider_attempt(
        self, *, project_id: int, attempt_id: int, attempt_fingerprint: str
    ) -> WorkflowError | None:
        """Check fresh durable validity and close its read session."""
        ...

    def provider_attempt_lease_remaining_seconds(
        self, *, project_id: int, attempt_id: int, attempt_fingerprint: str
    ) -> float:
        """Measure the persisted lease against the domain evaluation clock."""
        ...

    def load_persisted_attempt_input(
        self,
        *,
        project_id: int,
        attempt_id: int,
        attempt_fingerprint: str,
    ) -> JsonObject:
        """Load validated normalized input for one assigned durable attempt."""
        ...


class SpecificationSourceCheck(Protocol):
    """Re-probe Specification source evidence at the external-call boundary."""

    def __call__(
        self,
        project_id: int,
        persisted_input: JsonObject,
        /,
    ) -> WorkflowError | None:
        """Return stale evidence detail, or None while sources remain current."""
        ...


_TRANSITION_REQUEST = TypeAdapter(TransitionRequest)
_ADK_EXECUTION_ERRORS: tuple[type[BaseException], ...] = (
    AlreadyExistsError,
    DynamicNodeFailError,
    NodeTimeoutError,
    OpenAIError,
    KeyError,
    OSError,
    RuntimeError,
    SQLAlchemyError,
    TypeError,
    ValueError,
)
_AGENTIC_EXECUTION_ERRORS: tuple[type[BaseException], ...] = (
    AttemptRevalidationError,
    AttemptRevalidationInfrastructureError,
    VisionAgenticPreflightError,
    VisionOutputValidationError,
    SpecificationAgenticExecutionError,
    *_ADK_EXECUTION_ERRORS,
)
_SPECIFICATION_AGENT_FAILURE_CODES: frozenset[WorkflowErrorCode] = frozenset(
    {
        WorkflowErrorCode.INVALID_SPECIFICATION_PAYLOAD,
        WorkflowErrorCode.UNSUPPORTED_SPECIFICATION_SCHEMA,
        WorkflowErrorCode.SPECIFICATION_OUTPUT_INCOMPLETE,
        WorkflowErrorCode.SPECIFICATION_PRODUCER_FAILED,
    }
)
_SPECIFICATION_PRODUCER_FAILURE_MESSAGE: str = (
    "Specification structurer provider execution failed."
)


@dataclass(frozen=True)
class AdkExecutionConfig:
    """Stable execution metadata applied to every attempt from one runner."""

    project_id: int
    model_id: str
    execution_settings: JsonObject
    lease_seconds: int
    actor: str
    correlation_id: str | None = None
    identity: RunnerIdentity = ADK_EXECUTION_TRACE_IDENTITY


@dataclass(frozen=True)
class AdkRunGuards:
    """Adapter-supplied position and mutation metadata for one run."""

    position: WorkflowPosition
    idempotency_key: str
    actor: str
    correlation_id: str | None = None


@dataclass(frozen=True)
class AdkRunRequest:
    """Exact transport guards and input for one durable agentic command."""

    graph_version: str
    fact_fingerprint: str
    decision_fingerprint: str
    node_id: str
    instance_key: str | None
    input_payload: JsonObject
    idempotency_key: str
    actor: str
    correlation_id: str | None = None


@dataclass(frozen=True)
class _AttemptFailure:
    """Durable and transport-facing views of one execution failure."""

    durable_code: str
    durable_message: str
    transport_code: WorkflowErrorCode
    transport_message: str


class _ProviderHostStopped(ProviderAttemptStopped):
    """Carry a safe host reason through the provider boundary's stop signal."""

    def __init__(self, error: WorkflowError) -> None:
        self.host_error = error
        super().__init__()


def _execution_exception_chain(error: BaseException) -> Iterator[BaseException]:
    pending = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        pending.extend(
            linked
            for linked in (
                current.__cause__,
                current.__context__,
                getattr(current, "error", None),
            )
            if isinstance(linked, BaseException)
        )


class AdkWorkflowRunner:
    """Execute an available decision while durable facts remain authoritative.

    Recovery starts a replacement attempt only after the prior lease expires.
    Provider execution is therefore at least once: a crash after provider work
    but before durable outcome recording can repeat provider cost. ADK session
    state remains optional execution trace and is never recovery authority.
    """

    def __init__(  # noqa: PLR0913
        self,
        *,
        domain: WorkflowDomainRunnerPort,
        registry: AdkRecipeRegistry,
        config: AdkExecutionConfig,
        session_service: BaseSessionService | None = None,
        specification_source_check: SpecificationSourceCheck | None = None,
        ownership_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """Retain domain, recipe, execution, and trace-store dependencies."""
        self._domain = domain
        self._registry = registry
        self._config = config
        self._session_service = session_service
        self._specification_source_check = specification_source_check
        self._sleep = ownership_sleep

    def run(
        self,
        decision: NodeDecision,
        input_payload: JsonObject,
        *,
        guards: AdkRunGuards | None = None,
    ) -> TransitionResult:
        """Run one recipe outside domain transactions and submit its continuation."""
        position = (
            guards.position
            if guards is not None
            else self._domain.position(self._config.project_id)
        )
        current = next(
            (
                item
                for item in position.decisions
                if item.node_id == decision.node_id
                and item.instance_key == decision.instance_key
            ),
            None,
        )
        if current != decision:
            return TransitionResult(
                ok=False,
                position=position,
                error=WorkflowError(
                    code=WorkflowErrorCode.STALE_POSITION,
                    message="The supplied node decision is no longer current.",
                ),
            )
        start_key = (
            guards.idempotency_key if guards is not None else f"adk-start:{uuid4()}"
        )
        request_actor = guards.actor if guards is not None else self._config.actor
        request_correlation_id = (
            guards.correlation_id if guards is not None else self._config.correlation_id
        )
        return self.run_request(
            AdkRunRequest(
                graph_version=position.graph_version,
                fact_fingerprint=position.fact_fingerprint,
                decision_fingerprint=decision.decision_fingerprint,
                node_id=decision.node_id,
                instance_key=decision.instance_key,
                input_payload=input_payload,
                idempotency_key=start_key,
                actor=request_actor,
                correlation_id=request_correlation_id,
            )
        )

    def run_request(self, request: AdkRunRequest) -> TransitionResult:
        """Submit exact transport guards before any provider-side work."""
        start_request = StartNodeAttempt(
            project_id=self._config.project_id,
            graph_version=request.graph_version,
            fact_fingerprint=request.fact_fingerprint,
            decision_fingerprint=request.decision_fingerprint,
            idempotency_key=request.idempotency_key,
            actor=request.actor,
            correlation_id=request.correlation_id,
            target_node_id=request.node_id,
            target_instance_key=request.instance_key,
            normalized_input=request.input_payload,
            model_id=self._config.model_id,
            execution_settings=self._config.execution_settings,
            lease_seconds=self._config.lease_seconds,
        )
        replay = self._domain.replay_provider_attempt(start_request)
        if replay is not None:
            return replay
        settings: JsonObject = dict(start_request.execution_settings)
        policy = (
            ProviderRetryConfig.model_validate(settings["provider_retry"])
            if "provider_retry" in settings
            else get_provider_retry_config()
        )
        settings["provider_retry"] = policy.model_dump(mode="json")
        settings["generation_policy"] = get_generation_policy()
        generation_config = settings.get("generation_config")
        if isinstance(generation_config, dict):
            settings["generation_config"] = {
                key: value
                for key, value in generation_config.items()
                if key not in RETIRED_GENERATION_ARGUMENTS
            }
        settings["timeout_seconds"] = None
        start_request = start_request.model_copy(
            update={"execution_settings": settings}
        )
        started = self._domain.transition(start_request)
        if not started.ok or started.replayed:
            return started
        attempt_id = started.output.get("attempt_id")
        attempt_fingerprint = started.output.get("attempt_fingerprint")
        if not isinstance(attempt_id, int) or not isinstance(attempt_fingerprint, str):
            msg = "StartNodeAttempt returned an invalid durable receipt."
            raise TypeError(msg)
        persisted_input = self._domain.load_persisted_attempt_input(
            project_id=start_request.project_id,
            attempt_id=attempt_id,
            attempt_fingerprint=attempt_fingerprint,
        )
        context = AttemptCompletionContext(
            project_id=start_request.project_id,
            graph_version=start_request.graph_version,
            fact_fingerprint=start_request.fact_fingerprint,
            decision_fingerprint=start_request.decision_fingerprint,
            instance_key=start_request.target_instance_key,
            attempt_id=attempt_id,
            attempt_fingerprint=attempt_fingerprint,
            idempotency_key=f"{start_request.idempotency_key}:completion",
            actor=start_request.actor,
            correlation_id=start_request.correlation_id,
            normalized_input=persisted_input,
        )
        try:
            guard = self._domain.claim_provider_attempt(
                project_id=context.project_id,
                attempt_id=context.attempt_id,
                attempt_fingerprint=context.attempt_fingerprint,
            )
        except AttemptOwnershipLostError:
            return self._ownership_lost_result()
        notify_attempt_admission()
        with bind_attempt_ownership(guard):
            return self._execute_admitted(request, start_request, context, policy)

    def _execute_admitted(
        self,
        request: AdkRunRequest,
        start_request: StartNodeAttempt,
        context: AttemptCompletionContext,
        policy: ProviderRetryConfig,
    ) -> TransitionResult:
        attempt_id = context.attempt_id
        attempt_fingerprint = context.attempt_fingerprint
        persisted_input = context.normalized_input
        pre_provider_check = self._specification_attempt_revalidator(
            request=request,
            attempt_id=attempt_id,
            attempt_fingerprint=attempt_fingerprint,
            persisted_input=persisted_input,
        )
        try:
            recipe = self._registry.require(request.node_id)
            provider_context = self._provider_action_context(
                start_request=start_request,
                attempt_id=attempt_id,
                attempt_fingerprint=attempt_fingerprint,
                persisted_input=persisted_input,
                policy=policy,
            )
            with (
                bind_provider_action(provider_context),
                bind_specification_attempt_revalidator(pre_provider_check),
            ):
                return asyncio.run(
                    self._run_with_ownership(recipe, context, provider_context)
                )
        except AttemptOwnershipLostError:
            return self._ownership_lost_result()
        except _AGENTIC_EXECUTION_ERRORS as error:
            try:
                return self._handle_execution_failure(
                    request=request,
                    attempt_id=attempt_id,
                    attempt_fingerprint=attempt_fingerprint,
                    error=error,
                )
            except AttemptOwnershipLostError:
                return self._ownership_lost_result()

    async def _run_with_ownership(
        self,
        recipe: AdkRecipe,
        context: AttemptCompletionContext,
        provider_context: ProviderActionContext,
    ) -> TransitionResult:
        guard = current_attempt_ownership()
        if guard is None:
            raise AttemptOwnershipLostError

        async def execute() -> RecipeOutput:
            # The child may suppress cancellation. It must never publish output.
            return await self._run_recipe(
                recipe,
                attempt_fingerprint=context.attempt_fingerprint,
                input_payload=context.normalized_input,
            )

        async def heartbeat() -> None:
            try:
                while True:
                    await self._sleep(guard.lease_seconds / 3)
                    # Keep injected schedulers cooperative as well as real timers.
                    await asyncio.sleep(0)
                    provider_context.pre_try_check()
                    self._domain.renew_provider_attempt(guard)
            except Exception as error:
                # Revoke before the supervisor or cancellation-unwind work runs.
                guard.revoke()
                raise AttemptOwnershipLostError from error

        work = asyncio.create_task(execute())
        renewal = asyncio.create_task(heartbeat())
        try:
            done, _ = await asyncio.wait(
                (work, renewal), return_when=asyncio.FIRST_COMPLETED
            )
            # Failed renewal wins even when both tasks finished in one turn.
            if renewal in done:
                await renewal
                raise AttemptOwnershipLostError
            output = await work
            if not guard.is_live:
                raise AttemptOwnershipLostError
            # No await separates arbitration, output adaptation and final write.
            # The domain rechecks durable authority under its serialized writer.
            completion = recipe.output_adapter(output, context)
            return self._domain.transition(
                _TRANSITION_REQUEST.validate_python(completion)
            )
        except asyncio.CancelledError:
            guard.revoke()
            raise
        finally:
            work.cancel()
            renewal.cancel()
            await asyncio.gather(work, renewal, return_exceptions=True)

    def _ownership_lost_result(self) -> TransitionResult:
        return TransitionResult(
            ok=False,
            error=WorkflowError(
                code=WorkflowErrorCode.ATTEMPT_OBSOLETE,
                message=(
                    "Generation was cancelled because attempt ownership could not "
                    "be renewed. No output was published; inspect the current workflow "
                    "and retry after its recovery gate."
                ),
            ),
        )

    def _provider_action_context(
        self,
        *,
        start_request: StartNodeAttempt,
        attempt_id: int,
        attempt_fingerprint: str,
        persisted_input: JsonObject,
        policy: ProviderRetryConfig,
    ) -> ProviderActionContext:
        def check() -> None:
            try:
                error = self._domain.check_provider_attempt(
                    project_id=start_request.project_id,
                    attempt_id=attempt_id,
                    attempt_fingerprint=attempt_fingerprint,
                )
                if (
                    error is None
                    and start_request.target_node_id == "specification.structure"
                    and self._specification_source_check is not None
                ):
                    error = self._specification_source_check(
                        start_request.project_id, persisted_input
                    )
                    if error is not None:
                        self._require_stale_source_error(error)
            except Exception as cause:
                raise _ProviderHostStopped(
                    WorkflowError(
                        code=WorkflowErrorCode.EXTERNAL_EXECUTION_FAILED,
                        message="ADK recipe execution or output validation failed.",
                    )
                ) from cause
            if error is not None:
                raise _ProviderHostStopped(error)

        return ProviderActionContext(
            project_id=start_request.project_id,
            action_id=node_attempt_action_id(attempt_id),
            policy=policy,
            audit=self._domain.provider_attempt_audit(),
            action_deadline=None,
            lease_deadline=None,
            pre_try_check=check,
            workflow_node_attempt_id=attempt_id,
            attempt_fingerprint=attempt_fingerprint,
            node_id=start_request.target_node_id,
            instance_key=start_request.target_instance_key,
            idempotency_key_digest=sha256(
                start_request.idempotency_key.encode()
            ).hexdigest(),
        )

    def _specification_attempt_revalidator(
        self,
        *,
        request: AdkRunRequest,
        attempt_id: int,
        attempt_fingerprint: str,
        persisted_input: JsonObject,
    ) -> SpecificationAttemptRevalidator | None:
        """Build exact leaf-boundary checks only for Specification structuring."""
        if request.node_id != "specification.structure":
            return None

        def revalidate(
            phase: Literal["before_provider", "after_provider"],
        ) -> TransitionResult:
            try:
                return self._revalidate_specification_sources(
                    request=request,
                    attempt_id=attempt_id,
                    attempt_fingerprint=attempt_fingerprint,
                    persisted_input=persisted_input,
                    check_id=f"{phase}:{uuid4()}",
                )
            except Exception as error:
                raise AttemptRevalidationInfrastructureError from error

        return revalidate

    def _revalidate_specification_sources(
        self,
        *,
        request: AdkRunRequest,
        attempt_id: int,
        attempt_fingerprint: str,
        persisted_input: JsonObject,
        check_id: str,
    ) -> TransitionResult:
        """Recheck durable facts, then re-probe host sources consecutively."""
        revalidated = self._revalidate_specification_attempt(
            request=request,
            attempt_id=attempt_id,
            attempt_fingerprint=attempt_fingerprint,
            check_id=check_id,
        )
        source_check = self._specification_source_check
        if not revalidated.ok or revalidated.replayed or source_check is None:
            return revalidated
        source_error = source_check(self._config.project_id, persisted_input)
        if source_error is None:
            return revalidated
        self._require_stale_source_error(source_error)
        return self._domain.transition(
            ObsoleteNodeAttempt(
                project_id=self._config.project_id,
                attempt_id=attempt_id,
                attempt_fingerprint=attempt_fingerprint,
                error_message=source_error.message,
                idempotency_key=(
                    f"{request.idempotency_key}:source-obsolete:{check_id}"
                ),
                actor=request.actor,
                correlation_id=request.correlation_id,
            )
        )

    @staticmethod
    def _require_stale_source_error(source_error: WorkflowError) -> None:
        """Reject source-check results outside their closed stale-input contract."""
        if source_error.code is not WorkflowErrorCode.STALE_SPECIFICATION_INPUT:
            msg = "Specification source checks may only report stale input."
            raise ValueError(msg)

    def _revalidate_specification_attempt(
        self,
        *,
        request: AdkRunRequest,
        attempt_id: int,
        attempt_fingerprint: str,
        check_id: str,
    ) -> TransitionResult:
        """Recheck the durable Specification authority at the call boundary."""
        return self._domain.transition(
            RevalidateNodeAttempt(
                project_id=self._config.project_id,
                attempt_id=attempt_id,
                attempt_fingerprint=attempt_fingerprint,
                idempotency_key=f"{request.idempotency_key}:revalidation:{check_id}",
                actor=request.actor,
                correlation_id=request.correlation_id,
            )
        )

    def _handle_execution_failure(  # noqa: PLR0911
        self,
        *,
        request: AdkRunRequest,
        attempt_id: int,
        attempt_fingerprint: str,
        error: BaseException,
    ) -> TransitionResult:
        """Map one recipe failure without changing non-Specification semantics."""
        provider_result = self._handle_provider_failure(
            request=request,
            attempt_id=attempt_id,
            attempt_fingerprint=attempt_fingerprint,
            error=error,
        )
        if provider_result is not None:
            return provider_result
        if isinstance(error, AttemptRevalidationError):
            return error.result
        if isinstance(error, AttemptRevalidationInfrastructureError):
            return self._fail_attempt(
                request=request,
                attempt_id=attempt_id,
                attempt_fingerprint=attempt_fingerprint,
                failure=_AttemptFailure(
                    durable_code="ADK_EXECUTION_FAILED",
                    durable_message=str(error),
                    transport_code=WorkflowErrorCode.EXTERNAL_EXECUTION_FAILED,
                    transport_message=(
                        "ADK recipe execution or output validation failed."
                    ),
                ),
            )
        if isinstance(
            error,
            VisionAgenticPreflightError,
        ):
            return self._fail_attempt(
                request=request,
                attempt_id=attempt_id,
                attempt_fingerprint=attempt_fingerprint,
                failure=_AttemptFailure(
                    durable_code=error.code.value,
                    durable_message=error.message,
                    transport_code=error.code,
                    transport_message=error.message,
                ),
            )
        if isinstance(
            error,
            (
                VisionOutputValidationError,
                ProductGoalOutputValidationError,
                GenerationExecutionError,
            ),
        ):
            return self._fail_attempt(
                request=request,
                attempt_id=attempt_id,
                attempt_fingerprint=attempt_fingerprint,
                failure=_AttemptFailure(
                    durable_code=error.code,
                    durable_message=error.message,
                    transport_code=WorkflowErrorCode(error.code),
                    transport_message=error.message,
                ),
            )
        if isinstance(error, SpecificationAgenticExecutionError):
            try:
                requested_code = WorkflowErrorCode(error.code)
            except ValueError:
                requested_code = None
            if requested_code in _SPECIFICATION_AGENT_FAILURE_CODES:
                code = requested_code
                message = error.message
            else:
                code = WorkflowErrorCode.SPECIFICATION_PRODUCER_FAILED
                message = _SPECIFICATION_PRODUCER_FAILURE_MESSAGE
            return self._fail_specification_attempt(
                request=request,
                attempt_id=attempt_id,
                attempt_fingerprint=attempt_fingerprint,
                code=code,
                message=message,
            )
        if request.node_id == "specification.structure":
            return self._fail_specification_attempt(
                request=request,
                attempt_id=attempt_id,
                attempt_fingerprint=attempt_fingerprint,
                code=WorkflowErrorCode.SPECIFICATION_PRODUCER_FAILED,
                message=_SPECIFICATION_PRODUCER_FAILURE_MESSAGE,
            )
        return self._fail_attempt(
            request=request,
            attempt_id=attempt_id,
            attempt_fingerprint=attempt_fingerprint,
            failure=_AttemptFailure(
                durable_code="ADK_EXECUTION_FAILED",
                durable_message=str(error) or type(error).__name__,
                transport_code=WorkflowErrorCode.EXTERNAL_EXECUTION_FAILED,
                transport_message=("ADK recipe execution or output validation failed."),
            ),
        )

    def _handle_provider_failure(
        self,
        *,
        request: AdkRunRequest,
        attempt_id: int,
        attempt_fingerprint: str,
        error: BaseException,
    ) -> TransitionResult | None:
        for cause in _execution_exception_chain(error):
            if isinstance(cause, _ProviderHostStopped):
                if cause.host_error.code is WorkflowErrorCode.STALE_SPECIFICATION_INPUT:
                    return self._domain.transition(
                        ObsoleteNodeAttempt(
                            project_id=self._config.project_id,
                            attempt_id=attempt_id,
                            attempt_fingerprint=attempt_fingerprint,
                            error_message=cause.host_error.message,
                            idempotency_key=f"{request.idempotency_key}:provider-source-obsolete",
                            actor=request.actor,
                            correlation_id=request.correlation_id,
                        )
                    )
                return self._fail_attempt(
                    request=request,
                    attempt_id=attempt_id,
                    attempt_fingerprint=attempt_fingerprint,
                    failure=_AttemptFailure(
                        durable_code="ADK_EXECUTION_FAILED",
                        durable_message=cause.host_error.message,
                        transport_code=WorkflowErrorCode.EXTERNAL_EXECUTION_FAILED,
                        transport_message=(
                            "ADK recipe execution or output validation failed."
                        ),
                    ),
                )
            if isinstance(cause, (ProviderTransientFailure, ProviderAuditError)):
                summary: ProviderFailureSummary | None = None
                if isinstance(cause, ProviderTransientFailure):
                    try:
                        summary = ProviderFailureSummary.model_validate(
                            cause.summary.model_dump()
                        )
                        audited = (
                            self._domain.provider_attempt_audit().terminal_failure(
                                project_id=self._config.project_id,
                                action_id=node_attempt_action_id(attempt_id),
                                call_id=summary.call_id,
                                expected_summary=summary,
                            )
                        )
                        if audited != summary:
                            summary = None
                    except (ProviderAuditError, ValueError):
                        summary = None
                code = (
                    WorkflowErrorCode.EXTERNAL_PROVIDER_TEMPORARY
                    if summary is not None
                    else WorkflowErrorCode.EXTERNAL_EXECUTION_FAILED
                )
                message = (
                    provider_failure_message(summary)
                    if summary is not None
                    else "ADK recipe execution or output validation failed."
                )
                return self._fail_attempt(
                    request=request,
                    attempt_id=attempt_id,
                    attempt_fingerprint=attempt_fingerprint,
                    failure=_AttemptFailure(
                        durable_code=code.value
                        if summary is not None
                        else "ADK_EXECUTION_FAILED",
                        durable_message=message,
                        transport_code=code,
                        transport_message=message,
                    ),
                    provider_failure=summary,
                )
        return None

    def _fail_specification_attempt(
        self,
        *,
        request: AdkRunRequest,
        attempt_id: int,
        attempt_fingerprint: str,
        code: WorkflowErrorCode,
        message: str,
    ) -> TransitionResult:
        """Persist and return one stable Specification structuring failure."""
        return self._fail_attempt(
            request=request,
            attempt_id=attempt_id,
            attempt_fingerprint=attempt_fingerprint,
            failure=_AttemptFailure(
                durable_code=code.value,
                durable_message=message,
                transport_code=code,
                transport_message=message,
            ),
        )

    def _fail_attempt(
        self,
        *,
        request: AdkRunRequest,
        attempt_id: int,
        attempt_fingerprint: str,
        failure: _AttemptFailure,
        provider_failure: ProviderFailureSummary | None = None,
    ) -> TransitionResult:
        """Close one exact attempt and retain its transport error contract."""
        failed = self._domain.transition(
            FailNodeAttempt(
                project_id=self._config.project_id,
                attempt_id=attempt_id,
                attempt_fingerprint=attempt_fingerprint,
                failure_code=failure.durable_code,
                failure_message=failure.durable_message,
                idempotency_key=f"{request.idempotency_key}:failure",
                actor=request.actor,
                correlation_id=request.correlation_id,
                provider_failure=provider_failure,
            )
        )
        if not failed.ok or failed.replayed:
            return failed
        return TransitionResult(
            ok=False,
            position=failed.position,
            error=WorkflowError(
                code=failure.transport_code,
                message=failure.transport_message,
            ),
        )

    async def _run_recipe(
        self,
        recipe: AdkRecipe,
        *,
        attempt_fingerprint: str,
        input_payload: JsonObject,
    ) -> RecipeOutput:
        session_service = self._session_service
        owned_session_service: DatabaseSessionService | None = None
        if session_service is None:
            owned_session_service = DatabaseSessionService(
                db_url=get_adk_execution_trace_db_target().async_sqlite_url
            )
            session_service = owned_session_service
        try:
            session_id = attempt_fingerprint
            await session_service.create_session(
                app_name=self._config.identity.app_name,
                user_id=self._config.identity.user_id,
                session_id=session_id,
            )
            app = App(
                name=self._config.identity.app_name,
                root_agent=recipe.workflow,
                resumability_config=ResumabilityConfig(is_resumable=True),
            )
            runner = Runner(app=app, session_service=session_service)
            message = types.Content(
                role="user",
                parts=[
                    types.Part(
                        text=RecipeInput(payload=input_payload).model_dump_json()
                    )
                ],
            )
            is_specification = recipe.node_id == "specification.structure"
            is_vision = recipe.node_id in ("vision.bootstrap", "vision.interview")
            is_goal = recipe.node_id == "goal.interview"
            capture_invocation = True
            invocation_id = ""
            output: object | None = None
            try:
                async for event in runner.run_async(
                    user_id=self._config.identity.user_id,
                    session_id=session_id,
                    new_message=message,
                    yield_user_message=capture_invocation,
                    run_config=RunConfig(max_llm_calls=0),
                ):
                    if (
                        capture_invocation
                        and event.author == "user"
                        and not invocation_id
                    ):
                        invocation_id = event.invocation_id
                    if event.output is not None:
                        output = event.output
            except SpecificationOutputValidationError as error:
                if is_specification:
                    await self._append_specification_output_diagnostic(
                        session_service=session_service,
                        session_id=session_id,
                        invocation_id=invocation_id,
                        diagnostic=error.diagnostic,
                    )
                raise
            except (
                VisionOutputValidationError,
                ProductGoalOutputValidationError,
                GenerationExecutionError,
            ) as error:
                prefix = (
                    "product_goal"
                    if is_goal
                    else "vision"
                    if is_vision
                    else "generation"
                )
                await self._append_output_diagnostic(
                    session_service=session_service,
                    session_id=session_id,
                    invocation_id=invocation_id,
                    diagnostic=error.diagnostic,
                    author=f"{prefix}_output_validator",
                    state_key=f"{prefix}_output_diagnostic",
                )
                raise
            if output is None:
                msg = "ADK recipe completed without structured output."
                raise ValueError(msg)
            return RecipeOutput.model_validate(output)
        finally:
            if owned_session_service is not None:
                await owned_session_service.close()

    async def _append_specification_output_diagnostic(
        self,
        *,
        session_service: BaseSessionService,
        session_id: str,
        invocation_id: str,
        diagnostic: JsonObject,
    ) -> None:
        await self._append_output_diagnostic(
            session_service=session_service,
            session_id=session_id,
            invocation_id=invocation_id,
            diagnostic=diagnostic,
            author="specification_output_validator",
            state_key="specification_output_diagnostic",
        )

    async def _append_output_diagnostic(  # noqa: PLR0913
        self,
        *,
        session_service: BaseSessionService,
        session_id: str,
        invocation_id: str,
        diagnostic: JsonObject,
        author: str,
        state_key: str,
    ) -> None:
        """Append bounded diagnostic metadata without changing the original error."""
        diagnostic_kind = {
            "vision_output_diagnostic": "Vision",
            "product_goal_output_diagnostic": "Product Goal",
            "specification_output_diagnostic": "Specification",
            "generation_output_diagnostic": "Generation",
        }[state_key]
        try:
            session = await session_service.get_session(
                app_name=self._config.identity.app_name,
                user_id=self._config.identity.user_id,
                session_id=session_id,
            )
            if session is None or not invocation_id:
                logger.warning(
                    "%s output diagnostic could not be appended: session_id=%s",
                    diagnostic_kind,
                    session_id,
                )
                return
            await session_service.append_event(
                session=session,
                event=Event(
                    author=author,
                    invocation_id=invocation_id,
                    actions=EventActions(state_delta={state_key: diagnostic}),
                ),
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.warning(
                "%s output diagnostic could not be appended: session_id=%s",
                diagnostic_kind,
                session_id,
            )


__all__ = [
    "AdkExecutionConfig",
    "AdkRunGuards",
    "AdkRunRequest",
    "AdkWorkflowRunner",
    "SpecificationSourceCheck",
]
