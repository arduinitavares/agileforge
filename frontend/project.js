const STAGES = [
    'Vision',
    'Product Goal',
    'Specification',
    'Backlog',
    'Roadmap',
    'Stories',
    'Sprint',
    'Execution',
    'Review',
];

const REQUEST_STAGE = {
    abandon_product_goal: 'Product Goal',
    apply_story_dependencies: 'Stories',
    begin_vision_revision: 'Vision',
    close_sprint: 'Sprint',
    close_story: 'Stories',
    complete_task: 'Execution',
    decide_backlog: 'Backlog',
    decide_product_goal_review: 'Product Goal',
    decide_roadmap: 'Roadmap',
    decide_specification: 'Specification',
    decide_sprint_plan: 'Sprint',
    decide_story: 'Stories',
    fulfill_product_goal: 'Product Goal',
    generate_vision_bootstrap: 'Vision',
    record_backlog_draft: 'Backlog',
    record_post_sprint_triage: 'Review',
    record_product_goal_interview_turn: 'Product Goal',
    record_roadmap_draft: 'Roadmap',
    register_specification_source: 'Specification',
    record_sprint_plan: 'Sprint',
    record_story_draft: 'Stories',
    record_vision_interview_turn: 'Vision',
    repair_story_readiness: 'Stories',
    review_sprint: 'Review',
    start_sprint: 'Sprint',
    retire_sprint_plan: 'Sprint',
    structure_specification: 'Specification',
};

const STORY_RESOLUTION_VALUES = new Set([
    'Completed',
    'Completed with AC changes',
    'Partial',
    "Won't Do",
]);

const CHILD_STAGE = {
    backlog: 'Backlog',
    execution: 'Execution',
    product_goal: 'Product Goal',
    vision: 'Vision',
};

const DASHBOARD_CONTROL_REQUEST_KINDS = new Set([
    'retire_sprint_plan',
    'abandon_product_goal',
    'apply_story_dependencies',
    'begin_vision_revision',
    'decide_backlog',
    'decide_product_goal_review',
    'decide_roadmap',
    'decide_specification',
    'decide_sprint_plan',
    'decide_story',
    'decide_vision_review',
    'fulfill_product_goal',
    'generate_vision_bootstrap',
    'record_backlog_draft',
    'record_product_goal_interview_turn',
    'record_roadmap_draft',
    'record_sprint_plan',
    'record_story_draft',
    'record_vision_interview_turn',
    'register_specification_source',
    'repair_story_readiness',
    'start_sprint',
    'structure_specification',
]);

const DELIVERY_ACTION_CONFIG = {
    record_backlog_draft: {
        label: 'Generate Backlog',
        busyLabel: 'Generating Backlog...',
        icon: 'auto_awesome',
        description: 'Generate the initial Product Backlog from the accepted Specification.',
    },
    record_roadmap_draft: {
        label: 'Generate Roadmap',
        busyLabel: 'Generating Roadmap...',
        icon: 'alt_route',
        description: 'Generate the delivery Roadmap from the accepted Product Backlog.',
    },
    record_story_draft: {
        label: 'Generate Stories',
        busyLabel: 'Generating Stories...',
        icon: 'auto_stories',
        description: 'Generate User Story drafts from the accepted Roadmap.',
    },
    record_sprint_plan: {
        label: 'Generate Sprint plan',
        busyLabel: 'Generating Sprint plan...',
        icon: 'flag',
        description: 'Generate the Sprint plan from the selected Sprint candidates.',
    },
};

const PROVIDER_ACTION_ENDPOINTS = new Set([
    'vision/bootstrap',
    'vision/respond',
    'goals/respond',
    'specifications/structure',
    'backlog/generate',
    'backlog/correct',
    'roadmap/generate',
    'story/generate',
    'story/correct',
    'sprint/generate',
]);
const PROVIDER_ACTIVITY_INTERVAL_MS = 1000;

const LIFECYCLE_CARD_STATES = {
    active: {
        status: 'Active',
        reason: null,
        tone: 'border-sky-300 bg-sky-50 text-sky-900',
    },
    complete: {
        status: 'Complete',
        reason: null,
        tone: 'border-emerald-200 bg-white text-slate-700',
    },
    failed_retry: {
        status: 'Failed',
        reason: 'Retry available.',
        tone: 'border-red-300 bg-red-50 text-red-800',
    },
    pending_human: {
        status: 'In progress',
        reason: 'A human decision is pending.',
        tone: 'border-sky-300 bg-sky-50 text-sky-900',
    },
};

const BUTTON_PRIMARY = 'inline-flex min-h-10 items-center justify-center gap-2 rounded-lg bg-accent px-4 py-2 text-sm font-semibold text-white hover:bg-emerald-800 disabled:cursor-wait disabled:opacity-60';
const BUTTON_SECONDARY = 'inline-flex min-h-10 items-center justify-center gap-2 rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-semibold text-slate-800 hover:bg-slate-100 disabled:cursor-wait disabled:opacity-60';
const BUTTON_DANGER = 'inline-flex min-h-10 items-center justify-center gap-2 rounded-lg border border-red-300 bg-white px-4 py-2 text-sm font-semibold text-red-700 hover:bg-red-50 disabled:cursor-wait disabled:opacity-60';

let selectedProjectId = null;
let pendingHumanAction = null;
let dashboardLoadSequence = 0;
let lastSuccessfulDashboardLoadSequence = 0;
let lastDashboardConfirmedAt = null;
let activeDashboardLoadController = null;

function isDashboardReconciled(requiredSequence) {
    return Number.isInteger(requiredSequence)
        && requiredSequence > 0
        && lastSuccessfulDashboardLoadSequence >= requiredSequence;
}
let activeStoryMutation = null;
let activeDependencyMutation = null;
let activeSpecificationMutation = null;
const specificationSourceRecoveries = new Map();
let activeBacklogCorrectionMutation = null;
let activeSprintMutation = null;
let activeSprintRetryMutation = null;
let activeSprintRetryPreview = null;
let activeCockpitAction = null;
let activeProviderActivity = null;
let activeDeliveryUnreconciled = false;
let sprintStartRetry = null;
let backlogFeedbackFocusIntent = false;
let lifecycleDisplayRead = { kind: 'loading' };
let lifecycleState = {
    project: {},
    position: {},
    actions: [],
    vision: {},
    goal: {},
    specification: {},
    planningReviews: {
        backlog: {},
        roadmap: {},
        stories: {},
        sprintPlan: {},
    },
    acceptedRoadmap: { kind: 'unavailable' },
    repository: {},
    sprintStatus: { kind: 'absent' },
    sprintHistory: {},
};

function lifecycleStageLabels() {
    return [...STAGES];
}

function semanticMutationPayload(extra = {}) {
    return {
        idempotency_key: `dashboard-${crypto.randomUUID()}`,
        actor: 'dashboard-ui',
        ...extra,
    };
}

function structuralEligibilityMutationPayload(storyId) {
    return semanticMutationPayload({ story_ids: [storyId] });
}

function sprintSelectionMutationPayload(storyId, intent, expectedStateFingerprint) {
    const rationaleByIntent = {
        select: 'Selected for Sprint from dashboard.',
        remove: 'Removed from Sprint selection from dashboard.',
        defer: 'Deferred from Sprint selection from dashboard.',
    };
    return semanticMutationPayload({
        story_id: storyId,
        intent,
        expected_state_fingerprint: expectedStateFingerprint,
        rationale: rationaleByIntent[intent],
    });
}

function shouldUnlockDependencyMutation(mutationCompleted, refreshed) {
    return !mutationCompleted;
}

function captureStoryControlStates(controls) {
    return Array.from(controls, (control) => ({
        control,
        disabled: control.disabled,
        ariaDisabled: control.getAttribute('aria-disabled'),
        ariaBusy: control.getAttribute('aria-busy'),
    }));
}

function restoreStoryControlStates(states) {
    for (const state of states) {
        state.control.disabled = state.disabled;
        for (const [name, value] of [
            ['aria-disabled', state.ariaDisabled],
            ['aria-busy', state.ariaBusy],
        ]) {
            if (value === null) state.control.removeAttribute(name);
            else state.control.setAttribute(name, value);
        }
    }
}

function focusStoryReadiness(storyId) {
    const row = document.querySelector(`[data-story-readiness-row="${storyId}"]`);
    if (!row) return;
    const control = row.querySelector('[data-story-selection-intent]:not([disabled]), [data-story-structural-reconcile-id]:not([disabled])');
    if (control) {
        control.focus();
        return;
    }
    row.setAttribute('tabindex', '-1');
    row.focus();
}

async function postStorySelectionMutation(
    projectId,
    storyId,
    intent,
    expectedStateFingerprint,
    mutationPayload = null,
) {
    const payload = mutationPayload ?? sprintSelectionMutationPayload(
        storyId,
        intent,
        expectedStateFingerprint,
    );
    const path = `/api/projects/${projectId}/story/sprint-selection`;
    try {
        const response = await requestJson(path, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        if (response?.ok === false) {
            const failure = response.errors?.[0];
            const error = new Error(failure?.message || 'Story Sprint-selection was rejected.');
            error.status = 200;
            throw error;
        }
        return response;
    } catch (error) {
        if (error?.status) throw error;
        const response = await requestJson(path, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        if (response?.ok === false) {
            const failure = response.errors?.[0];
            const error = new Error(failure?.message || 'Story Sprint-selection was rejected.');
            error.status = 200;
            throw error;
        }
        return response;
    }
}

async function postStoryDependencyMutation(
    projectId,
    scopeIds,
    scopeEdges,
    scopeFingerprint,
    mutationPayload = null,
) {
    const payload = mutationPayload ?? semanticMutationPayload({
        selected_story_ids: scopeIds,
        selected_scope_fingerprint: scopeFingerprint,
        reviewed_edges: scopeEdges.map(({ dependent_story_id, prerequisite_story_id, reason }) => ({
            dependent_story_id,
            prerequisite_story_id,
            reason,
        })),
    });
    const path = `/api/projects/${projectId}/story/dependencies/apply`;
    const request = () => requestJson(path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
    });
    try {
        return await request();
    } catch (error) {
        if (error?.status) throw error;
        return request();
    }
}

function escapeWorkflowText(value) {
    const element = document.createElement('span');
    element.textContent = String(value ?? '');
    return element.innerHTML;
}

function humanizeKey(value) {
    return String(value ?? '')
        .replaceAll('_', ' ')
        .replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function readableScalar(value) {
    if (typeof value === 'boolean') return value ? 'Yes' : 'No';
    return escapeWorkflowText(value);
}

function humanValueMarkup(value) {
    if (Array.isArray(value)) {
        if (value.length === 0) return '<p class="text-sm text-slate-500">None recorded.</p>';
        return `<ul class="space-y-2 text-sm leading-6 text-slate-700">${value.map((item) => (
            `<li class="flex min-w-0 gap-2"><span class="mt-2 size-1.5 shrink-0 rounded-full bg-slate-400"></span><div class="min-w-0 break-anywhere">${
                typeof item === 'object' && item !== null
                    ? humanValueMarkup(item)
                    : readableScalar(item)
            }</div></li>`
        )).join('')}</ul>`;
    }
    if (value && typeof value === 'object') {
        const entries = Object.entries(value).filter(([, item]) => item !== null);
        if (entries.length === 0) return '<p class="text-sm text-slate-500">None recorded.</p>';
        return `<dl class="grid min-w-0 gap-4 sm:grid-cols-2">${entries.map(([key, item]) => `
            <div class="min-w-0 border-l-2 border-slate-200 pl-3">
                <dt class="text-xs font-semibold uppercase text-slate-500">${escapeWorkflowText(humanizeKey(key))}</dt>
                <dd class="mt-1 min-w-0 break-anywhere text-sm leading-6 text-slate-700">${
                    typeof item === 'object' && item !== null
                        ? humanValueMarkup(item)
                        : readableScalar(item)
                }</dd>
            </div>
        `).join('')}</dl>`;
    }
    return `<p class="break-anywhere text-sm leading-6 text-slate-700">${readableScalar(value)}</p>`;
}

function findAction(actions, requestKind) {
    return (Array.isArray(actions) ? actions : []).find(
        (action) => action.request_kind === requestKind,
    ) ?? null;
}

function findDecisionAction(actions, decision) {
    const matches = (Array.isArray(actions) ? actions : []).filter((action) => (
        action?.request_kind === decision?.request_kind
        && (action?.instance_key ?? null) === (decision?.instance_key ?? null)
        && (!decision?.node_id || action?.node_id === decision.node_id)
    ));
    return matches.length === 1 ? matches[0] : null;
}

function decisionStage(decision) {
    return REQUEST_STAGE[decision?.request_kind]
        ?? CHILD_STAGE[decision?.child_graph_id]
        ?? null;
}

function decisionRank(category) {
    return {
        available: 4,
        waiting: 3,
        blocked: 2,
        invalid: 1,
    }[category] ?? 0;
}

function recommendationRank(kind) {
    return {
        required: 3,
        recovery: 2,
        optional_reentry: 1,
    }[kind] ?? 0;
}

function compareLifecycleDecisions(left, right, actions) {
    const leftPriority = [
        decisionRank(left?.category),
        isActionableDecision(left, actions) ? 1 : 0,
        recommendationRank(left?.recommendation_kind),
    ];
    const rightPriority = [
        decisionRank(right?.category),
        isActionableDecision(right, actions) ? 1 : 0,
        recommendationRank(right?.recommendation_kind),
    ];
    for (let index = 0; index < leftPriority.length; index += 1) {
        if (leftPriority[index] !== rightPriority[index]) {
            return leftPriority[index] - rightPriority[index];
        }
    }
    const leftKey = `${left?.request_kind ?? ''}:${left?.reason_code ?? ''}`;
    const rightKey = `${right?.request_kind ?? ''}:${right?.reason_code ?? ''}`;
    return rightKey.localeCompare(leftKey);
}

function isActionableDecision(decision, actions) {
    const action = findDecisionAction(actions, decision);
    return DASHBOARD_CONTROL_REQUEST_KINDS.has(decision?.request_kind)
        && action !== null
        && action.availability !== 'locked';
}

function lifecycleCardActions(position, actions, projections) {
    return (Array.isArray(actions) ? actions : []).filter((action) => {
        if (action?.request_kind !== 'structure_specification') return true;
        return captureSpecificationStructuringBinding({
            actions,
            position,
            specification: projections?.specification,
        }) !== null;
    });
}

function stageStatus(decision, actions, projections = {}) {
    if (findDecisionAction(actions, decision)?.availability === 'locked') {
        return 'Locked';
    }
    if (
        decision?.request_kind === 'start_sprint'
        && projections?.sprintStatus?.kind === 'ready'
        && sprintStartBinding(
            projections.sprintStatus.data,
            { decisions: [decision] },
            actions,
        )
    ) return 'Ready to start';
    const category = decision?.category;
    if (category === 'available') {
        return isActionableDecision(decision, actions) ? 'Ready' : 'Waiting';
    }
    if (category === 'waiting') {
        return isActionableDecision(decision, actions) ? 'In progress' : 'Waiting';
    }
    return {
        blocked: 'Waiting',
        invalid: 'Needs attention',
    }[category] ?? 'Upcoming';
}

function stageTone(decision, actions) {
    const category = decision?.category;
    if (
        ['available', 'waiting'].includes(category)
        && !isActionableDecision(decision, actions)
    ) {
        return 'border-slate-300 bg-white text-slate-700';
    }
    return {
        available: 'border-emerald-300 bg-emerald-50 text-emerald-900',
        waiting: 'border-sky-300 bg-sky-50 text-sky-900',
        blocked: 'border-slate-300 bg-white text-slate-700',
        invalid: 'border-red-300 bg-red-50 text-red-800',
    }[category] ?? 'border-slate-300 bg-white text-slate-600';
}

function waitingReason(decision) {
    const words = String(decision?.reason_code ?? '')
        .toLowerCase()
        .split('_')
        .filter(Boolean)
        .map((word) => (word === 'spec' ? 'Specification' : word));
    if (words.length === 0) return 'Finish the previous stage first.';
    const sentence = words.join(' ');
    return `${sentence[0].toUpperCase()}${sentence.slice(1)}.`;
}

function lockedActionReason(action) {
    if (action?.request_kind === 'register_specification_source') {
        return action.reason_code === 'REPOSITORY_EVIDENCE_CAPABILITY_UNAVAILABLE'
            ? 'Specification source capture is unavailable on this runtime or filesystem. This action requires secure repository evidence capture support.'
            : 'Specification source registration is unavailable for the current repository binding.';
    }
    if (action?.request_kind === 'generate_vision_bootstrap') {
        return 'Vision generation unavailable.';
    }
    return 'Correction input unavailable.';
}

function stageReason(decision, actions, projections = {}) {
    const decisionAction = findDecisionAction(actions, decision);
    if (decisionAction?.availability === 'locked') {
        return lockedActionReason(decisionAction);
    }
    if (
        decision?.request_kind === 'start_sprint'
        && projections?.sprintStatus?.kind === 'ready'
        && sprintStartBinding(
            projections.sprintStatus.data,
            { decisions: [decision] },
            actions,
        )
    ) return 'Accepted Sprint plan is ready to start.';
    const blockers = Array.isArray(decision?.blockers) ? decision.blockers : [];
    const blocker = blockers.find((item) => typeof item?.message === 'string');
    if (blocker) return blocker.message;
    if (decision?.category === 'waiting') {
        return isActionableDecision(decision, actions)
            ? 'A human decision is pending.'
            : waitingReason(decision);
    }
    if (decision?.category === 'available') {
        return isActionableDecision(decision, actions)
            ? 'Ready for your input.'
            : waitingReason(decision);
    }
    return {
        blocked: 'Finish the previous stage first.',
        invalid: 'Resolve the current lifecycle conflict.',
    }[decision?.category] ?? 'This stage follows the current work.';
}

function lifecycleCardProjection(position, actions = [], projections = {}) {
    const cardActions = lifecycleCardActions(position, actions, projections);
    const decisions = Array.isArray(position?.decisions) ? position.decisions : [];
    const byStage = new Map();
    decisions.forEach((decision) => {
        const stage = decisionStage(decision);
        if (!stage) return;
        const current = byStage.get(stage);
        if (!current || compareLifecycleDecisions(decision, current, cardActions) > 0) {
            byStage.set(stage, decision);
        }
    });
    cardActions.forEach((action) => {
        const stage = REQUEST_STAGE[action.request_kind];
        if (stage && !byStage.has(stage)) {
            byStage.set(stage, { category: 'available', ...action });
        }
    });

    const activeIndexes = STAGES
        .map((stage, index) => (byStage.has(stage) ? index : null))
        .filter((index) => index !== null);
    const firstActive = activeIndexes.length > 0 ? Math.min(...activeIndexes) : -1;

    const cards = STAGES.map((stage, index) => {
        const decision = byStage.get(stage);
        if (!decision && firstActive >= 0 && index < firstActive) {
            return {
                stage,
                ...LIFECYCLE_CARD_STATES.complete,
            };
        }
        return {
            stage,
            status: stageStatus(decision, cardActions, projections),
            reason: decision ? stageReason(decision, cardActions, projections) : null,
            tone: stageTone(decision, cardActions),
        };
    });
    const cardByStage = new Map(cards.map((card) => [card.stage, card]));
    const setCard = (stage, state) => {
        Object.assign(cardByStage.get(stage), LIFECYCLE_CARD_STATES[state]);
    };

    const vision = projections?.vision ?? {};
    if (vision?.candidate && vision?.review?.state === 'pending') {
        setCard('Vision', 'pending_human');
    } else if (vision?.current) {
        setCard('Vision', 'complete');
    }

    const goal = projections?.goal ?? {};
    if (goal?.candidate && goal?.review?.state === 'pending') {
        setCard('Product Goal', 'pending_human');
    } else if (goal?.active) {
        setCard('Product Goal', 'active');
    }

    const specification = projections?.specification ?? {};
    if (specification?.candidate && specification?.review?.state === 'pending') {
        setCard('Specification', 'pending_human');
    } else if (specification?.current || specification?.review?.state === 'accepted') {
        setCard('Specification', 'complete');
    }

    if (projections?.sprintStatus?.kind === 'ready') {
        const sprintStatus = projections.sprintStatus.data?.sprint?.status;
        if (sprintStatus === 'active') {
            setCard('Sprint', 'complete');
            setCard('Execution', 'active');
        } else if (sprintStatus === 'completed') {
            setCard('Sprint', 'complete');
            setCard('Execution', 'complete');
        }
    }

    return cards;
}

function workflowPositionMarkup(position, actions = [], projections = {}) {
    const cards = lifecycleCardProjection(position, actions, projections);

    return `<ol class="grid min-w-0 grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-6">${cards.map((card) => {
        return `<li class="min-w-0 rounded-lg border px-3 py-2 ${card.tone}" data-lifecycle-card="${escapeWorkflowText(card.stage)}">
            <p class="break-words text-xs font-semibold">${escapeWorkflowText(card.stage)}</p>
            <p class="mt-1 text-xs font-medium">${escapeWorkflowText(card.status)}</p>
            ${card.reason ? `<p class="mt-1 break-words text-xs leading-4 opacity-80">${escapeWorkflowText(card.reason)}</p>` : ''}
        </li>`;
    }).join('')}</ol>`;
}

function questionListMarkup(questions) {
    return `<ul class="space-y-2">${questions.map((question) => `
        <li class="flex min-w-0 gap-3 text-sm leading-6 text-slate-800">
            <span class="material-symbols-outlined mt-0.5 shrink-0 text-accent" aria-hidden="true">help</span>
            <span class="min-w-0 break-words">${escapeWorkflowText(
                typeof question === 'string' ? question : question?.text,
            )}</span>
        </li>
    `).join('')}</ul>`;
}

function transcriptMarkup(transcript, label) {
    if (!Array.isArray(transcript) || transcript.length === 0) return '';
    return `<div class="mt-6 border-t border-slate-200 pt-5">
        <h3 class="text-sm font-semibold">${escapeWorkflowText(label)} transcript</h3>
        <ol class="mt-3 space-y-3">${transcript.map((turn, index) => `
            <li class="grid min-w-0 grid-cols-[2rem_minmax(0,1fr)] gap-3 text-sm leading-6">
                <span class="grid size-8 place-items-center rounded-lg bg-slate-100 text-xs font-semibold text-slate-600">${index + 1}</span>
                <p class="min-w-0 break-words text-slate-700">${escapeWorkflowText(turn?.user_text ?? '')}</p>
            </li>
        `).join('')}</ol>
    </div>`;
}

function candidateMarkup(candidate, label) {
    const components = candidate?.components;
    return `<div class="max-w-3xl border-l-4 border-accent pl-4">
        <p class="text-xs font-semibold uppercase text-accent">Exact ${escapeWorkflowText(label)} candidate</p>
        <p class="mt-2 break-words text-base font-semibold leading-7">${escapeWorkflowText(candidate?.statement ?? '')}</p>
        ${components && Object.keys(components).length > 0
            ? `<div class="mt-4">${humanValueMarkup(components)}</div>`
            : ''}
    </div>`;
}

const VISION_COMPONENT_LABELS = {
    project_name: 'Project name',
    target_user: 'Target user',
    problem: 'Problem',
    product_category: 'Product category',
    key_benefit: 'Key benefit',
    competitors: 'Alternatives',
    differentiator: 'Differentiator',
};

const VISION_SOURCE_LABELS = {
    evidence: { icon: 'source', label: 'Project evidence' },
    human: { icon: 'person', label: 'Human input' },
    inference: { icon: 'lightbulb', label: 'Inferred' },
};

function visionComponentLabel(value) {
    return VISION_COMPONENT_LABELS[value] ?? humanizeKey(value);
}

function visionAffectedMarkup(components) {
    const labels = (Array.isArray(components) ? components : [])
        .map(visionComponentLabel)
        .filter(Boolean);
    if (labels.length === 0) return '';
    return `<p class="mt-1 break-words text-xs text-slate-500">${escapeWorkflowText(labels.join(', '))}</p>`;
}

function visionSourceKindsMarkup(sourceKinds) {
    const sources = (Array.isArray(sourceKinds) ? sourceKinds : [])
        .map((kind) => VISION_SOURCE_LABELS[kind])
        .filter(Boolean);
    if (sources.length === 0) {
        return '<span class="text-xs text-slate-500">Basis pending</span>';
    }
    return `<ul class="flex min-w-0 flex-wrap gap-x-4 gap-y-1">${sources.map((source) => `
        <li class="inline-flex min-w-0 items-center gap-1 text-xs text-slate-600">
            <span class="material-symbols-outlined shrink-0 text-[1rem]" aria-hidden="true">${source.icon}</span>
            <span class="break-words">${source.label}</span>
        </li>
    `).join('')}</ul>`;
}

function visionComponentsMarkup(components) {
    const items = Array.isArray(components) ? components : [];
    return `<section class="vision-components min-w-0">
        <h3 class="text-sm font-semibold">Components and basis</h3>
        <dl class="mt-3 divide-y divide-slate-200 border-y border-slate-200">${items.map((component) => `
            <div class="vision-component-row grid min-w-0 gap-2 py-3">
                <dt class="break-words text-xs font-semibold uppercase text-slate-500">${escapeWorkflowText(visionComponentLabel(component?.name))}</dt>
                <dd class="min-w-0">
                    <p class="break-words text-sm leading-6 ${component?.value ? 'text-slate-800' : 'text-slate-500'}">${escapeWorkflowText(component?.value ?? 'Not yet defined')}</p>
                    <div class="mt-1">${visionSourceKindsMarkup(component?.source_kinds)}</div>
                </dd>
            </div>
        `).join('')}</dl>
    </section>`;
}

function visionAssumptionsMarkup(assumptions) {
    const items = Array.isArray(assumptions) ? assumptions : [];
    return `<section class="min-w-0">
        <h3 class="text-sm font-semibold">Assumptions</h3>
        ${items.length > 0 ? `<ul class="mt-3 space-y-3">${items.map((item) => `
            <li class="flex min-w-0 gap-2 border-l-2 border-amber-300 pl-3 text-sm leading-6 text-slate-700">
                <span class="material-symbols-outlined mt-0.5 shrink-0 text-amber-700" aria-hidden="true">lightbulb</span>
                <div class="min-w-0"><p class="break-words">${escapeWorkflowText(item?.text)}</p>${visionAffectedMarkup(item?.affected_components)}</div>
            </li>
        `).join('')}</ul>` : '<p class="mt-2 text-sm text-slate-500">None recorded.</p>'}
    </section>`;
}

function visionConflictsMarkup(conflicts) {
    const items = Array.isArray(conflicts) ? conflicts : [];
    return `<section class="min-w-0">
        <h3 class="text-sm font-semibold">Conflicts</h3>
        ${items.length > 0 ? `<ul class="mt-3 space-y-3">${items.map((item) => `
            <li class="flex min-w-0 gap-2 border-l-2 ${item?.status === 'resolved' ? 'border-emerald-300' : 'border-red-300'} pl-3 text-sm leading-6 text-slate-700">
                <span class="material-symbols-outlined mt-0.5 shrink-0 ${item?.status === 'resolved' ? 'text-emerald-700' : 'text-red-700'}" aria-hidden="true">${item?.status === 'resolved' ? 'check_circle' : 'error'}</span>
                <div class="min-w-0">
                    <p class="break-words">${escapeWorkflowText(item?.text)}</p>
                    ${visionAffectedMarkup(item?.affected_components)}
                    ${item?.resolution ? `<p class="mt-1 break-words text-xs text-slate-600"><strong>Resolution:</strong> ${escapeWorkflowText(item.resolution)}</p>` : ''}
                </div>
            </li>
        `).join('')}</ul>` : '<p class="mt-2 text-sm text-slate-500">None recorded.</p>'}
    </section>`;
}

function visionReviewMaterialMarkup(material, label) {
    return `<div class="vision-review-material max-w-4xl min-w-0">
        <div class="border-l-4 border-accent pl-4">
            <p class="text-xs font-semibold uppercase text-accent">${escapeWorkflowText(label)}</p>
            <p class="mt-2 break-words text-base font-semibold leading-7">${escapeWorkflowText(material?.statement)}</p>
        </div>
        <div class="vision-review-layout mt-6 grid min-w-0 gap-6">
            ${visionComponentsMarkup(material?.components)}
            <div class="grid min-w-0 content-start gap-6">
                ${visionAssumptionsMarkup(material?.assumptions)}
                ${visionConflictsMarkup(material?.conflicts)}
            </div>
        </div>
    </div>`;
}

function reviewControlsMarkup(scope, action) {
    if (!action) return '';
    return `<div class="mt-5 flex flex-wrap gap-3">
        <button type="button" data-review-scope="${scope}" data-review-decision="accepted" class="${BUTTON_PRIMARY}">
            <span class="material-symbols-outlined" aria-hidden="true">check</span><span>Accept</span>
        </button>
        <button type="button" data-review-scope="${scope}" data-review-decision="feedback" class="${BUTTON_SECONDARY}">
            <span class="material-symbols-outlined" aria-hidden="true">rate_review</span><span>Feedback</span>
        </button>
        <button type="button" data-review-scope="${scope}" data-review-decision="rejected" class="${BUTTON_DANGER}">
            <span class="material-symbols-outlined" aria-hidden="true">close</span><span>Reject</span>
        </button>
    </div>`;
}

function interviewFormMarkup(scope, questions, transcript, label) {
    return `<div class="interview-form-layout grid min-w-0 gap-6">
        <div class="min-w-0">
            <p class="mb-3 text-sm font-semibold">Focused questions</p>
            ${questions.length > 0
                ? questionListMarkup(questions)
                : '<p class="text-sm text-slate-500">No open questions recorded.</p>'}
            ${transcriptMarkup(transcript, label)}
        </div>
        <form data-interview-scope="${scope}" class="min-w-0 self-start border-l-2 border-slate-200 pl-4">
            <label for="${scope}-response" class="text-sm font-semibold">Your response</label>
            <textarea id="${scope}-response" rows="6" required
                class="mt-2 w-full resize-y rounded-lg border-slate-300 text-sm leading-6 focus:border-accent focus:ring-accent"></textarea>
            <p id="${scope}-response-status" hidden role="alert" aria-live="assertive"
                class="mt-3 rounded-lg border border-red-300 bg-red-50 px-3 py-2 text-sm text-red-800"></p>
            <div class="mt-3 flex justify-end">
                <button type="submit" class="${BUTTON_PRIMARY}">
                    <span class="material-symbols-outlined" aria-hidden="true">send</span><span data-interview-submit-label aria-live="polite">Send response</span>
                </button>
            </div>
        </form>
    </div>`;
}

function visionBootstrapContextMarkup(context) {
    const project = context?.project ?? {};
    return `<div class="grid min-w-0 gap-4 sm:grid-cols-2">
        <div class="min-w-0 border-l-2 border-slate-300 pl-3">
            <p class="text-xs font-semibold uppercase text-slate-500">Project</p>
            <p class="mt-1 break-words text-sm font-semibold text-slate-800">${escapeWorkflowText(project.name ?? 'Current Project')}</p>
            ${project.description ? `<p class="mt-1 break-words text-sm leading-6 text-slate-600">${escapeWorkflowText(project.description)}</p>` : ''}
        </div>
        <div class="min-w-0 border-l-2 border-slate-300 pl-3">
            <p class="text-xs font-semibold uppercase text-slate-500">Repository context</p>
            <p class="mt-1 text-sm text-slate-700">${context?.repository ? 'Attached' : 'Not attached'}</p>
        </div>
    </div>`;
}

function visionPanelMarkup(projection, actions = [], context = {}) {
    const failureMarkup = projection?.last_failure?.message
        ? `<p role="alert" class="mb-5 rounded-lg border border-red-300 bg-red-50 px-4 py-3 text-sm text-red-800">${escapeWorkflowText(projection.last_failure.message)}</p>`
        : '';
    const candidate = projection?.candidate;
    const reviewState = projection?.review?.state;
    const reviewAction = findAction(actions, 'decide_vision_review');
    if (candidate && reviewState === 'pending') {
        return `${failureMarkup}${visionReviewMaterialMarkup(candidate, 'Vision candidate')}${reviewControlsMarkup('vision', reviewAction)}`;
    }

    const respondAction = findAction(actions, 'record_vision_interview_turn');
    if (respondAction) {
        const material = projection?.draft ?? candidate;
        const questions = Array.isArray(material?.questions) ? material.questions : [];
        const feedback = ['feedback', 'rejected'].includes(reviewState)
            ? `<p class="mb-5 rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900"><strong>Review response:</strong> ${escapeWorkflowText(projection?.review?.rationale ?? 'Revise the Vision with the review in mind.')}</p>`
            : '';
        return `${failureMarkup}${feedback}${visionReviewMaterialMarkup(material, 'Vision draft')}<div class="mt-6">${interviewFormMarkup(
            'vision',
            questions,
            projection?.transcript ?? [],
            'Vision',
        )}</div>`;
    }

    const bootstrapAction = findAction(actions, 'generate_vision_bootstrap');
    if (bootstrapAction) {
        const bootstrapLocked = bootstrapAction.availability === 'locked';
        const current = projection?.current
            ? `<div class="mb-5 border-l-4 border-emerald-500 pl-4">
                <p class="text-xs font-semibold uppercase text-emerald-700">Accepted Vision</p>
                <p class="mt-2 break-words text-base font-semibold leading-7">${escapeWorkflowText(projection.current.statement)}</p>
            </div>`
            : '';
        return `${failureMarkup}${current}<p class="mb-4 text-sm leading-6 text-slate-600">Draft from available Project context.</p>
            ${visionBootstrapContextMarkup(context)}
            <button type="button" data-direct-action="generate_vision_bootstrap" data-action-availability="${bootstrapLocked ? 'locked' : 'available'}" class="mt-5 ${BUTTON_PRIMARY}"${bootstrapLocked ? ' disabled aria-disabled="true"' : ''}>
                <span class="material-symbols-outlined" aria-hidden="true">auto_awesome</span><span>${bootstrapLocked ? 'Vision generation unavailable' : 'Generate Vision draft'}</span>
            </button>`;
    }

    if (projection?.current) {
        const revisionAction = findAction(actions, 'begin_vision_revision');
        return `${failureMarkup}<div class="max-w-3xl border-l-4 border-emerald-500 pl-4">
            <p class="text-xs font-semibold uppercase text-emerald-700">Accepted Vision</p>
            <p class="mt-2 break-words text-base font-semibold leading-7">${escapeWorkflowText(projection.current.statement)}</p>
        </div>
        ${revisionAction ? `<button type="button" data-vision-revision="true" class="mt-5 ${BUTTON_SECONDARY}"><span class="material-symbols-outlined" aria-hidden="true">edit</span><span>Revise Vision</span></button>` : ''}`;
    }

    return `${failureMarkup}<p class="text-sm text-slate-600">Vision is waiting for the current lifecycle state.</p>`;
}

function acceptedVisionMarkup(acceptedVision) {
    if (!acceptedVision) return '';
    return `<aside class="mb-5 border-l-2 border-slate-300 pl-4">
        <p class="text-xs font-semibold uppercase text-slate-500">Accepted Vision context</p>
        <p class="mt-1 break-words text-sm leading-6 text-slate-700">${escapeWorkflowText(acceptedVision.statement)}</p>
    </aside>`;
}

function goalOutcomeMarkup(projection, actions) {
    if (projection?.outcome) {
        return `<div class="border-l-4 border-slate-400 pl-4">
            <p class="text-xs font-semibold uppercase text-slate-500">Goal ${escapeWorkflowText(projection.outcome.outcome)}</p>
            <p class="mt-2 break-words text-sm leading-6 text-slate-700">${escapeWorkflowText(projection.outcome.rationale)}</p>
        </div>`;
    }
    const fulfill = findAction(actions, 'fulfill_product_goal');
    const abandon = findAction(actions, 'abandon_product_goal');
    if (!fulfill && !abandon) return '';
    return `<div class="mt-5 flex flex-wrap gap-3">
        ${fulfill ? `<button type="button" data-goal-outcome="fulfilled" class="${BUTTON_PRIMARY}"><span class="material-symbols-outlined" aria-hidden="true">task_alt</span><span>Fulfill Goal</span></button>` : ''}
        ${abandon ? `<button type="button" data-goal-outcome="abandoned" class="${BUTTON_DANGER}"><span class="material-symbols-outlined" aria-hidden="true">flag</span><span>Abandon Goal</span></button>` : ''}
    </div>`;
}

function productGoalPanelMarkup(projection, actions = []) {
    const visionContext = acceptedVisionMarkup(projection?.accepted_vision);
    if (!projection?.accepted_vision) {
        return '<p class="text-sm text-slate-600">Accept the Project Vision before setting a Product Goal.</p>';
    }

    const candidate = projection?.candidate;
    const reviewState = projection?.review?.state;
    const reviewAction = findAction(actions, 'decide_product_goal_review');
    if (candidate && reviewState === 'pending') {
        return `${visionContext}${candidateMarkup(candidate, 'Product Goal')}${reviewControlsMarkup('goal', reviewAction)}`;
    }

    const respondAction = findAction(actions, 'record_product_goal_interview_turn');
    if (respondAction) {
        const questions = Array.isArray(projection?.effective_questions?.questions)
            ? projection.effective_questions.questions
            : [];
        const feedback = ['feedback', 'rejected'].includes(reviewState)
            ? `<p class="mb-5 rounded-lg border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900"><strong>Review response:</strong> ${escapeWorkflowText(projection?.review?.rationale ?? 'Revise the Product Goal with the review in mind.')}</p>`
            : '';
        return `${visionContext}${feedback}<p class="mb-5 text-sm font-semibold">Product Goal interview</p>${interviewFormMarkup(
            'goal',
            questions,
            projection?.transcript ?? [],
            'Product Goal',
        )}`;
    }

    if (projection?.active) {
        return `${visionContext}<div class="max-w-3xl border-l-4 border-sky-500 pl-4">
            <p class="text-xs font-semibold uppercase text-sky-700">Active Product Goal</p>
            <p class="mt-2 break-words text-base font-semibold leading-7">${escapeWorkflowText(projection.active.statement)}</p>
        </div>${goalOutcomeMarkup(projection, actions)}`;
    }

    return `${visionContext}${goalOutcomeMarkup(projection, actions) || '<p class="text-sm text-slate-600">Product Goal is waiting for the current lifecycle state.</p>'}`;
}

function specificationSourceSubmission(actions, sourcePath, preparationCapability, adrPathsText) {
    return {
        action: captureAction(findAction(actions, 'register_specification_source')),
        fields: {
            source_path: String(sourcePath ?? '').trim(),
            preparation_capability: String(preparationCapability ?? '').trim(),
            adr_paths: String(adrPathsText ?? '')
                .split(/\r?\n/)
                .map((path) => path.trim())
                .filter(Boolean),
        },
    };
}

function repositoryBindingRecoveryDisplay(value) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
    const fields = ['reason_code', 'cause', 'recorded_binding_id', 'recorded_dirty', 'observed_dirty', 'changed_fields', 'action'];
    const changedFields = ['worktree', 'git_directory', 'head', 'branch', 'detached_head', 'working_tree_status', 'remotes'];
    if (Object.keys(value).length !== fields.length || Object.keys(value).some((key) => !fields.includes(key))
        || value.reason_code !== 'REPOSITORY_PROVENANCE_STALE'
        || !['WORKTREE_CHANGED', 'REPOSITORY_IDENTITY_CHANGED', 'INSPECTION_UNAVAILABLE'].includes(value.cause)
        || !positiveInteger(value.recorded_binding_id)
        || typeof value.recorded_dirty !== 'boolean'
        || (value.observed_dirty !== null && typeof value.observed_dirty !== 'boolean')
        || value.action !== 'refresh_repository_binding'
        || !Array.isArray(value.changed_fields)
        || value.changed_fields.some((field) => !changedFields.includes(field))
        || new Set(value.changed_fields).size !== value.changed_fields.length
        || value.changed_fields.some((field, index) => index > 0 && changedFields.indexOf(field) <= changedFields.indexOf(value.changed_fields[index - 1]))
        || (value.cause === 'INSPECTION_UNAVAILABLE' && (value.observed_dirty !== null || value.changed_fields.length !== 0))) return null;
    return { ...value, changed_fields: [...value.changed_fields] };
}

function repositoryBindingRecoveryMarkup(recovery, context) {
    const display = repositoryBindingRecoveryDisplay(recovery);
    if (!display || !['locked', 'preview', 'registration'].includes(context)) return '';
    const outcome = {
        locked: 'Specification source registration is locked because the repository observation is stale.',
        preview: 'The source package could not be checked because the repository observation is stale. Nothing was registered.',
        registration: 'Specification source registration failed. No source was registered by this attempt.',
    }[context];
    const locationChanged = display.changed_fields.some((field) => ['worktree', 'git_directory', 'remotes'].includes(field));
    const cause = display.cause === 'WORKTREE_CHANGED'
        ? 'The working tree changed since the saved repository inspection.'
        : (display.cause === 'INSPECTION_UNAVAILABLE'
            ? 'The repository could not be inspected at the failed check.'
            : (locationChanged ? 'The repository location or details changed since the saved inspection.' : 'The repository revision changed since the saved inspection.'));
    const currentSource = lifecycleState.specification?.source_binding?.state === 'current';
    return `<section data-repository-binding-recovery="${context}" data-recorded-binding-id="${display.recorded_binding_id}" role="alert" class="max-w-3xl space-y-3 rounded-lg border border-amber-300 bg-amber-50 p-4 text-sm leading-6 text-amber-950">
        <p data-repository-recovery-outcome="true" class="font-semibold">${outcome}</p>
        <p data-repository-recovery-cause="true">${cause}</p>
        <p data-repository-recovery-recorded="true">Recorded working tree: ${display.recorded_dirty ? 'Dirty' : 'Clean'}</p>
        ${display.observed_dirty === null ? '' : `<p data-repository-recovery-observed="true">At the failed check: ${display.observed_dirty ? 'Dirty' : 'Clean'}</p>`}
        <p>Refresh the repository binding, check the selected package again, then retry registration. Your entered fields are retained.</p>
        ${currentSource ? '<p data-repository-recovery-current-source="true">Refreshing records a new repository observation. The current registered source will stop being current until a source is registered for the new binding.</p>' : ''}
        <button type="button" data-repository-recovery-action="refresh" class="${BUTTON_SECONDARY}"><span>Refresh repository binding</span></button>
        <p data-repository-recovery-feedback="true" role="status" aria-live="polite" aria-atomic="true"></p>
    </section>`;
}

function sourceRegistrationRecoveryFromError(error) {
    return error?.status >= 400 && error.status <= 599 && error.code === 'REPOSITORY_PROVENANCE_STALE'
        ? repositoryBindingRecoveryDisplay(error.repositoryRecovery) : null;
}

function specificationSourceRecoveryNotice() {
    const repository = lifecycleState.repository?.repository;
    const stored = specificationSourceRecoveries.get(selectedProjectId);
    const storedMatchesBinding = stored && stored.recovery.recorded_binding_id === repository?.repository_binding_id && stored.worktreePath === repository?.worktree_path;
    if (storedMatchesBinding && stored.dashboardGeneration === lastSuccessfulDashboardLoadSequence) return stored;
    if (stored) specificationSourceRecoveries.delete(selectedProjectId);
    const action = findAction(lifecycleState.actions, 'register_specification_source');
    const recovery = action?.availability === 'locked' ? repositoryBindingRecoveryDisplay(action.repository_recovery) : null;
    if (!recovery || recovery.recorded_binding_id !== repository?.repository_binding_id) return null;
    const notice = {
        recovery, context: 'locked', worktreePath: repository.worktree_path, feedback: '',
        dashboardGeneration: lastSuccessfulDashboardLoadSequence,
    };
    if (storedMatchesBinding && stored.feedbackError && stored.feedback === 'Repository binding refresh failed. Your entered fields are retained. Try refreshing again.') {
        notice.feedback = stored.feedback;
        notice.feedbackError = true;
        specificationSourceRecoveries.set(selectedProjectId, notice);
    }
    return notice;
}

function showSpecificationSourceRecovery(recovery, context) {
    specificationSourceRecoveries.set(selectedProjectId, {
        recovery, context, worktreePath: lifecycleState.repository?.repository?.worktree_path, feedback: '',
        dashboardGeneration: lastSuccessfulDashboardLoadSequence,
    });
    renderDashboard();
}

function clearSpecificationSourceRecovery() {
    specificationSourceRecoveries.delete(selectedProjectId);
    const region = document.querySelector('[data-repository-binding-recovery]');
    if (region) region.hidden = true;
}

function specificationSourceRegistrationMarkup(actions) {
    const action = findAction(actions, 'register_specification_source');
    const staleLocked = action?.availability === 'locked' && repositoryBindingRecoveryDisplay(action.repository_recovery);
    if (action?.availability === 'locked' && !staleLocked) {
        return `<p role="alert" class="text-sm text-red-700">${escapeWorkflowText(lockedActionReason(action))}</p>`;
    }
    const disabled = staleLocked ? ' disabled aria-disabled="true"' : '';
    return action
        ? `<form data-specification-source-form="true" class="max-w-3xl space-y-4">
                <p class="text-sm leading-6 text-slate-600">Register the repository document that contains the external Specification source.</p>
                <div>
                    <label for="specification-source-path" class="text-sm font-semibold">Source path</label>
                    <input id="specification-source-path" name="source_path" type="text" required autocomplete="off" placeholder="specification.md"${disabled} class="mt-1.5 w-full rounded-lg border-slate-300 font-mono text-sm focus:border-accent focus:ring-accent" />
                    <p class="mt-1 text-xs leading-5 text-slate-500">Use a repository-relative path.</p>
                </div>
                <div>
                    <label for="specification-adr-paths" class="text-sm font-semibold">Applicable ADR paths <span class="font-normal text-slate-500">(optional)</span></label>
                    <textarea id="specification-adr-paths" name="adr_paths" rows="3" placeholder="docs/adr/0001-decision.md"${disabled} class="mt-1.5 w-full resize-y rounded-lg border-slate-300 font-mono text-sm focus:border-accent focus:ring-accent"></textarea>
                    <p class="mt-1 text-xs leading-5 text-slate-500">Enter one repository-relative ADR path per line.</p>
                </div>
                <div>
                    <label for="specification-preparation-capability" class="text-sm font-semibold">Preparation capability</label>
                    <select id="specification-preparation-capability" name="preparation_capability" required${disabled} class="mt-1.5 w-full rounded-lg border-slate-300 text-sm focus:border-accent focus:ring-accent">
                        <option value="">Select the capability that prepared this source</option>
                        <option value="grill-with-docs">grill-with-docs</option>
                    </select>
                    <p class="mt-1 text-xs leading-5 text-slate-500">External preparation attestation. AgileForge does not infer or prove the agent's reasoning.</p>
                </div>
                <div class="rounded-lg border border-slate-200 bg-slate-50 px-4 py-3 text-sm leading-6 text-slate-600">
                    <p>Root CONTEXT.md is captured automatically when present; its absence is recorded.</p>
                    <p class="mt-1">The secure host check allows up to 96 KiB per document and 192 KiB for the complete package. No provider run is performed while checking source sizes.</p>
                </div>
                <p data-specification-source-status="true" role="status" aria-live="polite" aria-atomic="true" class="text-sm text-slate-700">Check the selected package to show its exact captured sizes before registration.</p>
                <div class="flex flex-wrap gap-3">
                    <button type="button" data-specification-source-preview="true"${disabled} class="${BUTTON_SECONDARY}"><span>Check selected package</span></button>
                    <button type="submit"${disabled} class="${BUTTON_PRIMARY}"><span class="material-symbols-outlined" aria-hidden="true">inventory_2</span><span>Register Specification source</span></button>
                </div>
            </form>`
        : '';
}

function currentSpecificationSourceDisplay(source) {
    if (!source || typeof source !== 'object') return null;
    const sourcePath = source?.source?.relative_path;
    const preparationCapability = source?.preparation_capability;
    if (typeof sourcePath !== 'string' || !sourcePath.trim()
        || typeof preparationCapability !== 'string' || !preparationCapability.trim()
        || !Array.isArray(source.adrs)) return null;
    const adrPaths = source.adrs.map((adr) => adr?.relative_path);
    if (adrPaths.some((path) => typeof path !== 'string' || !path.trim())) return null;
    return { sourcePath, preparationCapability, adrPaths };
}

function currentSpecificationSourceMarkup(source, display = currentSpecificationSourceDisplay(source)) {
    if (source === null || source === undefined) return '';
    if (!display) {
        return `<section data-current-specification-source-unavailable="true" role="alert" class="max-w-3xl rounded-lg border border-red-300 bg-red-50 p-4 text-sm leading-6 text-red-900">Current Specification source evidence is unavailable. Source registration and structuring controls are unavailable until the current source projection is complete.</section>`;
    }
    const adrs = display.adrPaths.length ? display.adrPaths.join(', ') : 'No ADRs';
    return `<section data-current-specification-source="true" role="status" class="max-w-3xl rounded-lg border border-sky-200 bg-sky-50 p-4">
        <p class="text-sm font-semibold text-sky-950">Current registered Specification source</p>
        <dl class="mt-3 grid gap-3 text-sm sm:grid-cols-3">
            <div class="min-w-0"><dt class="font-semibold text-slate-700">Source path</dt><dd class="mt-1 break-anywhere font-mono text-slate-900">${escapeWorkflowText(display.sourcePath)}</dd></div>
            <div class="min-w-0"><dt class="font-semibold text-slate-700">Applicable ADRs</dt><dd class="mt-1 break-anywhere font-mono text-slate-900">${escapeWorkflowText(adrs)}</dd></div>
            <div class="min-w-0"><dt class="font-semibold text-slate-700">Preparation capability</dt><dd class="mt-1 break-words font-mono text-slate-900">${escapeWorkflowText(display.preparationCapability)}</dd></div>
        </dl>
    </section>`;
}

function specificationRevisionRegistrationMarkup(registration, sourceBindingState) {
    if (!registration) return '';
    const guidance = sourceBindingState === 'different_binding'
        ? 'Check and register a source for the active repository binding, even when the external Specification source itself has not changed.'
        : 'Choose this path only when the external Specification source itself changed.';
    return `<details data-specification-revision-registration="true" class="max-w-3xl rounded-lg border border-slate-200 bg-white p-4">
        <summary class="cursor-pointer text-sm font-semibold text-slate-800">Register a revised source</summary>
        <div class="mt-4 border-t border-slate-200 pt-4">
            <p class="mb-4 text-sm leading-6 text-slate-600">${guidance}</p>
            ${registration}
        </div>
    </details>`;
}

function acceptedSpecificationMarkup(current) {
    if (!current) return '';
    return `<div class="max-w-4xl space-y-3">
        <p class="text-sm font-semibold text-slate-700">Accepted Specification</p>
        <pre class="whitespace-pre-wrap break-words rounded-lg border border-slate-300 bg-white p-4 font-mono text-sm leading-6">${escapeWorkflowText(current.candidate?.rendered_markdown ?? '')}</pre>
    </div>`;
}

function singleDecisionReference(decision, factType) {
    const matches = (Array.isArray(decision?.fact_references)
        ? decision.fact_references
        : []
    ).filter((item) => item?.fact_type === factType);
    return matches.length === 1 ? matches[0] : null;
}

function referenceMatches(reference, id, fingerprint) {
    return reference?.fact_id === String(id)
        && reference?.fingerprint === fingerprint;
}

function captureSpecificationStructuringBinding(state) {
    const action = captureAction(findAction(state?.actions, 'structure_specification'));
    const decisions = (Array.isArray(state?.position?.decisions)
        ? state.position.decisions
        : []
    ).filter((decision) => decision?.node_id === 'specification.structure'
        && decision?.request_kind === 'structure_specification'
        && decision?.category === 'available');
    if (!action || decisions.length !== 1) return null;
    const decision = decisions[0];
    if (typeof decision.decision_fingerprint !== 'string'
        || !decision.decision_fingerprint) return null;
    const projection = state?.specification ?? {};
    const candidate = projection.candidate;
    if (!candidate) {
        const candidateReference = singleDecisionReference(
            decision,
            'specification_candidate',
        );
        const sourceReference = singleDecisionReference(
            decision,
            'specification_source',
        );
        if (!referenceMatches(
            sourceReference,
            projection.source?.specification_source_id,
            projection.source?.source_fingerprint,
        )) return null;
        const revisedSource = decision.reason_code === 'SPECIFICATION_REVISION_REQUIRED'
            && typeof candidateReference?.fact_id === 'string'
            && Boolean(candidateReference.fact_id)
            && typeof candidateReference?.fingerprint === 'string'
            && Boolean(candidateReference.fingerprint);
        if (candidateReference && !revisedSource) return null;
        return {
            action,
            expectedDecision: decision.decision_fingerprint,
            mode: revisedSource ? 'revised-source' : 'structure',
        };
    }
    if (projection.review?.state !== 'feedback') return null;
    const source = projection.source;
    const candidateReference = singleDecisionReference(
        decision,
        'specification_candidate',
    );
    const sourceReference = singleDecisionReference(
        decision,
        'specification_source',
    );
    if (!source
        || !referenceMatches(
            candidateReference,
            candidate.specification_candidate_id,
            candidate.candidate_fingerprint,
        )
        || !referenceMatches(
            sourceReference,
            source.specification_source_id,
            source.source_fingerprint,
        )) return null;
    const sameSource = candidate.specification_source_id
            === source.specification_source_id
        && candidate.registered_source_fingerprint === source.source_fingerprint;
    let mode = null;
    if ((decision.reason_code === 'SPECIFICATION_FEEDBACK_RETRY_AVAILABLE'
            || decision.reason_code === 'SPECIFICATION_STRUCTURER_FAILED')
        && sameSource) {
        mode = 'same-source-feedback';
    } else if (decision.reason_code === 'SPECIFICATION_REVISION_REQUIRED'
        && !sameSource) {
        mode = 'revised-source';
    }
    return mode
        ? { action, expectedDecision: decision.decision_fingerprint, mode }
        : null;
}

function captureSpecificationSourceRegistrationBinding(state) {
    const action = captureAction(
        findAction(state?.actions, 'register_specification_source'),
    );
    const decisions = (Array.isArray(state?.position?.decisions)
        ? state.position.decisions
        : []
    ).filter((decision) => decision?.node_id === 'specification.source.register'
        && decision?.request_kind === 'register_specification_source'
        && decision?.category === 'available');
    if (!action || action.availability === 'locked' || decisions.length !== 1) return null;
    const decision = decisions[0];
    if (typeof decision.decision_fingerprint !== 'string'
        || !decision.decision_fingerprint) return null;
    const projection = state?.specification ?? {};
    const sourceReference = singleDecisionReference(
        decision,
        'specification_source',
    );
    const candidateReference = singleDecisionReference(
        decision,
        'specification_candidate',
    );
    if (sourceReference && !referenceMatches(
        sourceReference,
        projection.source?.specification_source_id,
        projection.source?.source_fingerprint,
    )) return null;
    if (candidateReference && !referenceMatches(
        candidateReference,
        projection.candidate?.specification_candidate_id,
        projection.candidate?.candidate_fingerprint,
    )) return null;
    if (projection.review?.state === 'feedback'
        && (decision.reason_code
                !== 'SPECIFICATION_FEEDBACK_SOURCE_REVISION_AVAILABLE'
            || !sourceReference
            || !candidateReference)) return null;
    return {
        action,
        expectedDecision: decision.decision_fingerprint,
    };
}

function specificationFeedbackContinuationMarkup(
    projection,
    actions,
    revisedRegistration,
    position,
) {
    if (projection?.review?.state !== 'feedback') return revisedRegistration;
    const binding = captureSpecificationStructuringBinding({
        actions,
        position,
        specification: projection,
    });
    if (!binding) return revisedRegistration;
    const rationale = projection.review.rationale
        ? `<p class="mt-2 text-sm leading-6 text-amber-900"><strong>Feedback:</strong> ${escapeWorkflowText(projection.review.rationale)}</p>`
        : '';
    const sameSource = binding.mode === 'same-source-feedback';
    const instruction = sameSource
        ? 'Retry with the unchanged registered source when the candidate transformation needs correction.'
        : 'Structure the genuinely revised source that is now registered.';
    const label = sameSource
        ? 'Retry structuring from unchanged source'
        : 'Structure revised source';
    return `<section data-specification-feedback-continuation="true" class="mt-5 max-w-4xl rounded-lg border border-amber-300 bg-amber-50 p-5">
        <p class="text-sm font-semibold text-amber-950">Choose how to address Specification Feedback</p>
        ${rationale}
        <p class="mt-4 text-sm leading-6 text-slate-700">${instruction}</p>
        ${specificationStructuringActionMarkup(label, 'refresh')}
        ${revisedRegistration}
    </section>`;
}

function specificationStructuringActionMarkup(label, icon) {
    return `<div data-specification-structuring-action="true" class="mt-4">
        <button type="button" data-direct-action="structure_specification" class="${BUTTON_PRIMARY}">
            <span class="material-symbols-outlined" aria-hidden="true">${icon}</span>
            <span data-specification-structuring-label="true">${label}</span>
        </button>
        <p data-specification-structuring-status="true" hidden role="status" aria-live="polite" aria-atomic="true"
            class="mt-3 text-sm leading-6 text-slate-700"></p>
    </div>`;
}

function specificationPanelMarkup(projection, actions = [], position = {}) {
    const candidate = projection?.candidate;
    const source = projection?.source;
    const hasCurrentSource = source !== null && source !== undefined;
    const sourceDisplay = currentSpecificationSourceDisplay(source);
    const hasValidCurrentSource = sourceDisplay !== null;
    const registration = hasCurrentSource && !hasValidCurrentSource
        ? ''
        : specificationSourceRegistrationMarkup(actions);
    const currentSource = currentSpecificationSourceMarkup(source, sourceDisplay);
    const revisedRegistration = hasValidCurrentSource || projection?.current
        ? specificationRevisionRegistrationMarkup(registration, projection?.source_binding?.state)
        : registration;
    const notice = specificationSourceRecoveryNotice();
    const recovery = notice ? repositoryBindingRecoveryMarkup(notice.recovery, notice.context) : '';
    const withSourceState = (markup) => {
        const content = [recovery, markup].filter(Boolean).join('');
        return hasCurrentSource ? `<div data-specification-source-state="true" class="space-y-5">${content}</div>` : content;
    };
    if (!candidate) {
        const structureBinding = hasValidCurrentSource
            ? captureSpecificationStructuringBinding({
                actions,
                position,
                specification: projection,
            })
            : null;
        const revisedSource = structureBinding?.mode === 'revised-source';
        const structure = structureBinding
            ? `<div class="max-w-3xl">
                <p class="mb-4 text-sm leading-6 text-slate-600">${revisedSource ? 'Structure the genuinely revised registered source with exact prior review lineage.' : 'Structure the registered source into an exact reviewable Specification candidate.'}</p>
                ${specificationStructuringActionMarkup(
                    revisedSource ? 'Structure revised source' : 'Structure Specification',
                    'schema',
                )}
            </div>`
            : '';
        const accepted = acceptedSpecificationMarkup(projection?.current);
        const acceptedSource = projection?.source_binding?.accepted_source;
        const rebound = accepted && projection?.source_binding?.state === 'different_binding'
            && positiveInteger(acceptedSource?.specification_source_id)
            && isSha256Fingerprint(acceptedSource?.source_fingerprint)
            && positiveInteger(acceptedSource?.repository_binding_id)
            && positiveInteger(projection.source_binding.active_repository_binding_id);
        const current = rebound
            ? `<section data-accepted-specification-context="true" data-specification-source-id="${acceptedSource.specification_source_id}" data-source-fingerprint="${escapeWorkflowText(acceptedSource.source_fingerprint)}" data-repository-binding-id="${acceptedSource.repository_binding_id}" data-active-repository-binding-id="${projection.source_binding.active_repository_binding_id}" class="space-y-3">
                <p class="max-w-3xl text-sm leading-6 text-slate-700">The accepted Specification remains available. Its source was registered under an earlier repository binding and is not the current source for this binding.</p>${accepted}
            </section>` : accepted;
        if (revisedSource) {
            return withSourceState([
                current,
                currentSource,
                `<section data-specification-feedback-continuation="true" class="max-w-4xl space-y-5 rounded-lg border border-amber-300 bg-amber-50 p-5">
                    ${structure}
                    ${revisedRegistration}
                </section>`,
            ].filter(Boolean).join(''));
        }
        const markup = [current, currentSource, revisedRegistration, structure]
            .filter(Boolean).join('');
        return withSourceState(markup)
            || '<p class="text-sm text-slate-600">Specification preparation is waiting for the current lifecycle state.</p>';
    }
    const review = projection?.review;
    const reviewAction = findAction(actions, 'decide_specification');
    const decisionCopy = review?.state && review.state !== 'pending'
        ? `<p class="mb-4 text-sm font-semibold text-slate-700">Review: ${escapeWorkflowText(humanizeKey(review.state))}</p>`
        : '<p class="mb-4 text-sm font-semibold text-slate-700">Exact Specification candidate</p>';
    const controls = review?.state === 'pending'
        ? reviewControlsMarkup('specification', reviewAction)
        : '';
    const reentry = review?.state === 'pending'
        ? ''
        : (hasValidCurrentSource ? specificationFeedbackContinuationMarkup(
            projection,
            actions,
            revisedRegistration,
            position,
        ) : '');
    return withSourceState(`${currentSource}<div class="max-w-4xl">${decisionCopy}<pre class="whitespace-pre-wrap break-words rounded-lg border border-slate-300 bg-white p-4 font-mono text-sm leading-6">${escapeWorkflowText(candidate.rendered_markdown ?? '')}</pre></div>
        ${controls}${reentry}`);
}

function findingMarkup(finding) {
    const message = typeof finding === 'string' ? finding : finding?.message;
    if (!message) return '';
    return `<li class="flex min-w-0 gap-2 text-sm leading-6 text-slate-700">
        <span class="material-symbols-outlined mt-0.5 shrink-0 text-amber-700" aria-hidden="true">warning</span>
        <span class="min-w-0 break-words">${escapeWorkflowText(message)}</span>
    </li>`;
}

function formatInspectedAt(value) {
    if (!value) return 'Not available';
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    return date.toLocaleString(undefined, {
        dateStyle: 'medium',
        timeStyle: 'short',
    });
}

function repositoryPanelMarkup(projection) {
    const repository = projection?.repository;
    if (!repository) {
        return `<p class="mb-4 text-sm text-slate-600">No repository is attached.</p>
            <button type="button" data-repository-action="attach" class="${BUTTON_PRIMARY}"><span class="material-symbols-outlined" aria-hidden="true">folder_open</span><span>Attach</span></button>`;
    }

    const shortSha = String(repository.head_sha ?? '').slice(0, 8);
    const location = repository.detached_head
        ? `Detached at ${shortSha}`
        : (repository.branch_name || 'Branch unavailable');
    const warnings = Array.isArray(repository.warnings) ? repository.warnings : [];
    return `<div class="grid min-w-0 gap-5 sm:grid-cols-2 lg:grid-cols-4">
        <div class="min-w-0">
            <p class="text-xs font-semibold uppercase text-slate-500">Path</p>
            <p class="mt-1 break-anywhere font-mono text-sm">${escapeWorkflowText(repository.worktree_path)}</p>
        </div>
        <div class="min-w-0">
            <p class="text-xs font-semibold uppercase text-slate-500">Revision</p>
            <p class="mt-1 break-words text-sm font-medium">${escapeWorkflowText(location)}</p>
            ${repository.detached_head ? '' : `<p class="mt-1 font-mono text-xs text-slate-500">${escapeWorkflowText(shortSha)}</p>`}
        </div>
        <div class="min-w-0">
            <p class="text-xs font-semibold uppercase text-slate-500">Recorded working tree</p>
            <p class="mt-1 text-sm font-semibold ${repository.dirty ? 'text-amber-800' : 'text-emerald-700'}">${repository.dirty ? 'Dirty' : 'Clean'}</p>
        </div>
        <div class="min-w-0">
            <p class="text-xs font-semibold uppercase text-slate-500">Inspected</p>
            <p class="mt-1 break-words text-sm">${escapeWorkflowText(formatInspectedAt(repository.inspected_at))}</p>
        </div>
    </div>
    ${warnings.length > 0 ? `<ul class="mt-5 space-y-2 rounded-lg border border-amber-300 bg-amber-50 px-4 py-3">${warnings.map(findingMarkup).join('')}</ul>` : ''}
    <div class="mt-5 flex flex-wrap gap-3">
        <button type="button" data-repository-action="attach" class="${BUTTON_SECONDARY}"><span class="material-symbols-outlined" aria-hidden="true">drive_file_move</span><span>Replace</span></button>
        <button type="button" data-repository-action="refresh" class="${BUTTON_SECONDARY}"><span class="material-symbols-outlined" aria-hidden="true">refresh</span><span>Refresh</span></button>
    </div>`;
}

function reviewObject(value) {
    return value && typeof value === 'object' && !Array.isArray(value) ? value : null;
}

function reviewItems(value) {
    return Array.isArray(value) ? value : null;
}

function reviewValue(value) {
    if (value === null || value === undefined || value === '') return 'Not specified';
    if (typeof value === 'boolean') return value ? 'Yes' : 'No';
    return String(value);
}

function sprintOwnerKindLabel(kind) {
    return {
        solo_project: 'Solo project',
        named_team: 'Named team',
        legacy_named_team: 'Legacy named team',
    }[kind] ?? 'Unknown owner';
}

const validatedSprintOwnerProjections = new WeakMap();

function sprintOwnerProjectionShape(value) {
    const owner = reviewObject(value);
    if (!owner || typeof owner !== 'object' || Array.isArray(owner)) return null;
    if (!['solo_project', 'named_team', 'legacy_named_team'].includes(owner.kind)) return null;
    if (typeof owner.key !== 'string' || !owner.key.trim()) return null;
    if (typeof owner.label !== 'string' || !owner.label.trim()) return null;
    if (typeof owner.display_label !== 'string' || !owner.display_label.trim()) return null;
    if (owner.display_label.includes(owner.key)) return null;
    if (owner.kind === 'solo_project') {
        if (!owner.display_label.startsWith('Solo operator for ')) return null;
        if (owner.label !== `[${owner.key}] ${owner.display_label}`) return null;
    } else if (owner.display_label !== owner.label) {
        return null;
    }
    return owner;
}

function sprintOwnerDisplayProjection(value, projectId) {
    const owner = sprintOwnerProjectionShape(value);
    if (!owner || validatedSprintOwnerProjections.get(owner) !== projectId) return null;
    return owner;
}

async function validateSprintOwnerProjection(value, projectId) {
    const owner = sprintOwnerProjectionShape(value);
    if (!owner || !Number.isInteger(projectId) || projectId < 1) return null;
    let expectedKey;
    if (owner.kind === 'solo_project') {
        expectedKey = `agileforge:sprint-owner:solo-project:v1:project:${projectId}`;
    } else {
        if (owner.kind === 'named_team' && (
            owner.label !== owner.label.trim()
            || sprintOwnerNamespaceCasefold(owner.label).startsWith('[agileforge:sprint-owner:')
        )) return null;
        if (!crypto?.subtle || typeof TextEncoder !== 'function') return null;
        const digest = await crypto.subtle.digest(
            'SHA-256',
            new TextEncoder().encode(owner.label),
        );
        const hex = Array.from(new Uint8Array(digest), (byte) => (
            byte.toString(16).padStart(2, '0')
        )).join('');
        const kind = owner.kind === 'named_team' ? 'named-team' : 'legacy-named-team';
        expectedKey = `agileforge:sprint-owner:${kind}:v1:sha256:${hex}`;
    }
    if (owner.key !== expectedKey) return null;
    validatedSprintOwnerProjections.set(owner, projectId);
    return owner;
}

function positiveInteger(value) {
    return Number.isSafeInteger(value) && value > 0;
}

function exactFactReference(decision, factType, factId, fingerprint) {
    const references = Array.isArray(decision?.fact_references)
        ? decision.fact_references
        : [];
    const matches = references.filter((reference) => reference?.fact_type === factType);
    return isSha256Fingerprint(fingerprint)
        && matches.length === 1
        && matches[0].fact_id === String(factId)
        && matches[0].fingerprint === fingerprint;
}

async function validateSprintStatusProjection(value, projectId) {
    const data = reviewObject(value);
    const sprint = reviewObject(data?.sprint);
    const plan = reviewObject(data?.accepted_plan);
    const acceptance = reviewObject(plan?.acceptance);
    const stories = reviewItems(plan?.selected_stories);
    const tasks = reviewItems(data?.tasks);
    const effectiveStories = reviewItems(data?.stories);
    if (
        data?.project_id !== projectId
        || !positiveInteger(sprint?.sprint_id)
        || !['planned', 'active', 'completed'].includes(sprint?.status)
        || plan?.sprint_id !== sprint.sprint_id
        || plan?.status !== sprint.status
        || typeof plan?.goal !== 'string'
        || !plan.goal.trim()
        || !positiveInteger(plan?.sprint_plan_artifact_id)
        || !positiveInteger(plan?.sprint_plan_artifact_decision_id)
        || !isSha256Fingerprint(plan?.plan_fingerprint)
        || !isSha256Fingerprint(plan?.candidate_set_fingerprint)
        || !isSha256Fingerprint(plan?.task_content_fingerprint)
        || typeof acceptance?.rationale !== 'string'
        || !acceptance.rationale.trim()
        || typeof acceptance?.reviewer !== 'string'
        || !acceptance.reviewer.trim()
        || typeof acceptance?.decided_at !== 'string'
        || !acceptance.decided_at.trim()
        || !stories?.length
        || !tasks
    ) return null;
    const owner = await validateSprintOwnerProjection(plan.owner, projectId);
    if (!owner) return null;

    const storyIds = new Set();
    let totalPoints = 0;
    let taskCount = 0;
    for (const story of stories) {
        if (
            !positiveInteger(story?.story_id)
            || storyIds.has(story.story_id)
            || typeof story?.story_item_id !== 'string'
            || !story.story_item_id.trim()
            || typeof story?.title !== 'string'
            || !story.title.trim()
            || !positiveInteger(story?.story_points)
            || !positiveInteger(story?.task_count)
        ) return null;
        storyIds.add(story.story_id);
        totalPoints += story.story_points;
        taskCount += story.task_count;
    }
    const taskIds = new Set();
    for (const task of tasks) {
        if (
            !positiveInteger(task?.task_id)
            || taskIds.has(task.task_id)
            || task?.sprint_id !== sprint.sprint_id
            || !storyIds.has(task?.story_id)
            || typeof task?.description !== 'string'
            || !task.description.trim()
            || typeof task?.status !== 'string'
            || !task.status.trim()
            || !isSha256Fingerprint(task?.fact_fingerprint)
        ) return null;
        taskIds.add(task.task_id);
    }
    if (
        plan.total_points !== totalPoints
        || plan.task_count !== taskCount
        || tasks.length !== taskCount
    ) return null;

    const currentRetry = reviewObject(data.current_retry);
    const originalStart = currentRetry ? data.original_start : data.start;
    if (sprint.status === 'planned') {
        if (originalStart !== null) return null;
    } else if (
        !reviewObject(originalStart)
        || originalStart.sprint_id !== sprint.sprint_id
        || originalStart.sprint_plan_artifact_id !== plan.sprint_plan_artifact_id
        || originalStart.sprint_plan_artifact_decision_id
            !== plan.sprint_plan_artifact_decision_id
        || originalStart.plan_fingerprint !== plan.plan_fingerprint
        || originalStart.candidate_set_fingerprint !== plan.candidate_set_fingerprint
        || originalStart.task_content_fingerprint !== plan.task_content_fingerprint
    ) return null;
    if (!currentRetry) {
        if (data.effective_status === 'retired') {
            const retirement = reviewObject(data.retirement);
            return sprint.status === 'planned' && !originalStart
                && positiveInteger(retirement?.retirement_id)
                && retirement.project_id === projectId
                && retirement.sprint_id === sprint.sprint_id
                && retirement.sprint_plan_artifact_id === plan.sprint_plan_artifact_id
                && retirement.sprint_plan_artifact_decision_id === plan.sprint_plan_artifact_decision_id
                && retirement.plan_fingerprint === plan.plan_fingerprint
                && isSha256Fingerprint(retirement.retirement_fingerprint)
                && typeof retirement.rationale === 'string' && retirement.rationale.trim()
                && typeof retirement.retired_by === 'string' && retirement.retired_by.trim()
                ? data : null;
        }
        if (data.retirement !== undefined) return null;
        return data.effective_status === undefined || data.effective_status === sprint.status
            ? data
            : null;
    }
    if (
        sprint.status !== 'completed'
        || plan.status !== 'completed'
        || !positiveInteger(currentRetry.retry_attempt_id)
        || !positiveInteger(currentRetry.ordinal)
        || currentRetry.ordinal < 2
        || !['planned', 'active', 'completed'].includes(currentRetry.status)
        || !(
            currentRetry.predecessor_retry_attempt_id === null
            || positiveInteger(currentRetry.predecessor_retry_attempt_id)
        )
        || currentRetry.sprint_instance_key
            !== `retry:${currentRetry.retry_attempt_id}:sprint:${sprint.sprint_id}`
        || data.effective_status !== currentRetry.status
    ) return null;
    for (const task of tasks) {
        if (
            task.instance_key
                !== `retry:${currentRetry.retry_attempt_id}:task:${task.task_id}`
        ) return null;
    }
    if (!effectiveStories || effectiveStories.length !== stories.length) return null;
    const planStoriesById = new Map(stories.map((story) => [story.story_id, story]));
    const effectiveStoryIds = new Set();
    for (const story of effectiveStories) {
        const planned = planStoriesById.get(story?.story_id);
        if (
            !planned
            || effectiveStoryIds.has(story.story_id)
            || typeof story?.status !== 'string'
            || !story.status.trim()
            || story?.source_story_item_id !== planned.story_item_id
            || !Array.isArray(story?.sprint_ids)
            || !story.sprint_ids.includes(sprint.sprint_id)
            || story.instance_key
                !== `retry:${currentRetry.retry_attempt_id}:story:${story.story_id}`
        ) return null;
        effectiveStoryIds.add(story.story_id);
    }
    const effectiveStart = data.start;
    if (currentRetry.status === 'planned') {
        if (effectiveStart !== null) return null;
    } else if (
        !reviewObject(effectiveStart)
        || !positiveInteger(effectiveStart.start_id)
        || effectiveStart.retry_attempt_id !== currentRetry.retry_attempt_id
        || !isSha256Fingerprint(effectiveStart.contract_fingerprint)
        || !isSha256Fingerprint(effectiveStart.decision_fingerprint)
        || typeof effectiveStart.started_by !== 'string'
        || !effectiveStart.started_by.trim()
        || typeof effectiveStart.started_at !== 'string'
        || !effectiveStart.started_at.trim()
    ) return null;
    return data;
}

function retrySprintScope(status) {
    const sprint = reviewObject(status?.sprint);
    const retry = reviewObject(status?.current_retry);
    if (
        sprint?.status !== 'completed'
        || !positiveInteger(retry?.retry_attempt_id)
        || !positiveInteger(retry?.ordinal)
        || !['planned', 'active', 'completed'].includes(retry?.status)
        || status?.effective_status !== retry.status
        || retry.sprint_instance_key !== `retry:${retry.retry_attempt_id}:sprint:${sprint.sprint_id}`
    ) return null;
    return { sprint, retry };
}

function sprintRetryActionBinding(status, position, actions) {
    const sprint = reviewObject(status?.sprint);
    if (sprint?.status !== 'completed') return null;
    const decisions = (Array.isArray(position?.decisions) ? position.decisions : [])
        .filter((decision) => (
            decision?.node_id === 'execution.sprint.retry'
            && decision?.request_kind === 'retry_sprint'
            && decision?.category === 'available'
            && decision?.recommendation_kind === 'optional_reentry'
            && decision?.reason_code === 'SPRINT_RETRY_AVAILABLE'
            && decision?.instance_key === `sprint:${sprint.sprint_id}`
            && isSha256Fingerprint(decision?.decision_fingerprint)
        ));
    if (decisions.length !== 1) return null;
    const action = findDecisionAction(actions, decisions[0]);
    if (
        !action
        || action.endpoint !== 'sprint/retry'
        || action.transport !== 'semantic'
    ) return null;
    return {
        action: captureAction(action),
        decisionFingerprint: decisions[0].decision_fingerprint,
        sprintId: sprint.sprint_id,
        instanceKey: decisions[0].instance_key,
    };
}

function sprintStartBinding(status, position, actions) {
    const retryScope = retrySprintScope(status);
    if (retryScope) {
        const { sprint, retry } = retryScope;
        if (retry.status !== 'planned' || status?.start !== null) return null;
        const decisions = (Array.isArray(position?.decisions) ? position.decisions : [])
            .filter((decision) => (
                decision?.node_id === 'execution.sprint.retry.start'
                && decision?.request_kind === 'start_sprint_retry'
                && decision?.category === 'available'
                && decision?.recommendation_kind === 'required'
                && decision?.reason_code === 'SPRINT_RETRY_READY_TO_START'
                && decision?.instance_key === retry.sprint_instance_key
                && isSha256Fingerprint(decision?.decision_fingerprint)
            ));
        if (decisions.length !== 1) return null;
        const action = findDecisionAction(actions, decisions[0]);
        if (!action || action.endpoint !== 'sprint/start' || action.transport !== 'semantic') {
            return null;
        }
        return {
            kind: 'retry',
            action: captureAction(action),
            decisionFingerprint: decisions[0].decision_fingerprint,
            sprintId: sprint.sprint_id,
            retryAttemptId: retry.retry_attempt_id,
            ordinal: retry.ordinal,
            instanceKey: retry.sprint_instance_key,
        };
    }
    const sprint = reviewObject(status?.sprint);
    const plan = reviewObject(status?.accepted_plan);
    if (sprint?.status !== 'planned' || plan?.status !== 'planned') return null;
    const decisions = (Array.isArray(position?.decisions) ? position.decisions : [])
        .filter((decision) => (
            decision?.request_kind === 'start_sprint'
            && decision.category === 'available'
            && decision.recommendation_kind === 'required'
            && decision.reason_code === 'SPRINT_READY_TO_START'
        ));
    if (decisions.length !== 1) return null;
    const decision = decisions[0];
    const action = findDecisionAction(actions, decision);
    if (
        !action
        || action.endpoint !== 'sprint/start'
        || action.transport !== 'semantic'
        || !isSha256Fingerprint(decision.decision_fingerprint)
        || !exactFactReference(
            decision,
            'sprint_plan',
            plan.sprint_plan_artifact_id,
            plan.plan_fingerprint,
        )
        || !exactFactReference(
            decision,
            'candidate_set',
            status.project_id,
            plan.candidate_set_fingerprint,
        )
        || !exactFactReference(
            decision,
            'sprint_plan_tasks',
            sprint.sprint_id,
            plan.task_content_fingerprint,
        )
    ) return null;
    return {
        kind: 'original',
        action: captureAction(action),
        decisionFingerprint: decision.decision_fingerprint,
        sprintId: sprint.sprint_id,
        sprintPlanArtifactId: plan.sprint_plan_artifact_id,
        sprintPlanArtifactDecisionId: plan.sprint_plan_artifact_decision_id,
        planFingerprint: plan.plan_fingerprint,
        candidateSetFingerprint: plan.candidate_set_fingerprint,
        taskContentFingerprint: plan.task_content_fingerprint,
    };
}

function sprintCorrectionBinding(status, position, actions) {
    if (status?.sprint?.status !== 'planned') return null;
    const decisions = (Array.isArray(position?.decisions) ? position.decisions : [])
        .filter((decision) => (
            decision?.request_kind === 'record_sprint_plan'
            && decision.category === 'available'
            && decision.recommendation_kind === 'optional_reentry'
            && decision.reason_code === 'SPRINT_PLAN_CORRECTION_AVAILABLE'
        ));
    if (decisions.length !== 1) return null;
    const action = findDecisionAction(actions, decisions[0]);
    return action?.endpoint === 'sprint/generate' ? captureAction(action) : null;
}

function sprintExecutionProjection(status, position, actions) {
    const effectiveStatus = status?.effective_status ?? status?.sprint?.status;
    if (effectiveStatus !== 'active') return { kind: 'absent', items: [] };
    const taskByInstance = new Map((Array.isArray(status?.tasks) ? status.tasks : [])
        .map((task) => [task?.instance_key ?? `task:${task?.task_id}`, task]));
    const decisions = (Array.isArray(position?.decisions) ? position.decisions : [])
        .filter((decision) => decision?.request_kind === 'complete_task');
    const items = [];
    const projectedTaskIds = new Set();
    for (const decision of decisions) {
        const task = taskByInstance.get(decision?.instance_key);
        const taskId = task?.task_id;
        const taskInstanceKey = task?.instance_key ?? `task:${taskId}`;
        const action = findDecisionAction(actions, decision);
        if (
            !positiveInteger(taskId)
            || projectedTaskIds.has(taskId)
            || decision.instance_key !== taskInstanceKey
            || decision.category !== 'available'
            || !['NEXT_TASK_READY', 'IN_PROGRESS_TASK_REQUIRED'].includes(
                decision.reason_code,
            )
            || !action
            || action.endpoint !== 'sprint/task/complete'
            || !exactFactReference(
                decision,
                'task',
                taskId,
                task?.fact_fingerprint,
            )
            || !task
            || ['Done', 'Cancelled'].includes(task.status)
        ) return { kind: 'error', items: [] };
        projectedTaskIds.add(taskId);
        items.push({ task, action: captureAction(action), decision });
    }
    items.sort((left, right) => left.task.task_id - right.task.task_id);
    return { kind: items.length ? 'ready' : 'absent', items };
}

function sprintOwnerProjection(context = {}) {
    const owner = sprintOwnerDisplayProjection(
        context?.sprintCandidates?.sprint_owner,
        context?.sprintCandidates?.project_id,
    );
    if (!owner || owner.kind !== 'solo_project') return null;
    if (owner.named_team_override_allowed !== true) return null;
    return owner;
}

function sprintCapacityPoints(value) {
    const text = String(value ?? '');
    if (!/^[1-9]\d*$/.test(text)) return null;
    const points = Number(text);
    return Number.isSafeInteger(points) ? points : null;
}

function sprintCapacityProjectionPoints(value) {
    if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 1) {
        return null;
    }
    return value;
}

function sprintCapacityProjection(context = {}) {
    const capacity = reviewObject(context?.sprintCandidates?.capacity);
    if (!capacity) return null;
    const rationale = capacity.rationale;
    if (typeof rationale !== 'string' || !rationale.trim()) return null;
    if (capacity.status === 'recommended') {
        const points = sprintCapacityProjectionPoints(
            capacity.recommended_max_story_points,
        );
        if (points === null || capacity.source !== 'project_metrics') return null;
        return { status: 'recommended', points, source: capacity.source, rationale };
    }
    if (capacity.status === 'manual_required' || capacity.status === 'unavailable') {
        if (capacity.recommended_max_story_points !== null || capacity.source !== null) return null;
        return { status: capacity.status, points: null, source: null, rationale };
    }
    return null;
}

function sprintCapacityFields(context, value) {
    const capacity = sprintCapacityProjection(context);
    const maxStoryPoints = sprintCapacityPoints(value);
    if (!capacity || capacity.status === 'unavailable' || maxStoryPoints === null) {
        throw new Error('Enter a positive whole-number Maximum story points value before generating a Sprint plan.');
    }
    return { max_story_points: maxStoryPoints };
}

function syncSprintCapacityButton(form) {
    const input = form?.querySelector?.('[name="max_story_points"]');
    const submit = form?.querySelector?.('button[type="submit"]');
    if (!input || !submit || form.dataset.submitting === 'true') return false;
    const valid = form.dataset.applyingCapacityFit !== 'true'
        && sprintCapacityPoints(input.value) !== null;
    submit.disabled = !valid;
    return valid;
}

const sprintCapacityFitReads = new WeakMap();

function sprintCapacityFitMarkup(preview) {
    if (preview?.status === 'unavailable') {
        return `<p>${escapeWorkflowText(preview.message || 'Capacity fit is unavailable.')}</p>`;
    }
    const totals = `<p>${escapeWorkflowText(preview.selected_story_points)} points selected / ${escapeWorkflowText(preview.max_story_points)} maximum</p>`;
    if (preview.status === 'within_capacity') return totals;
    if (preview.status === 'empty') return `${totals}<p>No dependency-safe selection fits this capacity.</p>`;
    if (preview.status !== 'fit' || !isSha256Fingerprint(preview.fingerprint)
        || !Array.isArray(preview.recommended) || !preview.recommended.length
        || !Array.isArray(preview.deferred) || !preview.deferred.length) {
        return '<p>Capacity fit is unavailable. Refresh and try again.</p>';
    }
    const storyList = (label, stories) => `
        <p class="font-semibold">${label}</p>
        <ul class="list-disc pl-5">${stories.map((story) => `
            <li>${escapeWorkflowText(story.backlog_item_id)} / ${escapeWorkflowText(story.story_item_id)}
                · ${escapeWorkflowText(story.title)} (${escapeWorkflowText(story.story_points)} pts)</li>
        `).join('')}</ul>`;
    return `${totals}
        <p class="font-semibold text-slate-900">Recommended fit · ${escapeWorkflowText(preview.recommended_story_points)} of ${escapeWorkflowText(preview.max_story_points)} points</p>
        ${storyList('Keep selected', preview.recommended)}
        ${storyList('Defer', preview.deferred)}
        <div class="flex flex-wrap gap-2">
            <button type="button" data-apply-sprint-capacity-fit class="${BUTTON_SECONDARY}">Apply capacity fit</button>
            <button type="button" data-dismiss-sprint-capacity-fit class="${BUTTON_SECONDARY}">Dismiss</button>
        </div>`;
}

async function refreshSprintCapacityFit(form) {
    const panel = form?.querySelector?.('[data-sprint-capacity-recommendation]');
    if (!panel || form.dataset.applyingCapacityFit === 'true') return;
    const input = form.querySelector('[name="max_story_points"]');
    const capacity = sprintCapacityPoints(input?.value);
    sprintCapacityFitReads.get(form)?.controller.abort();
    sprintCapacityFitReads.delete(form);
    panel.hidden = capacity === null;
    if (capacity === null) {
        panel.textContent = '';
        return;
    }

    const projectId = selectedProjectId;
    const controller = new AbortController();
    const read = { controller, preview: null };
    sprintCapacityFitReads.set(form, read);
    panel.textContent = 'Checking the selected Stories…';
    const isCurrent = () => form.isConnected && projectId === selectedProjectId
        && sprintCapacityFitReads.get(form) === read;
    try {
        const response = await requestJson(`/api/projects/${projectId}/sprint/capacity-fit?max_story_points=${capacity}`, {
            cache: 'no-store',
            signal: controller.signal,
        });
        if (!isCurrent()) return;
        const preview = response?.data;
        if (preview?.project_id !== projectId || preview?.max_story_points !== capacity) {
            throw new Error('The capacity fit did not match the current request.');
        }
        panel.innerHTML = sprintCapacityFitMarkup(preview);
        read.preview = preview;
    } catch (error) {
        if (isCurrent()) panel.textContent = error.message;
    }
}

function dismissSprintCapacityFit(form) {
    sprintCapacityFitReads.delete(form);
    const panel = form.querySelector('[data-sprint-capacity-recommendation]');
    panel.innerHTML = `<button type="button" data-refresh-sprint-capacity-fit class="${BUTTON_SECONDARY}">Review capacity fit</button>`;
    panel.querySelector('button')?.focus();
}

function setSprintCapacityFitNotice(message) {
    const notice = document.getElementById('sprint-capacity-fit-notice');
    if (!notice) return;
    notice.textContent = message;
    notice.hidden = !message;
}

async function applySprintCapacityFit(form) {
    if (activeCockpitAction || activeDeliveryUnreconciled || form.dataset.applyingCapacityFit === 'true') return;
    const preview = sprintCapacityFitReads.get(form)?.preview;
    const input = form.querySelector('[name="max_story_points"]');
    const panel = form.querySelector('[data-sprint-capacity-recommendation]');
    const projectId = selectedProjectId;
    if (preview?.status !== 'fit' || preview.project_id !== projectId
        || preview.max_story_points !== sprintCapacityPoints(input?.value)
        || !isSha256Fingerprint(preview.fingerprint)) return;

    const payload = semanticMutationPayload({
        max_story_points: preview.max_story_points,
        expected_fingerprint: preview.fingerprint,
    });
    const token = payload.idempotency_key;
    const apply = () => requestJson(`/api/projects/${projectId}/sprint/capacity-fit`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
    });
    sprintCapacityFitReads.delete(form);
    form.dataset.applyingCapacityFit = 'true';
    input.disabled = true;
    syncSprintCapacityButton(form);
    panel.textContent = 'Applying the capacity fit…';
    setProjectError('');
    setSprintCapacityFitNotice('');
    setCockpitActionBusy(true, 'sprint_capacity_fit', { token, busyLabel: 'Applying capacity fit…' });
    try {
        let result;
        try {
            result = await apply();
        } catch (error) {
            if (error.status) throw error;
            result = await apply();
        }
        if (result?.data?.fingerprint !== preview.fingerprint) {
            throw new Error('The server did not confirm the applied capacity fit.');
        }
        setSprintCapacityFitNotice(`Capacity fit applied. ${preview.recommended_story_points} of ${preview.max_story_points} points selected. Confirm dependencies for the updated scope before generating a Sprint plan.`);
        const loadSequence = dashboardLoadSequence + 1;
        if (await loadDashboard() !== true && !isDashboardReconciled(loadSequence)) {
            throw new Error('The fit was applied. Refresh to load the updated selection.');
        }
    } catch (error) {
        if (!error.status || error.status >= 500) {
            activeDeliveryUnreconciled = true;
            setProjectError('Refresh the project to confirm the current selection.');
        }
        panel.textContent = error.message;
    } finally {
        delete form.dataset.applyingCapacityFit;
        input.disabled = activeDeliveryUnreconciled;
        syncSprintCapacityButton(form);
        setCockpitActionBusy(false, 'sprint_capacity_fit', { token });
    }
}

const SPRINT_OWNER_CASEFOLD_EXPANSIONS = new Map([
    ['ß', 'ss'],
    ['ſ', 's'],
    ['ﬀ', 'ff'],
    ['ﬁ', 'fi'],
    ['ﬂ', 'fl'],
    ['ﬃ', 'ffi'],
    ['ﬄ', 'ffl'],
    ['ﬅ', 'st'],
    ['ﬆ', 'st'],
]);

function sprintOwnerNamespaceCasefold(value) {
    return Array.from(
        value.toLowerCase(),
        (character) => SPRINT_OWNER_CASEFOLD_EXPANSIONS.get(character) ?? character,
    ).join('');
}

function sprintTeamOverrideFields(rawValue) {
    const teamName = String(rawValue ?? '').trim();
    if (!teamName) return {};
    if (sprintOwnerNamespaceCasefold(teamName).startsWith('[agileforge:sprint-owner:')) {
        throw new Error('A named Team override cannot use the reserved Sprint-owner namespace.');
    }
    return { team_name: teamName };
}

function reviewListMarkup(label, values) {
    const items = reviewItems(values);
    if (!items) return '';
    const content = items.length
        ? items.map((item) => `<li>${escapeWorkflowText(reviewValue(item))}</li>`).join('')
        : '<li>None</li>';
    return `<div><p class="text-xs font-semibold uppercase text-slate-500">${escapeWorkflowText(label)}</p><ul class="mt-1 list-disc space-y-1 pl-5 text-sm">${content}</ul></div>`;
}

function specificationEvidenceMarkup(values) {
    const items = reviewItems(values);
    if (!items) return '';
    return `<section class="space-y-3"><h4 class="text-xs font-semibold uppercase text-slate-500">Specification evidence</h4>${items.map((rawItem) => {
        const item = reviewObject(rawItem);
        if (!item) return '';
        return `<div class="rounded-md border border-slate-200 bg-slate-50 p-3">
            <p class="font-semibold">${escapeWorkflowText(reviewValue(item.title))}</p>
            <p class="mt-1 text-sm leading-6">${escapeWorkflowText(reviewValue(item.statement))}</p>
            <dl class="mt-2 grid gap-2 text-sm sm:grid-cols-2">
                <div><dt class="font-semibold">Level</dt><dd>${escapeWorkflowText(reviewValue(item.level))}</dd></div>
                <div><dt class="font-semibold">Verification</dt><dd>${escapeWorkflowText(reviewValue(item.verification_method))}</dd></div>
            </dl>
            <div class="mt-2">${reviewListMarkup('Acceptance criteria', item.acceptance_criteria)}</div>
        </div>`;
    }).join('')}</section>`;
}

function backlogItemMarkup(value) {
    const item = reviewObject(value);
    if (!item) return '';
    return `<section class="space-y-3 rounded-md border border-slate-200 p-3">
        <div><p class="text-xs font-semibold uppercase text-slate-500">Requirement${item.backlog_item_id ? ` · ${escapeWorkflowText(reviewValue(item.backlog_item_id))}` : ''}</p><p class="mt-1 text-sm leading-6">${escapeWorkflowText(reviewValue(item.requirement))}</p></div>
        <dl class="grid gap-2 text-sm sm:grid-cols-2">
            <div><dt class="font-semibold">Priority</dt><dd>${escapeWorkflowText(reviewValue(item.priority))}</dd></div>
            <div><dt class="font-semibold">Value driver</dt><dd>${escapeWorkflowText(reviewValue(item.value_driver))}</dd></div>
            <div><dt class="font-semibold">Estimated effort</dt><dd>${escapeWorkflowText(reviewValue(item.estimated_effort))}</dd></div>
        </dl>
        <div><p class="font-semibold text-sm">Justification</p><p class="text-sm leading-6">${escapeWorkflowText(reviewValue(item.justification))}</p></div>
        ${item.technical_note ? `<div><p class="font-semibold text-sm">Implementation note</p><p class="text-sm leading-6">${escapeWorkflowText(reviewValue(item.technical_note))}</p></div>` : ''}
        ${specificationEvidenceMarkup(item.specification_evidence)}
    </section>`;
}

const INVEST_DIMENSION_KEYS = [
    'independent',
    'negotiable',
    'valuable',
    'estimable',
    'small',
    'testable',
];
const STORY_AUTHORING_SENTINELS = new Set([
    'n/a',
    'not applicable',
    'placeholder',
    'tbd',
    'to be determined',
    'todo',
]);
const STORY_SENTINEL_WRAPPER_PATTERN = /^[\[\]<>{}()'"`.,:;!?_\-*~]+|[\[\]<>{}()'"`.,:;!?_\-*~]+$/g;

function isStorySentinelText(value) {
    if (typeof value !== 'string') return false;
    let normalized = value.toLowerCase()
        .trim()
        .split(/\s+/u)
        .join(' ');
    let prior = null;
    while (normalized !== prior) {
        prior = normalized;
        normalized = normalized.replace(STORY_SENTINEL_WRAPPER_PATTERN, '').trim();
    }
    return STORY_AUTHORING_SENTINELS.has(normalized);
}

function isSubstantiveStoryText(value) {
    return typeof value === 'string'
        && value.trim().length > 0
        && !isStorySentinelText(value);
}

function isWellFormedInvestDimension(rawDim) {
    if (typeof rawDim !== 'object' || rawDim === null || Array.isArray(rawDim)) {
        return false;
    }
    const keys = Object.keys(rawDim);
    if (keys.length !== 3) return false;
    for (const key of ['result', 'rationale', 'evidence']) {
        if (!keys.includes(key)) return false;
    }
    if (typeof rawDim.result !== 'string') return false;
    if (rawDim.result !== 'pass' && rawDim.result !== 'concern' && rawDim.result !== 'fail') {
        return false;
    }
    if (!isSubstantiveStoryText(rawDim.rationale)) {
        return false;
    }
    if (!isSubstantiveStoryText(rawDim.evidence)) {
        return false;
    }
    return true;
}

function isWellFormedInvestAssessment(rawAssessment) {
    if (typeof rawAssessment !== 'object' || rawAssessment === null || Array.isArray(rawAssessment)) {
        return false;
    }
    const keys = Object.keys(rawAssessment);
    if (keys.length !== INVEST_DIMENSION_KEYS.length) return false;
    for (const key of INVEST_DIMENSION_KEYS) {
        if (!keys.includes(key)) return false;
        if (!isWellFormedInvestDimension(rawAssessment[key])) {
            return false;
        }
    }
    return true;
}

function isStoryReviewAcceptable(review) {
    if (review?.candidate_available === false) return false;
    const candidate = reviewObject(review?.candidate);
    if (!candidate) return false;
    if (candidate.is_complete !== true) return false;
    const clarifyingQuestions = reviewItems(candidate.clarifying_questions);
    if (!clarifyingQuestions || clarifyingQuestions.length !== 0) return false;
    const items = reviewItems(candidate.story_items);
    if (!items || items.length === 0) return false;
    for (const item of items) {
        const story = reviewObject(item);
        if (!story || !isWellFormedInvestAssessment(story.invest_assessment)) {
            return false;
        }
        if (!isSubstantiveStoryText(story.story_title)
                || !isSubstantiveStoryText(story.statement)
                || !isSubstantiveStoryText(story.effort_rationale)
                || !isSubstantiveStoryText(story.order_rationale)) {
            return false;
        }
        const acceptanceCriteria = reviewItems(story.acceptance_criteria);
        if (!acceptanceCriteria
                || acceptanceCriteria.length === 0
                || !acceptanceCriteria.every(isSubstantiveStoryText)) {
            return false;
        }
    }
    return true;
}

function storyReviewSentinelFields(review) {
    const projectedFields = reviewItems(review?.invalid_fields);
    if (projectedFields
            && projectedFields.every((field) => (
                typeof field === 'string' && field.startsWith('story_items[')
            ))) {
        return [...projectedFields];
    }
    const candidate = reviewObject(review?.candidate);
    const items = reviewItems(candidate?.story_items);
    if (!items) return [];
    const fields = [];
    for (const [index, rawItem] of items.entries()) {
        const story = reviewObject(rawItem);
        if (!story) continue;
        const prefix = `story_items[${index}]`;
        for (const fieldName of [
            'story_title',
            'statement',
            'effort_rationale',
            'order_rationale',
        ]) {
            if (isStorySentinelText(story[fieldName])) {
                fields.push(`${prefix}.${fieldName}`);
            }
        }
        const criteria = reviewItems(story.acceptance_criteria);
        if (criteria) {
            for (const [criterionIndex, criterion] of criteria.entries()) {
                if (isStorySentinelText(criterion)) {
                    fields.push(`${prefix}.acceptance_criteria[${criterionIndex}]`);
                }
            }
        }
        const assessment = reviewObject(story.invest_assessment);
        if (!assessment) continue;
        for (const dimensionName of INVEST_DIMENSION_KEYS) {
            const dimension = reviewObject(assessment[dimensionName]);
            if (!dimension) continue;
            for (const fieldName of ['rationale', 'evidence']) {
                if (isStorySentinelText(dimension[fieldName])) {
                    fields.push(
                        `${prefix}.invest_assessment.${dimensionName}.${fieldName}`,
                    );
                }
            }
        }
    }
    return fields;
}

function investDimensionResultBadge(result) {
    if (result === 'pass') {
        return '<span class="inline-flex items-center rounded-full bg-emerald-100 px-2 py-0.5 text-xs font-semibold text-emerald-800">Pass</span>';
    }
    if (result === 'concern') {
        return '<span class="inline-flex items-center rounded-full bg-amber-100 px-2 py-0.5 text-xs font-semibold text-amber-800">Concern</span>';
    }
    if (result === 'fail') {
        return '<span class="inline-flex items-center rounded-full bg-rose-100 px-2 py-0.5 text-xs font-semibold text-rose-800">Fail</span>';
    }
    return `<span class="inline-flex items-center rounded-full bg-slate-100 px-2 py-0.5 text-xs font-semibold text-slate-800">${escapeWorkflowText(typeof result === 'string' && result ? result : 'Unknown')}</span>`;
}

function investAssessmentMarkup(value) {
    const assessment = reviewObject(value);
    const isValid = isWellFormedInvestAssessment(assessment);
    const dimensions = [
        ['Independent', assessment?.independent],
        ['Negotiable', assessment?.negotiable],
        ['Valuable', assessment?.valuable],
        ['Estimable', assessment?.estimable],
        ['Small', assessment?.small],
        ['Testable', assessment?.testable],
    ];

    if (!isValid) {
        return `<section class="space-y-2 rounded-md border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800" data-invest-assessment="invalid">
        <div class="flex items-center gap-2 font-semibold">
            <span class="inline-flex items-center rounded-full bg-rose-200 px-2 py-0.5 text-xs font-semibold text-rose-900">Quality Assessment Incomplete</span>
            <span>Required INVEST quality assessment is missing or malformed. Acceptance is disabled.</span>
        </div>
        ${assessment ? `<div class="mt-2 grid gap-2 sm:grid-cols-2">
            ${dimensions.map(([name, rawDim]) => {
                const dim = reviewObject(rawDim);
                const dimValid = isWellFormedInvestDimension(dim);
                return `<div class="rounded-md border ${dimValid ? 'border-slate-200 bg-white' : 'border-rose-300 bg-rose-100/50'} p-2.5 space-y-1 text-xs">
                    <div class="flex items-center justify-between">
                        <strong class="font-semibold text-slate-900">${escapeWorkflowText(name)}</strong>
                        ${dimValid ? investDimensionResultBadge(dim.result) : '<span class="inline-flex items-center rounded-full bg-rose-200 px-2 py-0.5 text-xs font-semibold text-rose-900">Missing / Invalid</span>'}
                    </div>
                    <p class="text-slate-700"><strong>Rationale:</strong> ${isSubstantiveStoryText(dim?.rationale) ? escapeWorkflowText(dim.rationale) : '<em class="text-rose-700">Missing / Invalid rationale</em>'}</p>
                    <p class="text-slate-600"><strong>Evidence:</strong> ${isSubstantiveStoryText(dim?.evidence) ? escapeWorkflowText(dim.evidence) : '<em class="text-rose-700">Missing / Invalid evidence</em>'}</p>
                </div>`;
            }).join('')}
        </div>` : ''}
    </section>`;
    }

    return `<section class="space-y-2" data-invest-assessment="true">
        <h4 class="text-xs font-semibold uppercase text-slate-500">INVEST assessment</h4>
        <div class="grid gap-2 sm:grid-cols-2">
            ${dimensions.map(([name, rawDim]) => {
                const dim = reviewObject(rawDim);
                return `<div class="rounded-md border border-slate-200 bg-slate-50 p-2.5 space-y-1 text-xs">
                    <div class="flex items-center justify-between">
                        <strong class="font-semibold text-slate-900">${escapeWorkflowText(name)}</strong>
                        ${investDimensionResultBadge(dim.result)}
                    </div>
                    <p class="text-slate-700"><strong>Rationale:</strong> ${escapeWorkflowText(dim.rationale)}</p>
                    <p class="text-slate-600"><strong>Evidence:</strong> ${escapeWorkflowText(dim.evidence)}</p>
                </div>`;
            }).join('')}
        </div>
    </section>`;
}

function dependencyCandidatesMarkup(values) {
    const items = reviewItems(values);
    if (!items) return '';
    if (items.length === 0) {
        return `<section class="space-y-1">
            <h4 class="text-xs font-semibold uppercase text-slate-500">Proposed dependencies</h4>
            <p class="text-xs text-slate-500 italic">None proposed</p>
        </section>`;
    }
    return `<section class="space-y-2">
        <h4 class="text-xs font-semibold uppercase text-slate-500">Proposed dependencies</h4>
        <ul class="list-disc space-y-1 pl-5 text-sm">
            ${items.map((rawItem) => {
                const item = reviewObject(rawItem);
                if (!item) return '';
                return `<li><strong>Prerequisite:</strong> ${escapeWorkflowText(reviewValue(item.prerequisite_ref))} (${escapeWorkflowText(reviewValue(item.confidence))}) &mdash; ${escapeWorkflowText(reviewValue(item.reason))}</li>`;
            }).join('')}
        </ul>
    </section>`;
}

function storyItemMarkup(value) {
    const story = reviewObject(value);
    if (!story) return '';
    const pointsText = story.story_points != null ? ` (derived: ${escapeWorkflowText(reviewValue(story.story_points))} pts)` : '';
    return `<section class="space-y-3 rounded-md border border-slate-200 p-3">
        <div><p class="text-xs font-semibold uppercase text-slate-500">Story</p><p class="mt-1 font-semibold">${escapeWorkflowText(reviewValue(story.story_title ?? story.title))}</p></div>
        <p class="text-sm leading-6">${escapeWorkflowText(reviewValue(story.statement))}</p>
        <div class="flex flex-wrap gap-4 text-sm">
            <p><strong>Persona:</strong> ${escapeWorkflowText(reviewValue(story.persona))}</p>
            ${story.rank ? `<p><strong>Story order within PBI:</strong> ${escapeWorkflowText(reviewValue(story.order ?? '-'))} <span class="text-slate-500">(Derived rank: ${escapeWorkflowText(reviewValue(story.rank))})</span></p>` : ''}
            ${story.estimated_effort ? `<p><strong>Estimated effort:</strong> ${escapeWorkflowText(reviewValue(story.estimated_effort))}${pointsText}</p>` : ''}
        </div>
        ${story.order_rationale || story.effort_rationale ? `<div class="rounded-md border border-slate-200 bg-slate-50 p-2.5 space-y-1 text-xs">
            ${story.order_rationale ? `<p class="text-slate-700"><strong>Order rationale:</strong> ${escapeWorkflowText(reviewValue(story.order_rationale))}</p>` : ''}
            ${story.effort_rationale ? `<p class="text-slate-700"><strong>Effort rationale:</strong> ${escapeWorkflowText(reviewValue(story.effort_rationale))}</p>` : ''}
        </div>` : ''}
        ${reviewListMarkup('Acceptance criteria', story.acceptance_criteria)}
        ${specificationEvidenceMarkup(story.specification_evidence)}
        ${investAssessmentMarkup(story.invest_assessment)}
        ${reviewListMarkup('Research caveats', story.research_caveats)}
        ${dependencyCandidatesMarkup(story.dependency_candidates)}
        ${story.reason_for_selection ? `<p class="text-sm"><strong>Reason for selection:</strong> ${escapeWorkflowText(reviewValue(story.reason_for_selection))}</p>` : ''}
    </section>`;
}

function taskMarkup(value) {
    const task = reviewObject(value);
    if (!task) return '';
    return `<section class="space-y-2 rounded-md border border-slate-200 bg-slate-50 p-3">
        <p class="font-semibold">${escapeWorkflowText(reviewValue(task.description))}</p>
        <p class="text-sm"><strong>Kind:</strong> ${escapeWorkflowText(reviewValue(task.task_kind))}</p>
        ${reviewListMarkup('Checklist', task.checklist_items)}
        ${specificationEvidenceMarkup(task.specification_evidence)}
    </section>`;
}

function backlogReviewMarkup(candidate) {
    const items = reviewItems(candidate.backlog_items);
    if (!items) return '';
    return `<div class="space-y-4">${items.map(backlogItemMarkup).join('')}
        <p class="text-sm"><strong>Complete:</strong> ${escapeWorkflowText(reviewValue(candidate.is_complete))}</p>
        ${reviewListMarkup('Clarifying questions', candidate.clarifying_questions)}
    </div>`;
}

function roadmapReviewMarkup(candidate, contentCompleteLabel = 'Complete') {
    const releases = reviewItems(candidate.roadmap_releases);
    if (!releases) return '';
    return `<div class="space-y-4">
        <p class="text-sm leading-6"><strong>Summary:</strong> ${escapeWorkflowText(reviewValue(candidate.roadmap_summary))}</p>
        ${releases.map((rawRelease) => {
            const release = reviewObject(rawRelease);
            if (!release) return '';
            const items = reviewItems(release.backlog_items);
            if (!items) return '';
            return `<section class="space-y-3"><h4 class="font-semibold">Release: ${escapeWorkflowText(reviewValue(release.release_name))}</h4>
                <p class="text-sm"><strong>Theme:</strong> ${escapeWorkflowText(reviewValue(release.theme))}</p>
                <p class="text-sm"><strong>Focus:</strong> ${escapeWorkflowText(reviewValue(release.focus_area))}</p>
                <p class="text-sm leading-6"><strong>Reasoning:</strong> ${escapeWorkflowText(reviewValue(release.reasoning))}</p>
                <div class="space-y-3">${items.map(backlogItemMarkup).join('')}</div>
            </section>`;
        }).join('')}
        <p class="text-sm"><strong>${escapeWorkflowText(contentCompleteLabel)}:</strong> ${escapeWorkflowText(reviewValue(candidate.is_complete))}</p>
        ${reviewListMarkup('Clarifying questions', candidate.clarifying_questions)}
    </div>`;
}

function acceptedRoadmapBacklogItemIds(value) {
    const release = reviewObject(value);
    if (!release) return null;
    const directIds = reviewItems(release.backlog_item_ids);
    const ids = directIds ?? reviewItems(release.backlog_items)?.map((rawItem) => reviewObject(rawItem)?.backlog_item_id);
    if (!ids || !ids.every((id) => typeof id === 'string' && id.trim())) return null;
    return ids;
}

function acceptedRoadmapMatchingMilestone(progress, index, backlogItemIds) {
    const milestones = reviewItems(reviewObject(progress)?.milestones);
    if (!milestones || !backlogItemIds) return null;
    const milestone = reviewObject(milestones[index]);
    const milestoneIds = acceptedRoadmapBacklogItemIds(milestone);
    return milestoneIds?.length === backlogItemIds.length
        && milestoneIds.every((id, itemIndex) => id === backlogItemIds[itemIndex])
        ? milestone
        : null;
}

function acceptedRoadmapStoryEvidenceMarkup(milestone) {
    if (!milestone) return '<p class="mt-2 text-sm text-slate-700">Linked Story and Sprint progress is unavailable for this milestone.</p>';
    const stories = reviewItems(milestone.stories) || [];
    const qualification = milestone.evidence_state === 'qualified'
        ? '<p class="mt-2 text-sm text-amber-800">Linked Story evidence is qualified; it does not establish delivery progress.</p>'
        : '';
    const storyMarkup = stories.length
        ? stories.map((rawStory) => {
            const story = reviewObject(rawStory);
            if (!story) return '';
            const sprints = reviewItems(story.sprints) || [];
            const history = story.is_superseded ? ' · superseded history' : '';
            const evidence = story.evidence_state === 'qualified'
                ? ` · evidence qualified (${escapeWorkflowText(reviewValue(story.evidence_code))})`
                : '';
            const sprintMarkup = sprints.length
                ? sprints.map((rawSprint) => {
                    const sprint = reviewObject(rawSprint);
                    if (!sprint) return '';
                    const retry = sprint.retry_attempt_id === null || sprint.retry_attempt_id === undefined
                        ? 'original attempt'
                        : `retry attempt #${escapeWorkflowText(reviewValue(sprint.retry_attempt_id))}`;
                    return `#${escapeWorkflowText(reviewValue(sprint.sprint_id))} (${escapeWorkflowText(reviewValue(sprint.status || sprint.state))}, ${retry})`;
                }).join(', ')
                : 'none';
            return `<li>Story #${escapeWorkflowText(reviewValue(story.story_id))}${history} · source artifact ${escapeWorkflowText(reviewValue(story.source_story_artifact_id))}/${escapeWorkflowText(reviewValue(story.source_story_item_id))}${evidence} · Sprints: ${sprintMarkup}</li>`;
        }).join('')
        : '<li>No exact linked Story evidence.</li>';
    return `${qualification}<p class="mt-2 text-sm text-slate-700">Aggregate milestone completion not established by these links.</p><ul class="mt-2 space-y-1 text-sm text-slate-700">${storyMarkup}</ul>`;
}

function acceptedRoadmapMilestoneMarkup(roadmap, progress) {
    const releases = reviewItems(roadmap.roadmap_releases) || [];
    const activeSprint = reviewObject(reviewObject(progress)?.active_sprint);
    return releases.map((rawRelease, index) => {
        const release = reviewObject(rawRelease);
        if (!release) return '';
        const ordinal = index + 1;
        const items = reviewItems(release.backlog_items) || [];
        const backlogItemIds = acceptedRoadmapBacklogItemIds(release);
        const milestone = acceptedRoadmapMatchingMilestone(progress, index, backlogItemIds);
        const milestoneCurrent = activeSprint?.status === 'active'
            && (reviewItems(milestone?.stories) || []).some((rawStory) => {
                const story = reviewObject(rawStory);
                return (reviewItems(story?.sprints) || []).some((rawSprint) => {
                    const sprint = reviewObject(rawSprint);
                    return sprint?.sprint_id === activeSprint.sprint_id
                        && sprint?.retry_attempt_id === activeSprint.retry_attempt_id;
                });
            });
        const pbiLabel = backlogItemIds?.length
            ? ` · ${backlogItemIds.length} ${backlogItemIds.length === 1 ? 'PBI' : 'PBIs'}`
            : '';
        const currentMarker = milestoneCurrent
            ? `<span class="ml-2 text-sm font-medium text-emerald-800" data-roadmap-active-milestone="${ordinal}">Current active Sprint touches this milestone.</span>`
            : '';
        const disclosureKey = `roadmap:${reviewValue(roadmap.roadmap_artifact_id)}:${reviewValue(roadmap.artifact_fingerprint)}:${ordinal}:${(backlogItemIds || []).join(',')}`;
        return `<details class="rounded border border-emerald-200 bg-white p-3" data-roadmap-milestone="${ordinal}" data-workspace-roadmap-milestone-disclosure="${escapeWorkflowText(disclosureKey)}"><summary class="cursor-pointer font-medium text-slate-900">${escapeWorkflowText(reviewValue(release.release_name))}${pbiLabel}${currentMarker}</summary><div class="mt-3 space-y-3"><p class="text-sm"><strong>Theme:</strong> ${escapeWorkflowText(reviewValue(release.theme))}</p><p class="text-sm"><strong>Focus:</strong> ${escapeWorkflowText(reviewValue(release.focus_area))}</p><p class="text-sm leading-6"><strong>Reasoning:</strong> ${escapeWorkflowText(reviewValue(release.reasoning))}</p><div class="space-y-3">${items.map(backlogItemMarkup).join('')}</div><section><h4 class="font-semibold">Linked delivery evidence</h4>${acceptedRoadmapStoryEvidenceMarkup(milestone)}</section></div></details>`;
    }).join('');
}

function acceptedRoadmapProgressMarkup(progress) {
    const value = reviewObject(progress);
    if (!value || value.state === 'unavailable') {
        return '<p class="text-sm text-slate-700">Linked Story and Sprint progress is unavailable. Accepted Roadmap content remains readable.</p>';
    }
    const activeSprint = reviewObject(value.active_sprint);
    const activeIdentity = activeSprint?.status === 'active'
        ? `${reviewValue(activeSprint.sprint_id)}${activeSprint.retry_attempt_id === null || activeSprint.retry_attempt_id === undefined ? '' : ` · retry attempt #${reviewValue(activeSprint.retry_attempt_id)}`}`
        : null;
    const activeMarkup = activeSprint?.state === 'unavailable'
        ? '<p class="text-sm text-amber-800">Current Sprint context is unavailable.</p>'
        : (activeIdentity
            ? `<p class="text-sm text-emerald-800" data-roadmap-active-sprint>Current active Sprint #${escapeWorkflowText(activeIdentity)}.</p>`
            : '<p class="text-sm text-slate-700">No current active Sprint is linked.</p>');
    const scopeEvidence = reviewItems(value.scope_evidence) || [];
    const scopeMarkup = value.state === 'qualified' || scopeEvidence.length
        ? '<p class="text-sm text-amber-800">Some linked Sprint evidence is unavailable; accepted Roadmap content remains readable.</p>'
        : '';
    return `<section class="space-y-3"><h4 class="font-semibold">Linked delivery evidence</h4>${activeMarkup}${scopeMarkup}</section>`;
}

function acceptedRoadmapCardMarkup(acceptedRoadmap) {
    if (acceptedRoadmap?.kind === 'error'
        && acceptedRoadmap.code === 'PLANNING_ARTIFACT_LINEAGE_INVALID') {
        return `<section class="rounded-lg border border-amber-300 bg-amber-50 p-4" data-accepted-roadmap="invalid"><h3 class="text-base font-semibold text-slate-900">Accepted Roadmap</h3><p class="mt-2 text-sm text-slate-700">Accepted Roadmap lineage is unavailable.</p></section>`;
    }
    if (acceptedRoadmap?.kind === 'error') {
        return `<section class="rounded-lg border border-amber-300 bg-amber-50 p-4" data-accepted-roadmap="error"><h3 class="text-base font-semibold text-slate-900">Accepted Roadmap</h3><p class="mt-2 text-sm text-slate-700">Accepted Roadmap data is unavailable: ${escapeWorkflowText(acceptedRoadmap.message || 'read failed')}</p></section>`;
    }
    if (acceptedRoadmap?.kind === 'unavailable') {
        return `<section class="rounded-lg border border-amber-300 bg-amber-50 p-4" data-accepted-roadmap="unavailable"><h3 class="text-base font-semibold text-slate-900">Accepted Roadmap</h3><p class="mt-2 text-sm text-slate-700">Accepted Roadmap data has not been loaded.</p></section>`;
    }
    const data = acceptedRoadmap?.data;
    if (!data || data.state === 'absent') {
        return `<section class="rounded-lg border border-slate-200 bg-white p-4" data-accepted-roadmap="absent"><h3 class="text-base font-semibold text-slate-900">Accepted Roadmap</h3><p class="mt-2 text-sm text-slate-600">No accepted Roadmap is available.</p></section>`;
    }
    const roadmap = reviewObject(data.roadmap);
    if (data.state !== 'accepted' || !roadmap) {
        return `<section class="rounded-lg border border-amber-300 bg-amber-50 p-4" data-accepted-roadmap="invalid"><h3 class="text-base font-semibold text-slate-900">Accepted Roadmap</h3><p class="mt-2 text-sm text-slate-700">Accepted Roadmap lineage is unavailable.</p></section>`;
    }
    const acceptance = reviewObject(data.acceptance);
    return `<section class="rounded-lg border border-emerald-200 bg-emerald-50 p-4 space-y-3" data-accepted-roadmap="accepted"><div><p class="text-xs font-semibold uppercase tracking-wide text-emerald-700">Accepted content</p><h3 class="text-base font-semibold text-slate-900">Accepted Roadmap</h3><p class="mt-1 text-sm text-slate-700">Roadmap #${escapeWorkflowText(reviewValue(roadmap.roadmap_artifact_id))} · ${escapeWorkflowText(reviewValue(roadmap.artifact_fingerprint))}</p><p class="mt-1 text-sm leading-6"><strong>Summary:</strong> ${escapeWorkflowText(reviewValue(roadmap.roadmap_summary))}</p></div>${acceptedRoadmapProgressMarkup(data.progress)}<section class="space-y-3">${acceptedRoadmapMilestoneMarkup(roadmap, data.progress)}</section><p class="text-sm"><strong>Roadmap content complete:</strong> ${escapeWorkflowText(reviewValue(roadmap.is_complete))}</p>${reviewListMarkup('Clarifying questions', roadmap.clarifying_questions)}${acceptance ? `<p class="text-sm text-slate-700">Accepted by ${escapeWorkflowText(reviewValue(acceptance.reviewer))}</p>` : ''}</section>`;
}

function storyReviewMarkup(review, candidate) {
    const lineage = reviewObject(review.lineage);
    const items = reviewItems(candidate.story_items);
    if (!lineage || !items) return '';
    return `<div class="space-y-4"><section><h4 class="mb-2 font-semibold">Source requirement</h4>${backlogItemMarkup(lineage.backlog_item)}</section>
        ${items.map(storyItemMarkup).join('')}
        <p class="text-sm"><strong>Complete:</strong> ${escapeWorkflowText(reviewValue(candidate.is_complete))}</p>
        ${reviewListMarkup('Clarifying questions', candidate.clarifying_questions)}
    </div>`;
}

function sprintReviewMarkup(candidate, projectId) {
    const stories = reviewItems(candidate.selected_stories);
    if (!stories) return '';
    const owner = sprintOwnerDisplayProjection(candidate.sprint_owner, projectId);
    if (!owner) return '';
    return `<div class="space-y-4">
        <p class="text-sm"><strong>Sprint owner:</strong> ${escapeWorkflowText(sprintOwnerKindLabel(owner.kind))} — ${escapeWorkflowText(owner.display_label)}</p>
        <p class="text-sm"><strong>Sprint goal:</strong> ${escapeWorkflowText(reviewValue(candidate.sprint_goal))}</p>
        ${stories.map((rawStory) => {
            const story = reviewObject(rawStory);
            const tasks = reviewItems(story?.tasks);
            if (!story || !tasks) return '';
            return `${storyItemMarkup(story)}<div class="mt-3 space-y-3"><h4 class="font-semibold">Tasks</h4>${tasks.map(taskMarkup).join('')}</div>`;
        }).join('')}
    </div>`;
}

function planningReviewContentMarkup(review) {
    const candidate = reviewObject(review?.candidate);
    if (!candidate) return '';
    if (review.phase === 'backlog') return backlogReviewMarkup(candidate);
    if (review.phase === 'roadmap') return roadmapReviewMarkup(candidate);
    if (review.phase === 'story') return storyReviewMarkup(review, candidate);
    if (review.phase === 'sprint_plan') return sprintReviewMarkup(candidate, review.project_id);
    return '';
}

function planningReviewAcceptButtonMarkup(scope, index, isAcceptable) {
    if (isAcceptable) {
        return `<button type="button" data-planning-review="${escapeWorkflowText(scope)}" data-review-index="${index}" data-review-decision="accepted" class="${BUTTON_PRIMARY}">Accept</button>`;
    }
    return `<button type="button" data-planning-review="${escapeWorkflowText(scope)}" data-review-index="${index}" data-review-decision="accepted" disabled class="${BUTTON_PRIMARY} opacity-50 cursor-not-allowed" title="Acceptance disabled: required INVEST, sizing, or ordering evidence is missing or malformed">Accept</button>`;
}

function planningReviewCardMarkup(label, selected, scope, index = 0) {
    if (!selected?.review || !selected?.binding || selected.review.review?.state !== 'pending') return '';
    const content = planningReviewContentMarkup(selected.review);
    if (!content) return '';
    const isStory = scope === 'story';
    const isAcceptable = !isStory || isStoryReviewAcceptable(selected.review);
    const sentinelFields = isStory ? storyReviewSentinelFields(selected.review) : [];
    const sentinelFieldMarkup = sentinelFields.length > 0
        ? ` Invalid fields: ${sentinelFields.map(escapeWorkflowText).join(', ')}.`
        : '';

    const candidate = reviewObject(selected.review.candidate);
    const correctedIdentity = scope === 'backlog'
        && Number.isInteger(candidate?.backlog_artifact_id)
        && Number.isInteger(candidate?.version_number)
        && Number.isInteger(candidate?.supersedes_backlog_artifact_id)
        ? `Corrected Backlog candidate v${escapeWorkflowText(candidate.version_number)} (#${escapeWorkflowText(candidate.backlog_artifact_id)}), replacing #${escapeWorkflowText(candidate.supersedes_backlog_artifact_id)}`
        : null;
    const sprintPlanIdentity = scope === 'sprint'
        && positiveInteger(candidate?.sprint_plan_artifact_id)
        ? `<p class="mt-1 text-xs text-slate-600" data-sprint-plan-identity="true">Plan #${escapeWorkflowText(candidate.sprint_plan_artifact_id)} · Pending review</p>`
        : '';
    const tabIndex = scope === 'backlog' ? ' tabindex="-1"' : '';

    return `<article class="rounded-lg border border-slate-300 bg-white p-4" data-planning-review-card="${escapeWorkflowText(scope)}"${tabIndex}>
        <h3 class="text-sm font-semibold">${correctedIdentity ? `${correctedIdentity} - ` : ''}${escapeWorkflowText(label)}</h3>
        ${sprintPlanIdentity}
        ${!isAcceptable ? `<div class="mt-2 rounded-md border border-rose-300 bg-rose-50 p-3 text-xs text-rose-800 font-medium" data-review-error="invalid-story-evidence">Story proposal cannot be accepted: required INVEST, sizing, or ordering evidence is missing or malformed. Acceptance is disabled.${sentinelFieldMarkup}</div>` : ''}
        <div class="mt-3 space-y-4">${content}</div>
        <div class="mt-4 flex flex-wrap gap-2">
            ${planningReviewAcceptButtonMarkup(scope, index, isAcceptable)}
            <button type="button" data-planning-review="${escapeWorkflowText(scope)}" data-review-index="${index}" data-review-decision="feedback" class="${BUTTON_SECONDARY}">Request changes</button>
            <button type="button" data-planning-review="${escapeWorkflowText(scope)}" data-review-index="${index}" data-review-decision="rejected" class="${BUTTON_DANGER}">Reject</button>
        </div>
    </article>`;
}

const BACKLOG_FEEDBACK_MODES = {
    BACKLOG_REVISION_REQUIRED: {
        mode: 'revision-ready', category: 'available', recommendation: 'recovery', attempt: false,
        status: 'Backlog Feedback recorded',
    },
    BACKLOG_GENERATION_ACTIVE: {
        mode: 'active', category: 'waiting', recommendation: 'required', attempt: false,
        status: 'Backlog correction is in progress. The recorded Feedback remains current.',
    },
    BACKLOG_GENERATION_FAILED: {
        mode: 'failed-retry', category: 'available', recommendation: 'recovery', attempt: true,
        status: 'Backlog correction failed. No corrected candidate was produced; the recorded Feedback remains current.',
    },
    BACKLOG_GENERATION_RECOVERY_REQUIRED: {
        mode: 'expired-recovery', category: 'available', recommendation: 'recovery', attempt: true,
        status: 'The previous Backlog correction attempt expired. The recorded Feedback remains current and can be retried.',
    },
};

function isConcreteReviewIdentity(id, fingerprint) {
    return Number.isInteger(id) && id > 0
        && typeof fingerprint === 'string' && Boolean(fingerprint.trim());
}

function isCanonicalFactReferenceId(value) {
    return typeof value === 'string' && /^[1-9][0-9]*$/.test(value);
}

function isBacklogFeedbackContinuationDecision(decision) {
    return decision?.node_id === 'backlog.generate'
        && decision.instance_key === null
        && decision.request_kind === 'record_backlog_draft'
        && Boolean(BACKLOG_FEEDBACK_MODES[decision.reason_code]);
}

function backlogFeedbackContinuationProjection(state) {
    const backlog = reviewObject(state?.planningReviews?.backlog);
    if (backlog !== null && Object.keys(backlog).length === 0) {
        return { kind: 'absent' };
    }
    if (backlog === null
        || !Object.prototype.hasOwnProperty.call(backlog, 'continuation')) {
        return { kind: 'error', code: 'BACKLOG_FEEDBACK_PROJECTION_INVALID' };
    }
    const continuation = reviewObject(backlog.continuation);
    const binding = reviewObject(continuation?.binding);
    const review = reviewObject(continuation?.review);
    const candidate = reviewObject(review?.candidate);
    const lineage = reviewObject(review?.lineage);
    const specification = reviewObject(lineage?.specification);
    const productGoal = reviewObject(lineage?.product_goal);
    if (!binding || !review || !candidate || !specification || !productGoal
        || binding.node_id !== 'backlog.generate'
        || binding.instance_key !== null
        || typeof binding.decision_fingerprint !== 'string'
        || !binding.decision_fingerprint
        || review.phase !== 'backlog'
        || review.review?.state !== 'feedback'
        || typeof review.review?.rationale !== 'string'
        || !review.review.rationale.trim()) {
        return { kind: 'error', code: 'BACKLOG_FEEDBACK_PROJECTION_INVALID' };
    }
    const decisions = Array.isArray(state?.position?.decisions) ? state.position.decisions : [];
    const continuationDecisions = decisions.filter(isBacklogFeedbackContinuationDecision);
    if (continuationDecisions.length !== 1) return { kind: 'error', code: 'BACKLOG_FEEDBACK_PROJECTION_INVALID' };
    const decision = continuationDecisions[0];
    if (decision.decision_fingerprint !== binding.decision_fingerprint) {
        return { kind: 'error', code: 'BACKLOG_FEEDBACK_PROJECTION_INVALID' };
    }
    const mode = BACKLOG_FEEDBACK_MODES[decision?.reason_code];
    if (!mode || decision.node_id !== 'backlog.generate'
        || decision.instance_key !== null
        || decision.request_kind !== 'record_backlog_draft'
        || decision.category !== mode.category
        || decision.recommendation_kind !== mode.recommendation) {
        return { kind: 'error', code: 'BACKLOG_FEEDBACK_PROJECTION_INVALID' };
    }
    const references = Array.isArray(decision.fact_references) ? decision.fact_references : [];
    const expected = {
        backlog: [candidate.backlog_artifact_id, candidate.artifact_fingerprint],
        specification: [specification.spec_version_id, specification.spec_hash],
        product_goal: [productGoal.product_goal_artifact_id, productGoal.product_goal_fingerprint],
    };
    if (Object.values(expected).some(([id, fingerprint]) => !isConcreteReviewIdentity(id, fingerprint))) {
        return { kind: 'error', code: 'BACKLOG_FEEDBACK_PROJECTION_INVALID' };
    }
    const allowed = mode.attempt ? new Set([...Object.keys(expected), 'node_attempt']) : new Set(Object.keys(expected));
    if (references.some((reference) => !allowed.has(reference?.fact_type))) {
        return { kind: 'error', code: 'BACKLOG_FEEDBACK_PROJECTION_INVALID' };
    }
    for (const [factType, [factId, fingerprint]] of Object.entries(expected)) {
        const matches = references.filter((reference) => reference?.fact_type === factType);
        if (matches.length !== 1
            || !isCanonicalFactReferenceId(matches[0].fact_id)
            || matches[0].fact_id !== String(factId)
            || matches[0].fingerprint !== fingerprint) {
            return { kind: 'error', code: 'BACKLOG_FEEDBACK_PROJECTION_INVALID' };
        }
    }
    const attempts = references.filter((reference) => reference?.fact_type === 'node_attempt');
    if (attempts.length !== (mode.attempt ? 1 : 0)
        || (mode.attempt && (!isCanonicalFactReferenceId(attempts[0].fact_id)
            || typeof attempts[0].fingerprint !== 'string'
            || !attempts[0].fingerprint.trim()))) {
        return { kind: 'error', code: 'BACKLOG_FEEDBACK_PROJECTION_INVALID' };
    }
    return { kind: 'display', mode: mode.mode, decision, candidate, review };
}

function backlogCorrectionActionBinding(state, continuation) {
    if (continuation?.kind === 'absent') return { kind: 'unavailable', reason: 'absent' };
    if (continuation?.kind !== 'display') return { kind: 'error', code: 'BACKLOG_CORRECTION_ACTION_INVALID' };
    if (continuation.mode === 'active') return { kind: 'unavailable', reason: 'active' };
    const matches = (Array.isArray(state?.actions) ? state.actions : []).filter((action) => (
        action?.node_id === 'backlog.generate'
        && action.instance_key === null
        && action.request_kind === 'record_backlog_draft'
        && action.endpoint === 'backlog/generate'
        && action.transport === 'semantic'
    ));
    return matches.length === 1
        ? { kind: 'ready', action: matches[0] }
        : { kind: 'error', code: 'BACKLOG_CORRECTION_ACTION_INVALID' };
}

function backlogCorrectionActionDetails(action) {
    if (!action) return null;
    return {
        label: 'Regenerate Backlog from feedback',
        busyLabel: 'Regenerating Backlog from feedback...',
        description: 'Generate a corrected Product Backlog from the recorded Feedback.',
        icon: 'refresh',
    };
}

function backlogFeedbackContinuationMarkup(continuation, actionBinding) {
    if (continuation?.kind !== 'display') {
        return `<section data-backlog-feedback-projection-error="true" role="alert" tabindex="-1" class="rounded-lg border border-red-300 bg-red-50 p-4 text-sm text-red-800">Backlog Feedback state is unavailable. Reload before taking another action.</section>`;
    }
    const candidate = continuation.candidate;
    const details = actionBinding?.kind === 'ready'
        ? backlogCorrectionActionDetails(actionBinding.action)
        : null;
    const action = details ? `<div data-backlog-correction-action="true" data-delivery-generation-action="record_backlog_draft" ${deliveryActionBindingAttributes(actionBinding.action)} tabindex="-1" class="mt-4">
        <p class="mb-3 text-sm leading-6 text-slate-600">${details.description}</p>
        <button type="button" data-direct-action="record_backlog_draft" class="${BUTTON_PRIMARY}">
            <span class="material-symbols-outlined" aria-hidden="true">${details.icon}</span>
            <span data-delivery-action-label="true">${details.label}</span>
        </button>
        <p data-delivery-action-status="true" hidden role="status" aria-live="polite" aria-atomic="true" class="mt-3 text-sm leading-6 text-slate-700"></p>
    </div>` : '';
    const actionError = actionBinding?.kind === 'error'
        ? '<p data-backlog-feedback-projection-error="true" role="alert" tabindex="-1" class="mt-4 text-sm text-red-800">Backlog correction action is unavailable. Reload before taking another action.</p>'
        : '';
    return `<section data-backlog-feedback-continuation="true" tabindex="-1" class="rounded-lg border border-amber-300 bg-amber-50 p-4">
        <h3 class="text-sm font-semibold text-amber-950">${escapeWorkflowText(BACKLOG_FEEDBACK_MODES[continuation.decision.reason_code].status)}</h3>
        <p class="mt-2 text-sm font-semibold text-slate-800">Backlog candidate v${escapeWorkflowText(candidate.version_number)} (#${escapeWorkflowText(candidate.backlog_artifact_id)})</p>
        <div class="mt-3 space-y-4">${backlogReviewMarkup(candidate)}</div>
        <p class="mt-4 text-sm leading-6 text-amber-950"><strong>Feedback:</strong> ${escapeWorkflowText(continuation.review.review.rationale)}</p>
        ${actionError}${action}
    </section>`;
}

function backlogPendingReviewIsValid(backlog) {
    const binding = reviewObject(backlog?.binding);
    return binding !== null
        && typeof binding.decision_fingerprint === 'string'
        && Boolean(binding.decision_fingerprint.trim())
        && binding.instance_key === null
        && reviewObject(backlog?.review) !== null
        && backlog.review.review?.state === 'pending';
}

function backlogProjectionErrorMarkup() {
    return '<section data-backlog-feedback-projection-error="true" role="alert" tabindex="-1" class="rounded-lg border border-red-300 bg-red-50 p-4 text-sm text-red-800">Backlog review state is unavailable. Reload before taking another action.</section>';
}

function deliveryActionBindingAttributes(action) {
    return [
        `data-delivery-action-node="${escapeWorkflowText(action.node_id)}"`,
        `data-delivery-action-instance="${escapeWorkflowText(action.instance_key ?? '')}"`,
        `data-delivery-action-has-instance="${action.instance_key === null || action.instance_key === undefined ? 'false' : 'true'}"`,
        `data-delivery-action-endpoint="${escapeWorkflowText(action.endpoint)}"`,
        `data-delivery-action-transport="${escapeWorkflowText(action.transport ?? '')}"`,
    ].join(' ');
}

function deliveryGenerationActionDetails(action, position = {}, reviews = {}, context = {}) {
    const config = DELIVERY_ACTION_CONFIG[action?.request_kind];
    if (!config) return null;
    if (action.request_kind !== 'record_story_draft') {
        return {
            label: config.label,
            busyLabel: config.busyLabel,
            description: config.description,
            icon: config.icon,
        };
    }
    const instanceKey = action.instance_key ?? '';
    const pbiId = instanceKey.startsWith('backlog_item:')
        ? instanceKey.slice('backlog_item:'.length)
        : (instanceKey || null);

    const decisions = Array.isArray(position?.decisions) ? position.decisions : [];
    const decision = decisions.find(
        (d) => d.node_id === action.node_id && d.instance_key === action.instance_key,
    );
    const reasonCode = decision?.reason_code ?? '';
    const isRevision = reasonCode === 'STORY_REVISION_REQUIRED' || decision?.recommendation_kind === 'recovery';
    const isCorrection = reasonCode === 'STORY_CORRECTION_AVAILABLE' || decision?.recommendation_kind === 'optional_reentry';

    let correctionBinding = null;
    if (isCorrection) {
        const references = Array.isArray(decision?.fact_references)
            ? decision.fact_references
            : [];
        const storyReferences = references.filter((reference) => reference?.fact_type === 'story');
        const artifactId = storyReferences.length === 1
            ? Number.parseInt(storyReferences[0].fact_id, 10)
            : null;
        if (
            action.endpoint !== 'story/correct'
            || !isSha256Fingerprint(decision?.decision_fingerprint)
            || !Number.isInteger(artifactId)
            || artifactId <= 0
            || !isSha256Fingerprint(storyReferences[0]?.fingerprint)
        ) return null;
        correctionBinding = {
            expectedDecision: decision.decision_fingerprint,
            acceptedStoryArtifactId: artifactId,
            acceptedStoryArtifactFingerprint: storyReferences[0].fingerprint,
        };
    }

    const acceptedStories = Array.isArray(context?.storyDependencies?.stories)
        ? context.storyDependencies.stories
        : [];
    const isBindingRecovery = isCorrection && acceptedStories.some((story) => (
        (
            story?.backlog_item_id === pbiId
            || Number(story?.source_story_artifact_id)
                === correctionBinding.acceptedStoryArtifactId
        )
        && (
            (Array.isArray(story?.readiness_blockers)
                && story.readiness_blockers.includes('STORY_ITEM_BINDING_INVALID'))
            || (Array.isArray(story?.validation_failures)
                && story.validation_failures.some(
                    (failure) => (failure?.code ?? failure?.rule_name)
                        === 'STORY_ITEM_BINDING_INVALID',
                ))
        )
    ));

    let intentVerb = 'Generate';
    let busyVerb = 'Generating';
    let description = config.description;
    if (isRevision) {
        intentVerb = 'Revise';
        busyVerb = 'Revising';
        description = 'Revise User Story drafts for this requirement based on review feedback.';
    } else if (isCorrection) {
        intentVerb = 'Correct';
        busyVerb = 'Correcting';
        description = isBindingRecovery
            ? 'Replace the binding-invalid accepted Story set from its exact immutable artifact.'
            : 'Generate replacement User Story drafts for this accepted requirement.';
    }

    let requirement = '';
    if (pbiId) {
        const pendingItems = Array.isArray(context?.storyPending?.items)
            ? context.storyPending.items
            : (Array.isArray(lifecycleState?.storyPending?.items)
                ? lifecycleState.storyPending.items
                : []);
        const pending = pendingItems.find((item) => item?.backlog_item_id === pbiId);
        if (pending?.requirement) {
            requirement = pending.requirement;
        }
    }

    const summarySuffix = requirement ? `: ${requirement}` : '';
    const label = pbiId ? `${intentVerb} Stories for ${pbiId}${summarySuffix}` : `${intentVerb} Stories`;
    const busyLabel = pbiId ? `${busyVerb} Stories for ${pbiId}...` : `${busyVerb} Stories...`;

    return {
        label,
        busyLabel,
        description,
        icon: config.icon,
        pbiId,
        requirement,
        intent: isRevision ? 'revision' : isCorrection ? 'correction' : 'generation',
        intentVerb,
        intentLabel: isRevision ? 'revision' : isCorrection ? 'correction' : 'generation',
        correctionBinding,
        isBindingRecovery,
    };
}

function deliveryGenerationActionMarkup(action, position = {}, reviews = {}, index = 0, context = {}) {
    const details = deliveryGenerationActionDetails(action, position, reviews, context);
    if (!details) return '';
    const bindingAttributes = deliveryActionBindingAttributes(action);
    const content = `<p class="mb-3 text-sm leading-6 text-slate-600">${escapeWorkflowText(details.description)}</p>`;
    if (action.request_kind === 'record_sprint_plan') {
        if (!canGenerateSprintPlan(context)) {
            return `<section role="alert" data-sprint-candidate-projection-error="true" class="rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-800">${content}<p><strong>Sprint candidate projection unavailable.</strong> Reload after current selected-scope dependency confirmation; Sprint generation remains blocked.</p></section>`;
        }
        const owner = sprintOwnerProjection(context);
        if (!owner) {
            return `<section role="alert" data-sprint-owner-projection-error="true" class="rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-800">${content}<p><strong>Sprint owner projection unavailable.</strong> Reload before generating a Sprint plan.</p></section>`;
        }
        const capacity = sprintCapacityProjection(context);
        if (!capacity || capacity.status === 'unavailable') {
            return `<section role="alert" data-sprint-capacity-projection-error="true" class="rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-800">${content}<p><strong>Sprint capacity recommendation unavailable.</strong> Reload before generating a Sprint plan.</p></section>`;
        }
        const recommendedValue = capacity.points === null ? '' : ` value="${capacity.points}"`;
        const disabledAttr = capacity.points === null ? ' disabled' : '';
        const capacityGuidance = capacity.status === 'recommended'
            ? `<p class="mt-1 text-xs leading-5 text-slate-500">Recommendation from completed Sprint metrics: ${escapeWorkflowText(capacity.rationale)}</p>`
            : `<p class="mt-1 text-xs leading-5 text-slate-500">${escapeWorkflowText(capacity.rationale)}</p>`;

        return `<form data-delivery-generation-action="${escapeWorkflowText(action.request_kind)}"
            data-delivery-generation-form="${escapeWorkflowText(action.request_kind)}" ${bindingAttributes}
            class="space-y-4 rounded-lg border border-slate-200 p-4">
            ${content}
            <div class="max-w-xl">
                <p class="text-sm font-semibold">Sprint owner</p>
                <p class="mt-1 break-anywhere text-sm leading-6 text-slate-700" data-sprint-owner-kind="${escapeWorkflowText(owner.kind)}">${escapeWorkflowText(owner.display_label)}</p>
                <label for="delivery-team-name-${index}" class="mt-4 block text-sm font-semibold">Named team override</label>
                <input id="delivery-team-name-${index}" name="team_name" type="text" autocomplete="organization"
                    class="mt-1.5 w-full rounded-lg border-slate-300 text-sm focus:border-accent focus:ring-accent" />
                <p class="mt-1 text-xs leading-5 text-slate-500">Optional. Leave blank to use the resolved Sprint owner.</p>
                <label for="delivery-max-story-points-${index}" class="mt-4 block text-sm font-semibold">Maximum story points</label>
                <input id="delivery-max-story-points-${index}" name="max_story_points" type="number" min="1" step="1" inputmode="numeric" required${recommendedValue}
                    class="mt-1.5 w-full rounded-lg border-slate-300 text-sm focus:border-accent focus:ring-accent" />
                ${capacityGuidance}
                <div data-sprint-capacity-recommendation aria-live="polite" hidden
                    class="mt-3 space-y-2 rounded-lg border border-slate-200 bg-slate-50 p-3 text-sm text-slate-700"></div>
            </div>
            <button type="submit"${disabledAttr} class="${BUTTON_PRIMARY}">
                <span class="material-symbols-outlined" aria-hidden="true">${details.icon}</span>
                <span data-delivery-action-label="true">${escapeWorkflowText(details.label)}</span>
            </button>
            <p data-delivery-action-status="true" hidden role="status" aria-live="polite" aria-atomic="true"
                class="text-sm leading-6 text-slate-700"></p>
        </form>`;
    }
    if (details.intent === 'correction' && action.availability === 'locked') {
        return `<section role="alert" data-story-correction-input-unavailable="true" ${bindingAttributes}
            class="mt-4 rounded-lg border border-amber-300 bg-amber-50 p-4 text-sm text-amber-900">
            <p class="mb-2 font-semibold">${escapeWorkflowText(details.label)}</p>
            ${content}
            <p><strong>Correction unavailable.</strong> The accepted Story artifact cannot be safely reconstructed as provider input. This action is locked.</p>
        </section>`;
    }
    const isMissingRequirement = action.request_kind === 'record_story_draft' && !details.requirement;
    const disabledAttr = isMissingRequirement ? ' disabled title="Requirement summary unavailable"' : '';
    const correctionPriority = details.intent === 'correction'
        ? ` data-story-correction-priority="${details.isBindingRecovery ? 'recovery' : 'secondary'}"`
        : '';
    const buttonClass = details.intent === 'correction' && !details.isBindingRecovery
        ? BUTTON_SECONDARY
        : BUTTON_PRIMARY;
    return `<div data-delivery-generation-action="${escapeWorkflowText(action.request_kind)}" ${bindingAttributes}${correctionPriority} class="mt-4">
        ${content}
        <button type="button" data-direct-action="${escapeWorkflowText(action.request_kind)}"${disabledAttr} class="${buttonClass}">
            <span class="material-symbols-outlined" aria-hidden="true">${details.icon}</span>
            <span data-delivery-action-label="true">${escapeWorkflowText(details.label)}</span>
        </button>
        <p data-delivery-action-status="true" hidden role="status" aria-live="polite" aria-atomic="true"
            class="mt-3 text-sm leading-6 text-slate-700"></p>
    </div>`;
}

function isSha256Fingerprint(value) {
    return typeof value === 'string' && /^sha256:[0-9a-f]{64}$/.test(value);
}

function isStructuralDiagnostic(value) {
    return Boolean(value && typeof value === 'object'
        && typeof (value.code ?? value.rule_name) === 'string'
        && (value.code ?? value.rule_name).trim()
        && typeof value.message === 'string'
        && value.message.trim());
}

const STRUCTURAL_EVIDENCE_PROVES = [
    'exact Story identity',
    'immutable accepted Story artifact/item binding',
    'accepted Backlog and Specification lineage',
    'parent-bounded Specification references',
    'required Story shape',
    'non-empty acceptance criteria',
    'current evidence and input fingerprints',
];
const STRUCTURAL_EVIDENCE_DOES_NOT_PROVE = [
    'semantic/model quality',
    'product value',
    'human Sprint selection',
    'dependency safety',
    'Sprint candidacy',
    'Sprint-generation readiness',
];

function parseStructuralEvidenceScope(value) {
    if (!value || typeof value !== 'object'
        || !Array.isArray(value.proves)
        || !Array.isArray(value.does_not_prove)) return null;
    const exact = (received, expected) => received.length === expected.length
        && received.every((item, index) => item === expected[index]);
    if (!exact(value.proves, STRUCTURAL_EVIDENCE_PROVES)
        || !exact(value.does_not_prove, STRUCTURAL_EVIDENCE_DOES_NOT_PROVE)) {
        return null;
    }
    return value;
}

function structuralEvidenceScopeMarkup(scope) {
    if (!scope) {
        return `<p role="alert" class="text-xs leading-5 text-red-700" data-story-evidence-scope-unavailable="true">Structural evidence scope is unavailable. Story controls are locked until the current exact proof boundary is loaded.</p>`;
    }
    const list = (items) => `<ul role="list" class="list-disc pl-5 space-y-1">${items.map((item) => `<li>${escapeWorkflowText(item)}</li>`).join('')}</ul>`;
    return `<section class="rounded border border-slate-200 bg-slate-50 p-3 text-xs leading-5 text-slate-700" data-story-evidence-scope="true"><p data-story-evidence-boundary="true">Structural checks do not establish quality, product value, selection, dependency safety, or Sprint readiness.</p><details class="mt-2"><summary class="cursor-pointer font-medium">View structural checks and limits</summary><div class="mt-3"><p><strong>Provider-free structural evidence proves:</strong></p>${list(scope.proves)}<p class="mt-2"><strong>It does not prove:</strong></p>${list(scope.does_not_prove)}</div></details></section>`;
}

function storyMutationPhase() {
    return activeStoryMutation?.phase ?? null;
}

function storyMutationLocked() {
    return ['submitting', 'awaiting_authority'].includes(storyMutationPhase());
}

function storyMutationStatusMarkup() {
    const phase = storyMutationPhase();
    if (phase === 'submitting') {
        return `<p role="status" aria-live="polite" class="text-xs text-slate-700">Story update is being submitted; controls remain locked.</p>`;
    }
    if (phase === 'awaiting_authority') {
        return `<p role="status" aria-live="polite" class="text-xs text-slate-700">Story update was accepted. Current project projection is reloading; controls remain locked.</p>`;
    }
    return '';
}

function parseStoryReadinessProjection(story) {
    if (!story || typeof story !== 'object' || !Number.isInteger(story.story_id) || story.story_id <= 0) return null;
    const eligibilityStatus = story.structural_eligibility_status;
    const selectionState = story.sprint_selection_state;
    const validationStatus = story.validation_status;
    const failures = story.validation_failures;
    if (
        typeof story.is_superseded !== 'boolean'
        || typeof story.structurally_eligible !== 'boolean'
        || !['eligible', 'ineligible', 'stale'].includes(eligibilityStatus)
        || !['unselected', 'selected', 'deferred'].includes(selectionState)
        || !isSha256Fingerprint(story.sprint_selection_state_fingerprint)
        || !(story.selected_scope_fingerprint === null || isSha256Fingerprint(story.selected_scope_fingerprint))
        || typeof story.dependency_safe !== 'boolean'
        || typeof story.sprint_candidate !== 'boolean'
        || !['validated', 'failed', 'unvalidated'].includes(validationStatus)
        || !Array.isArray(failures)
    ) return null;
    const isEligible = eligibilityStatus === 'eligible';
    const isCurrentFailure = eligibilityStatus === 'ineligible';
    const isMissingEvidence = eligibilityStatus === 'stale' && validationStatus === 'unvalidated';
    const isStaleEvidence = eligibilityStatus === 'stale' && validationStatus === 'validated';
    if (isEligible && (!story.structurally_eligible || validationStatus !== 'validated' || failures.length !== 0)) return null;
    if (isCurrentFailure && (story.structurally_eligible || validationStatus !== 'failed' || failures.length === 0 || !failures.every(isStructuralDiagnostic))) return null;
    if ((isMissingEvidence || isStaleEvidence) && (story.structurally_eligible || failures.length !== 0)) return null;
    if (!isEligible && !isCurrentFailure && !isMissingEvidence && !isStaleEvidence) return null;
    if (selectionState === 'selected' && isEligible && !isSha256Fingerprint(story.selected_scope_fingerprint)) return null;
    if (story.dependency_safe && (selectionState !== 'selected' || !isEligible || !isSha256Fingerprint(story.selected_scope_fingerprint))) return null;
    const expectedCandidate = !story.is_superseded
        && selectionState === 'selected'
        && isEligible
        && story.dependency_safe
        && story.selected_scope_fingerprint !== null;
    if (story.sprint_candidate !== expectedCandidate) return null;
    return {
        story,
        eligibilityStatus,
        selectionState,
        failures,
        isMissingEvidence,
        isStaleEvidence,
    };
}

function storySelectionButtons(projection, controlsLocked = false) {
    const { story, selectionState } = projection;
    const binding = `data-story-selection-id="${story.story_id}" data-story-selection-fingerprint="${story.sprint_selection_state_fingerprint}"`;
    const button = (intent, label, disabled = false) => {
        const locked = disabled || controlsLocked;
        return `<button type="button" ${binding} data-story-selection-intent="${intent}"${locked ? ' disabled aria-disabled="true"' : ''}${controlsLocked ? ' aria-busy="true"' : ''} aria-label="${label} for ${escapeWorkflowText(story.source_story_item_id || `Story #${story.story_id}`)}" class="${BUTTON_SECONDARY}"><span data-story-selection-label="true">${label}</span></button>`;
    };
    if (selectionState === 'selected') return `${button('remove', 'Remove from Sprint selection')}${button('defer', 'Defer')}`;
    if (selectionState === 'deferred') return `${button('select', 'Select for Sprint', !story.structurally_eligible)}${button('remove', 'Remove from Sprint selection')}`;
    return `${button('select', 'Select for Sprint', !story.structurally_eligible)}${button('defer', 'Defer')}`;
}

function activeStoryProjectionRows(stories) {
    if (!Array.isArray(stories)) return [];
    return stories.filter((story) => story?.is_superseded !== true);
}

function isStoryCompleted(story) {
    return story?.status === 'Done'
        || story?.status === 'Accepted'
        || story?.status === 'completed'
        || story?.resolution === 'Completed'
        || story?.resolution === 'Completed with AC changes'
        || story?.is_closed === true;
}

function storyReadinessMarkup(stories, context = {}) {
    const allActiveStories = activeStoryProjectionRows(stories);
    if (allActiveStories.length === 0) return '';

    const completedStories = allActiveStories.filter(isStoryCompleted);
    const activeStories = allActiveStories.filter((s) => !isStoryCompleted(s));

    const pendingItems = Array.isArray(context?.storyPending?.items)
        ? context.storyPending.items
        : (Array.isArray(lifecycleState?.storyPending?.items)
            ? lifecycleState.storyPending.items
            : []);
    const hasCurrentDependencies = Boolean(
        context && typeof context === 'object' && 'storyDependencies' in context,
    );
    const authoritativeDependencies = hasCurrentDependencies
        ? context.storyDependencies
        : lifecycleState?.storyDependencies;
    const evidenceScope = parseStructuralEvidenceScope(
        authoritativeDependencies?.structural_evidence_scope,
    );
    const controlsLocked = storyMutationLocked() || evidenceScope === null;

    const failedStories = activeStories.filter((s) => s.structurally_eligible === false);
    let commonBlockerBanner = '';
    const hasRepo = Boolean(lifecycleState?.repository?.repository?.worktree_path || context?.repository?.repository?.worktree_path);
    if (failedStories.length >= 2 && !hasRepo) {
        commonBlockerBanner = `
            <div class="rounded-md border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900 flex items-center justify-between gap-3" data-grouped-blocker-banner="true">
                <div class="flex items-center gap-2">
                    <span class="material-symbols-outlined text-amber-700 text-[18px]">warning</span>
                    <div>
                        <strong class="text-amber-950">Grouped Blocker: Missing Repository Binding</strong>
                        <p class="text-amber-800 mt-0.5">${failedStories.length} candidate stories are blocked because a local Git repository worktree is not yet attached to this project.</p>
                    </div>
                </div>
                <button type="button" data-stage-jump="Repository" class="shrink-0 rounded bg-amber-700 px-2.5 py-1 text-xs font-semibold text-white hover:bg-amber-800 transition-colors">Attach Repository</button>
            </div>
        `;
    }

    const storyRows = activeStories.map((story) => {
        const projection = parseStoryReadinessProjection(story);
        const pbiId = story?.backlog_item_id || '';
        const pending = pbiId ? pendingItems.find((item) => item?.backlog_item_id === pbiId) : null;
        const requirement = typeof pending?.requirement === 'string' && pending.requirement.trim()
            ? pending.requirement.trim()
            : '';
        const storyIdText = story?.source_story_item_id || `Story #${story?.story_id ?? '?'}`;
        if (!projection) {
            return `<div class="py-3" data-story-readiness-row="${escapeWorkflowText(story?.story_id ?? 'unknown')}"><p role="alert" class="text-sm text-red-700">Story state unavailable. Dependent Sprint-selection controls are locked until a complete current projection is available.</p><button type="button" disabled aria-disabled="true" class="${BUTTON_SECONDARY}">Sprint selection unavailable</button></div>`;
        }
        const { eligibilityStatus, selectionState, failures, isMissingEvidence, isStaleEvidence } = projection;
        const eligibilityLabel = eligibilityStatus === 'eligible' ? 'Structurally eligible' : (isMissingEvidence ? 'Structural evidence missing' : (isStaleEvidence ? 'Structural evidence stale' : 'Structural eligibility failed'));
        const selectionLabel = selectionState === 'selected' ? 'Selected for Sprint' : (selectionState === 'deferred' ? 'Deferred' : 'Unselected');
        const diagnostics = eligibilityStatus === 'ineligible' && failures.length > 0
            ? `<ul role="list" class="mt-2 space-y-1 text-xs text-red-700" data-story-validation-diagnostics="true">${failures.map((failure) => `<li><strong>${escapeWorkflowText(failure?.code || failure?.rule_name || 'Structural failure')}</strong>: ${escapeWorkflowText(failure?.message || 'Structural rule failed.')}</li>`).join('')}</ul>`
            : '';
        const reconcile = (isMissingEvidence || isStaleEvidence)
            ? `<button type="button" data-story-structural-reconcile-id="${story.story_id}"${controlsLocked ? ' disabled aria-disabled="true" aria-busy="true"' : ''} aria-label="Re-run structural checks for ${escapeWorkflowText(storyIdText)}" class="${BUTTON_SECONDARY}"><span data-story-reconcile-label="true">Re-run structural checks</span></button>`
            : '';

        const storyTitle = typeof story?.title === 'string' && story.title.trim() ? story.title : '';
        const storyStatement = typeof story?.statement === 'string' && story.statement.trim()
            ? story.statement
            : (typeof story?.description === 'string' && story.description.trim() ? story.description : '');
        const criteria = Array.isArray(story?.acceptance_criteria)
            ? story.acceptance_criteria.filter((c) => typeof c === 'string' && c.trim())
            : [];
        const contentStatus = story?.content_status || '';
        const contentError = story?.content_error || (
            contentStatus === 'missing'
                ? 'Accepted Story content is missing from the database.'
                : (contentStatus === 'inconsistent'
                    ? 'Accepted Story content does not match accepted artifact provenance.'
                    : (!storyTitle && !storyStatement
                        ? 'Accepted Story content is missing or unavailable.'
                        : (!storyTitle
                            ? 'Accepted Story title is missing.'
                            : (!storyStatement
                                ? 'Accepted Story statement is missing.'
                                : ''))))
        );

        const contentErrorMarkup = contentError
            ? `<div role="alert" class="rounded border border-amber-200 bg-amber-50 p-2 text-xs text-amber-800" data-story-content-error="true">${escapeWorkflowText(contentError)}</div>`
            : '';
        const isContentConsistent = contentStatus === 'consistent' && !contentError;
        const displayTitle = isContentConsistent ? storyTitle : '';
        const displayStatement = isContentConsistent ? storyStatement : '';
        const displayCriteria = isContentConsistent ? criteria : [];
        const titleMarkup = displayTitle
            ? `<h4 class="whitespace-pre-wrap break-anywhere text-sm font-semibold text-slate-900" data-story-title="true">${escapeWorkflowText(displayTitle)}</h4>`
            : '';
        const statementMarkup = displayStatement
            ? `<p class="whitespace-pre-wrap break-anywhere text-xs text-slate-700 leading-relaxed" data-story-statement="true">${escapeWorkflowText(displayStatement)}</p>`
            : '';
        const criteriaMarkup = displayCriteria.length > 0
            ? `<details class="mt-1 text-xs text-slate-700" data-story-criteria-details="true">
                <summary class="cursor-pointer font-medium text-slate-800 hover:text-slate-950">Acceptance Criteria (${displayCriteria.length})</summary>
                <ul role="list" class="mt-1 max-h-60 overflow-y-auto list-disc pl-5 space-y-0.5">
                    ${displayCriteria.map((criterion) => `<li class="whitespace-pre-wrap break-anywhere">${escapeWorkflowText(criterion)}</li>`).join('')}
                </ul>
            </details>`
            : '';
        const parentRequirementMarkup = requirement
            ? `<p class="text-xs text-slate-500 italic"><span class="font-medium not-italic text-slate-600">Parent Backlog context:</span> ${escapeWorkflowText(requirement)}</p>`
            : '';

        return `<div class="py-3 first:pt-0 last:pb-0 flex flex-col gap-3" data-story-readiness-row="${story.story_id}">
            <div class="min-w-0 space-y-1.5">
                <div class="flex items-center gap-2 flex-wrap">
                    <span class="font-semibold text-sm text-slate-900">${escapeWorkflowText(storyIdText)}</span>
                    ${pbiId ? `<span class="text-xs text-slate-500 font-mono">(${escapeWorkflowText(pbiId)})</span>` : ''}
                </div>
                ${titleMarkup}
                ${statementMarkup}
                ${contentErrorMarkup}
                ${criteriaMarkup}
                ${parentRequirementMarkup}
                <p class="text-xs text-slate-500">Rank: ${escapeWorkflowText(story.rank || '-')} · Points: ${escapeWorkflowText(story.story_points ?? '-')}</p>
            </div>
            <ul role="list" class="flex flex-wrap gap-2 text-xs"><li class="rounded-full border border-slate-300 px-2 py-0.5">${eligibilityLabel}</li><li class="rounded-full border border-slate-300 px-2 py-0.5">${selectionLabel}</li><li class="rounded-full border border-slate-300 px-2 py-0.5">${story.dependency_safe ? 'Dependency confirmed' : 'Dependencies not confirmed'}</li><li class="rounded-full border border-slate-300 px-2 py-0.5">${story.sprint_candidate ? 'Sprint candidate' : 'Not a Sprint candidate'}</li></ul>
            ${diagnostics}
            <div class="flex flex-wrap gap-2">${reconcile}${storySelectionButtons(projection, controlsLocked)}</div>
        </div>`;
    });

    let archiveSection = '';
    if (completedStories.length > 0) {
        archiveSection = `
            <details class="mt-4 rounded-lg border border-slate-200 bg-slate-50/70 p-3.5" data-completed-stories-archive="true">
                <summary class="cursor-pointer text-xs font-semibold text-slate-700 flex items-center justify-between">
                    <span>Completed Stories Archive (${completedStories.length} ${completedStories.length === 1 ? 'story' : 'stories'})</span>
                    <span class="rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-mono font-medium text-emerald-800">Closed in prior sprints</span>
                </summary>
                <div class="mt-3 divide-y divide-slate-200/60">
                    ${completedStories.map((story) => {
                        const storyIdText = story?.source_story_item_id || `Story #${story?.story_id ?? '?'}`;
                        const pbiId = story?.backlog_item_id || '';
                        return `
                            <div class="py-2.5 first:pt-0 last:pb-0 flex items-center justify-between text-xs">
                                <div class="min-w-0">
                                    <span class="font-semibold text-slate-800">${escapeWorkflowText(storyIdText)}</span>
                                    ${pbiId ? `<span class="text-slate-500 font-mono ml-1">(${escapeWorkflowText(pbiId)})</span>` : ''}
                                    <span class="text-slate-500 ml-2">· Points: ${escapeWorkflowText(story.story_points ?? '-')}</span>
                                </div>
                                <span class="rounded-full bg-emerald-50 border border-emerald-200 px-2 py-0.5 text-[10px] font-medium text-emerald-700">Completed</span>
                            </div>
                        `;
                    }).join('')}
                </div>
            </details>
        `;
    }

    const rowsContent = activeStories.length > 0
        ? `<div class="divide-y divide-slate-100">${storyRows.join('')}</div>`
        : '<p class="text-xs text-slate-500 py-3">All stories in current candidate pool are completed.</p>';

    return `<section class="rounded-lg border border-slate-200 bg-white p-4 space-y-3" aria-labelledby="story-readiness-heading" data-story-readiness-section="true">
        <div class="flex items-center justify-between border-b border-slate-100 pb-2">
            <h3 id="story-readiness-heading" class="text-sm font-bold text-ink">Story readiness and Sprint selection</h3>
            <span class="text-xs text-slate-500">${activeStories.length} accepted ${activeStories.length === 1 ? 'story' : 'stories'}</span>
        </div>
        ${commonBlockerBanner}
        ${structuralEvidenceScopeMarkup(evidenceScope)}
        ${storyMutationStatusMarkup()}
        ${rowsContent}
        ${archiveSection}
    </section>`;
}

function validateCandidateProjection(candidates) {
    if (!Array.isArray(candidates) || candidates.length === 0) {
        return {
            isValid: false,
            candidateStories: [],
            candidateIds: [],
            scopeFingerprint: null,
        };
    }
    const seenIds = new Set();
    let scopeFingerprint = null;
    const validStories = [];
    const validIds = [];

    for (const s of candidates) {
        if (!s || typeof s !== 'object') {
            return {
                isValid: false,
                candidateStories: [],
                candidateIds: [],
                scopeFingerprint: null,
            };
        }
        const readiness = parseStoryReadinessProjection(s);
        if (!readiness || !s.sprint_candidate || !s.dependency_safe || readiness.selectionState !== 'selected' || !s.structurally_eligible || !isSha256Fingerprint(s.selected_scope_fingerprint)) {
            return {
                isValid: false,
                candidateStories: [],
                candidateIds: [],
                scopeFingerprint: null,
            };
        }
        if (scopeFingerprint === null) scopeFingerprint = s.selected_scope_fingerprint;
        else if (scopeFingerprint !== s.selected_scope_fingerprint) {
            return { isValid: false, candidateStories: [], candidateIds: [], scopeFingerprint: null };
        }
        if (seenIds.has(s.story_id)) {
            return {
                isValid: false,
                candidateStories: [],
                candidateIds: [],
                scopeFingerprint: null,
            };
        }
        seenIds.add(s.story_id);
        validStories.push(s);
        validIds.push(s.story_id);
    }

    return {
        isValid: true,
        candidateStories: validStories,
        candidateIds: validIds,
        scopeFingerprint,
    };
}

function sprintGenerationCandidateIds(context = {}) {
    const candidates = validateCandidateProjection(context?.sprintCandidates?.items);
    const dependencies = selectedScopeDependencies(
        context?.storyDependencies?.stories,
        context?.storyDependencies,
    );
    const candidateIds = [...candidates.candidateIds].sort((left, right) => left - right);
    const dependencyCandidateIds = dependencies.scopeStories
        .filter((story) => story.sprint_candidate)
        .map((story) => story.story_id)
        .sort((left, right) => left - right);
    const candidateVectorMatches = candidateIds.length === dependencyCandidateIds.length
        && candidateIds.every((storyId, index) => storyId === dependencyCandidateIds[index]);
    const isCurrent = candidates.isValid
        && dependencies.isWellFormed
        && candidates.scopeFingerprint === dependencies.scopeFingerprint
        && candidateVectorMatches;
    return isCurrent ? candidateIds : null;
}

function canGenerateSprintPlan(context = {}) {
    return sprintGenerationCandidateIds(context) !== null;
}

function selectedScopeDependencies(stories, dependencies) {
    if (!Array.isArray(stories) || !dependencies || typeof dependencies !== 'object'
        || !Array.isArray(dependencies.stories)
        || !Array.isArray(dependencies.edges)
        || !Array.isArray(dependencies.selected_story_ids)
        || !isSha256Fingerprint(dependencies.selected_scope_fingerprint)) {
        return { scopeStories: [], scopeIds: [], scopeEdges: [], isWellFormed: false };
    }
    const dependencyStories = activeStoryProjectionRows(dependencies.stories);
    const dependencyProjections = dependencyStories.map(parseStoryReadinessProjection);
    if (dependencyProjections.some((projection) => projection === null)) {
        return { scopeStories: [], scopeIds: [], scopeEdges: [], isWellFormed: false };
    }
    const dependencyById = new Map();
    for (const projection of dependencyProjections) {
        if (dependencyById.has(projection.story.story_id)) {
            return { scopeStories: [], scopeIds: [], scopeEdges: [], isWellFormed: false };
        }
        dependencyById.set(projection.story.story_id, projection);
    }
    const scopeIds = dependencies.selected_story_ids;
    if (scopeIds.length === 0
        || scopeIds.some((storyId) => !Number.isInteger(storyId) || storyId <= 0)
        || new Set(scopeIds).size !== scopeIds.length) {
        return { scopeStories: [], scopeIds: [], scopeEdges: [], isWellFormed: false };
    }
    const scopeProjections = scopeIds.map((storyId) => dependencyById.get(storyId));
    if (scopeProjections.some((projection) => !projection)
        || scopeProjections.some((projection) => !projection.story.structurally_eligible
            || projection.selectionState !== 'selected'
            || projection.story.selected_scope_fingerprint !== dependencies.selected_scope_fingerprint)) {
        return { scopeStories: [], scopeIds: [], scopeEdges: [], isWellFormed: false };
    }
    const scopeStories = scopeProjections.map((projection) => projection.story);
    const scopeIdSet = new Set(scopeIds);
    const dependencyStoryIds = new Set(dependencyById.keys());
    const rawEdges = dependencies.edges;
    const scopeEdges = [];
    const seenEdges = new Set();
    for (const edge of rawEdges) {
        if (!edge || typeof edge !== 'object'
            || !Number.isInteger(edge.dependent_story_id)
            || !Number.isInteger(edge.prerequisite_story_id)
            || edge.dependent_story_id <= 0
            || edge.prerequisite_story_id <= 0
            || edge.dependent_story_id === edge.prerequisite_story_id
            || !['proposed', 'active', 'rejected', 'retired'].includes(edge.status)
            || typeof edge.reason !== 'string'
            || !edge.reason.trim()) {
            return { scopeStories: [], scopeIds: [], scopeEdges: [], isWellFormed: false };
        }
        const edgeKey = `${edge.dependent_story_id}:${edge.prerequisite_story_id}`;
        if (seenEdges.has(edgeKey)) return { scopeStories: [], scopeIds: [], scopeEdges: [], isWellFormed: false };
        seenEdges.add(edgeKey);
        // Retired history can outlive the active projection of its endpoints.
        if (edge.status === 'retired') continue;
        if (!dependencyStoryIds.has(edge.dependent_story_id)
            || !dependencyStoryIds.has(edge.prerequisite_story_id)) {
            return { scopeStories: [], scopeIds: [], scopeEdges: [], isWellFormed: false };
        }
        if (scopeIdSet.has(edge.dependent_story_id) && ['proposed', 'active'].includes(edge.status)) {
            scopeEdges.push({
                dependent_story_id: edge.dependent_story_id,
                prerequisite_story_id: edge.prerequisite_story_id,
                reason: edge.reason,
                isExternal: !scopeIdSet.has(edge.prerequisite_story_id),
            });
        }
    }
    return {
        scopeStories,
        scopeIds,
        scopeEdges,
        scopeFingerprint: dependencies.selected_scope_fingerprint,
        isWellFormed: true,
    };
}

function storyDisplayLabel(story) {
    if (!story) return '';
    const id = story.source_story_item_id || (story.story_id != null ? `Story #${story.story_id}` : '');
    if (!id) return '';
    return story.backlog_item_id ? `${id} (${story.backlog_item_id})` : id;
}

function buildStoryLookupMap(candidateStories, dependencies) {
    const map = new Map();
    if (Array.isArray(dependencies?.stories)) {
        for (const s of activeStoryProjectionRows(dependencies.stories)) {
            if (s && typeof s === 'object' && s.story_id != null) {
                map.set(s.story_id, s);
            }
        }
    }
    if (Array.isArray(candidateStories)) {
        for (const s of candidateStories) {
            if (s && typeof s === 'object' && s.story_id != null) {
                map.set(s.story_id, s);
            }
        }
    }
    return map;
}

function storyDependencyReviewMarkup(action, stories, dependencies) {
    if (!action || action.request_kind !== 'apply_story_dependencies') return '';
    const { scopeStories, scopeEdges, isWellFormed } = selectedScopeDependencies(
        stories,
        dependencies,
    );
    const storyMap = buildStoryLookupMap(scopeStories, dependencies);
    const storySummary = isWellFormed
        ? (scopeStories.map((s) => storyDisplayLabel(s)).join(', ') || 'None')
        : 'Unavailable (current selected scope missing or malformed)';
    const edgeSummary = isWellFormed
        ? (scopeEdges.length > 0
            ? scopeEdges.map((e) => {
                const dep = storyMap.get(e.dependent_story_id);
                const prereq = storyMap.get(e.prerequisite_story_id);
                const depLabel = storyDisplayLabel(dep) || `Story #${e.dependent_story_id}`;
                const prereqLabel = storyDisplayLabel(prereq) || `Story #${e.prerequisite_story_id}`;
                const reason = e.reason ? ` - ${e.reason}` : '';
                const scopeLabel = e.isExternal ? ' (External/excluded prerequisite)' : '';
                return `${depLabel} -> ${prereqLabel}${scopeLabel}${reason}`;
            }).join('; ')
            : 'None (independent stories)')
        : 'Unavailable (current selected scope missing or malformed)';
    const bindingAttributes = deliveryActionBindingAttributes(action);
    const mutationPhase = activeDependencyMutation?.phase ?? null;
    const mutationSubmitting = mutationPhase === 'submitting';
    const mutationAwaitingProjection = mutationPhase === 'awaiting_authority';
    const mutationLocked = mutationSubmitting || mutationAwaitingProjection;
    const disabledAttr = isWellFormed && !mutationLocked ? '' : 'disabled aria-disabled="true"';
    const busyAttr = mutationLocked ? ' aria-busy="true"' : '';
    const buttonLabel = mutationSubmitting
        ? 'Submitting...'
        : (mutationAwaitingProjection ? 'Reloading...' : 'Confirm dependencies');
    const statusHidden = mutationLocked ? '' : 'hidden';
    const statusMessage = mutationSubmitting
        ? 'Dependency review is being submitted; controls remain locked.'
        : (mutationAwaitingProjection
            ? 'Dependency review was accepted. Current project projection is reloading; controls remain locked.'
            : '');

    return `<div class="rounded-lg border border-amber-200 bg-amber-50/50 p-4 space-y-3" data-dependency-review-section="true" ${bindingAttributes}>
        <div class="flex items-center gap-2">
            <span class="material-symbols-outlined text-amber-700" aria-hidden="true">account_tree</span>
            <h3 class="text-sm font-bold text-amber-900">Dependency review required</h3>
        </div>
        <p class="text-xs leading-5 text-amber-800">Review and confirm dependencies for the selected structurally eligible scope. This does not generate a Sprint.</p>
        <div class="text-xs text-slate-700 bg-white rounded border border-slate-200 p-2.5 space-y-1">
            <p><strong>Selected Stories:</strong> ${escapeWorkflowText(storySummary)}</p>
            <p><strong>Dependency edges:</strong> ${escapeWorkflowText(edgeSummary)}</p>
        </div>
        <button type="button" data-apply-dependencies="true" ${disabledAttr}${busyAttr} class="${BUTTON_PRIMARY}">
            <span class="material-symbols-outlined" aria-hidden="true">verified</span>
            <span data-delivery-action-label="true">${buttonLabel}</span>
        </button>
        <p data-delivery-action-status="true" ${statusHidden} role="status" aria-live="polite" aria-atomic="true"
            class="text-sm leading-6 text-slate-700">${statusMessage}</p>
    </div>`;
}

function sprintCandidatePoolMarkup(candidates) {
    const projection = validateCandidateProjection(candidates);
    if (!projection.isValid) return '';
    const { candidateStories } = projection;

    return `<div class="rounded-lg border border-emerald-200 bg-emerald-50/40 p-4 space-y-2" data-candidate-pool-section="true">
        <div class="flex items-center justify-between border-b border-emerald-100 pb-2">
            <div class="flex items-center gap-2">
                <span class="material-symbols-outlined text-accent" aria-hidden="true">view_list</span>
                <h3 class="text-sm font-bold text-emerald-950">Sprint candidate pool</h3>
            </div>
            <span class="text-xs font-semibold text-accent">${candidateStories.length} ${candidateStories.length === 1 ? 'candidate ready' : 'candidates ready'}</span>
        </div>
        <div class="grid gap-2">
            ${candidateStories.map((candidate) => `
                <div class="flex items-center justify-between rounded bg-white px-3 py-2 border border-emerald-100 text-xs">
                    <div class="flex items-center gap-2">
                        <span class="font-semibold text-slate-900">${escapeWorkflowText(candidate.source_story_item_id || (`Story #${candidate.story_id}`))}${candidate.backlog_item_id ? ` (${escapeWorkflowText(candidate.backlog_item_id)})` : ''}</span>
                    </div>
                    <div class="flex items-center gap-3 text-slate-600">
                        <span>Rank: ${escapeWorkflowText(candidate.rank || '-')}</span>
                        <span>Points: ${escapeWorkflowText(candidate.story_points ?? '-')}</span>
                        <span class="text-emerald-700 font-medium font-mono text-[11px] bg-emerald-50 px-1.5 py-0.5 rounded">Ready</span>
                    </div>
                </div>
            `).join('')}
        </div>
    </div>`;
}

function sprintAcceptedPlanEvidenceMarkup(plan) {
    const stories = plan.selected_stories.map((story) => `
        <li class="rounded-lg border border-slate-200 bg-white px-3 py-2">
            <p class="font-semibold text-slate-900">${escapeWorkflowText(story.story_item_id)} · ${escapeWorkflowText(story.title)}</p>
            <p class="mt-1 text-xs text-slate-600">${story.story_points} points · ${story.task_count} ${story.task_count === 1 ? 'task' : 'tasks'}</p>
        </li>
    `).join('');
    return `<details class="mt-4 rounded-lg border border-slate-200 bg-slate-50 p-3" data-sprint-plan-evidence="true">
        <summary class="cursor-pointer text-sm font-semibold text-slate-800">Accepted planning evidence</summary>
        <div class="mt-3 space-y-3 text-sm text-slate-700">
            <p><strong>Accepted by:</strong> ${escapeWorkflowText(plan.acceptance.reviewer)} · ${escapeWorkflowText(plan.acceptance.decided_at)}</p>
            <p><strong>Rationale:</strong> ${escapeWorkflowText(plan.acceptance.rationale)}</p>
            <ul class="space-y-2">${stories}</ul>
        </div>
    </details>`;
}

function sprintRetryProgressMarkup(status, plan) {
    const retry = retrySprintScope(status)?.retry;
    if (!retry) return '';
    const titles = new Map((Array.isArray(plan?.selected_stories) ? plan.selected_stories : [])
        .map((story) => [story?.story_id, story?.title]));
    const tasks = Array.isArray(status?.tasks) ? status.tasks : [];
    const stories = Array.isArray(status?.stories) ? status.stories : [];
    return `<div class="mt-4 space-y-3" data-sprint-retry-progress="true">
        <p class="text-sm font-semibold text-slate-800">Current retry progress</p>
        <ul class="space-y-2">${tasks.map((task) => `<li data-sprint-retry-task-id="${task.task_id}" class="rounded border border-sky-200 bg-sky-50 px-3 py-2 text-sm text-slate-800"><strong>Task #${task.task_id}</strong> · Status: ${escapeWorkflowText(task.status)}</li>`).join('')}</ul>
        <ul class="space-y-2">${stories.map((story) => `<li data-sprint-retry-story-id="${story.story_id}" class="rounded border border-violet-200 bg-violet-50 px-3 py-2 text-sm text-slate-800"><strong>Story #${story.story_id}</strong>${titles.get(story.story_id) ? ` · ${escapeWorkflowText(titles.get(story.story_id))}` : ''} · Status: ${escapeWorkflowText(story.status)}</li>`).join('')}</ul>
    </div>`;
}

function sprintExecutionHistoryMarkup(history, status) {
    const projectId = status?.project_id;
    const sprint = reviewObject(status?.sprint);
    const sprintId = sprint?.sprint_id;
    if (
        !positiveInteger(projectId)
        || !positiveInteger(sprintId)
        || history?.project_id !== projectId
        || !Array.isArray(history?.execution_attempts)
    ) return '';
    const taskIds = new Set((Array.isArray(status?.tasks) ? status.tasks : [])
        .map((task) => task?.task_id).filter(positiveInteger));
    const attempts = history.execution_attempts
        .filter((attempt) => attempt?.sprint_id === sprintId)
        .sort((left, right) => left.ordinal - right.ordinal);
    if (!attempts.length) return '';
    const taskKeysMatch = (attempt, retryId) => {
        const expected = new Set([...taskIds].map((taskId) => (
            retryId === null ? `task:${taskId}` : `retry:${retryId}:task:${taskId}`
        )));
        const actual = Array.isArray(attempt?.task_instance_keys)
            ? attempt.task_instance_keys
            : null;
        return actual !== null
            && actual.length === expected.size
            && actual.every((key) => expected.has(key))
            && new Set(actual).size === actual.length;
    };
    const evidenceArraysPresent = (attempt) => (
        Array.isArray(attempt?.task_completions)
        && Array.isArray(attempt?.story_completions)
        && Array.isArray(attempt?.triage)
    );
    const original = attempts.filter((attempt) => attempt?.retry_attempt_id === null);
    if (
        original.length !== 1
        || original[0]?.ordinal !== 1
        || original[0]?.status !== sprint.status
        || original[0]?.predecessor_retry_attempt_id !== null
        || original[0]?.sprint_instance_key !== `sprint:${sprintId}`
        || !taskKeysMatch(original[0], null)
        || !evidenceArraysPresent(original[0])
    ) return '';
    const retries = attempts.filter((attempt) => attempt?.retry_attempt_id !== null);
    const retryScope = reviewObject(status?.current_retry);
    if (!retryScope && retries.length) return '';
    if (retryScope && !retries.length) return '';
    const retryIds = new Set();
    for (let index = 0; index < retries.length; index += 1) {
        const retry = retries[index];
        const retryId = retry?.retry_attempt_id;
        const prior = retries[index - 1];
        if (
            !positiveInteger(retryId)
            || retryIds.has(retryId)
            || retry.ordinal !== index + 2
            || !['planned', 'active', 'completed'].includes(retry.status)
            || retry.predecessor_retry_attempt_id
                !== (prior ? prior.retry_attempt_id : null)
            || retry.sprint_instance_key !== `retry:${retryId}:sprint:${sprintId}`
            || !taskKeysMatch(retry, retryId)
            || !evidenceArraysPresent(retry)
            || (prior && prior.status !== 'completed')
        ) return '';
        retryIds.add(retryId);
    }
    if (retryScope) {
        const current = retries.at(-1);
        if (
            current?.retry_attempt_id !== retryScope.retry_attempt_id
            || current.ordinal !== retryScope.ordinal
            || current.status !== retryScope.status
            || current.predecessor_retry_attempt_id
                !== retryScope.predecessor_retry_attempt_id
            || current.sprint_instance_key !== retryScope.sprint_instance_key
        ) return '';
    }
    return `<details class="mt-4 rounded-lg border border-slate-200 bg-white p-3" data-sprint-execution-history="true" open>
        <summary class="cursor-pointer text-sm font-semibold text-slate-800">Execution attempt history</summary>
        <ul class="mt-3 space-y-2 text-sm text-slate-700">${attempts.map((attempt) => `
            <li class="rounded border border-slate-200 bg-slate-50 px-3 py-2" data-sprint-attempt-ordinal="${attempt.ordinal}">
                <strong>Attempt ${attempt.ordinal}</strong> · ${escapeWorkflowText(attempt.status)}
            </li>`).join('')}</ul>
    </details>`;
}

function sprintStatusMarkup(
    sprintState,
    position = {},
    actions = [],
    context = {},
    { includeExecution = true } = {},
) {
    if (sprintState?.kind === 'absent') return '';
    if (sprintState?.kind !== 'ready') {
        return `<section role="alert" data-sprint-status-error="true" class="rounded-lg border border-red-300 bg-red-50 p-4 text-sm text-red-800"><strong>Sprint status unavailable.</strong> Reload before starting or continuing Sprint work. Controls remain locked.</section>`;
    }
    const status = sprintState.data;
    const sprint = status.sprint;
    const plan = status.accepted_plan;
    const retryScope = retrySprintScope(status);
    const effectiveStatus = status.effective_status ?? sprint.status;
    const heading = effectiveStatus === 'retired'
        ? `Sprint #${sprint.sprint_id} is retired`
        : retryScope
        ? `Attempt ${retryScope.retry.ordinal} is ${effectiveStatus}`
        : (sprint.status === 'planned'
        ? `Sprint #${sprint.sprint_id} is planned`
        : (sprint.status === 'active'
            ? `Sprint #${sprint.sprint_id} is active`
            : `Sprint #${sprint.sprint_id} is complete`));
    const start = sprintStartBinding(status, position, actions);
    const correction = sprintCorrectionBinding(status, position, actions);
    const retryAction = sprintRetryActionBinding(status, position, actions);
    const startBusy = activeSprintMutation !== null;
    const startMarkup = start ? `<button type="button" data-direct-action="start_sprint" ${deliveryActionBindingAttributes(start.action)}${startBusy ? ' disabled aria-disabled="true" aria-busy="true"' : ''} class="${BUTTON_PRIMARY}">
        <span class="material-symbols-outlined" aria-hidden="true">play_arrow</span>
        <span data-sprint-start-label="true">${startBusy ? 'Starting Sprint...' : 'Start Sprint'}</span>
    </button>` : (effectiveStatus === 'planned'
        ? '<p class="text-sm text-slate-600">Start is locked until the current graph and accepted-plan evidence agree.</p>'
        : '');
    const retryBusy = activeSprintRetryMutation !== null;
    const retryMarkup = sprint.status === 'completed' ? `<button type="button" data-direct-action="retry_sprint" data-sprint-retry-target="${sprint.sprint_id}"${retryAction ? ` ${deliveryActionBindingAttributes(retryAction.action)}` : ''}${retryBusy ? ' disabled aria-disabled="true" aria-busy="true"' : ''} class="${BUTTON_SECONDARY}">
        <span class="material-symbols-outlined" aria-hidden="true">restart_alt</span>
        <span data-sprint-retry-label="true">${retryBusy ? 'Retrying Sprint...' : 'Retry Sprint'}</span>
    </button>` : '';
    const correctionMarkup = correction ? `<details class="rounded-lg border border-slate-200 bg-white p-3" data-sprint-correction="true">
        <summary class="cursor-pointer text-sm font-semibold text-slate-700">Correct accepted plan</summary>
        <div class="mt-3">${deliveryGenerationActionMarkup(
            correction,
            position,
            context.planningReviews ?? {},
            0,
            context,
        )}</div>
    </details>` : '';

    let executionMarkup = '';
    if (includeExecution && effectiveStatus === 'active') {
        const execution = sprintExecutionProjection(status, position, actions);
        if (execution.kind === 'error') {
            executionMarkup = '<p role="alert" class="mt-4 text-sm text-red-800">Current execution action projection is inconsistent. Task controls remain locked.</p>';
        } else if (execution.kind === 'absent') {
            const reviewAction = (Array.isArray(actions) ? actions : []).find(
                (a) => a?.request_kind === 'review_sprint' || a?.request_kind === 'close_sprint',
            );
            if (reviewAction) {
                executionMarkup = `
                    <div class="mt-4 rounded-xl border border-blue-200 bg-white p-4 shadow-xs space-y-3" data-sprint-review-transition="true">
                        <div class="flex items-center justify-between">
                            <div class="flex items-center gap-2.5">
                                <span class="grid size-7 shrink-0 place-items-center rounded bg-emerald-100 text-emerald-800 font-bold text-xs">✓</span>
                                <div>
                                    <h4 class="text-sm font-bold text-slate-900">All Sprint Tasks Verified</h4>
                                    <p class="text-xs text-slate-600">All paired implementation and test execution tasks are complete. Proceed to formal Sprint review.</p>
                                </div>
                            </div>
                            <button type="button" data-direct-action="${escapeWorkflowText(reviewAction.request_kind)}" ${deliveryActionBindingAttributes(reviewAction)} class="${BUTTON_PRIMARY}">
                                <span class="material-symbols-outlined" aria-hidden="true">rate_review</span>
                                <span>Proceed to Sprint Review</span>
                            </button>
                        </div>
                    </div>
                `;
            } else {
                executionMarkup = '<p class="mt-4 text-sm text-slate-600">No execution action is currently available.</p>';
            }
        } else {
            executionMarkup = `<div class="mt-4 space-y-2" data-sprint-execution-actions="true">
                <p class="text-sm font-semibold text-slate-800">${execution.items.length} current execution ${execution.items.length === 1 ? 'action' : 'actions'}</p>
                <ul class="space-y-2">${execution.items.map(({ task }) => `<li class="rounded-lg border border-sky-200 bg-sky-50 p-3"><p class="text-sm font-semibold text-sky-950">Task #${task.task_id}</p><p class="mt-1 text-sm text-slate-700">${escapeWorkflowText(task.description)}</p><p class="mt-1 text-xs text-slate-600">Status: ${escapeWorkflowText(task.status)}</p></li>`).join('')}</ul>
                <p class="text-xs text-slate-500">Task completion evidence is recorded through the existing Task workflow.</p>
            </div>`;
        }
    }
    return `<section class="rounded-lg border border-emerald-300 bg-emerald-50 p-5" data-sprint-status="${escapeWorkflowText(effectiveStatus)}">
        <p class="text-xs font-semibold uppercase tracking-wide text-emerald-800">${retryScope ? 'Current Sprint retry' : 'Current Sprint'}</p>
        <h3 class="mt-1 text-lg font-bold text-emerald-950">${escapeWorkflowText(heading)}</h3>
        ${effectiveStatus === 'retired' ? `<p class="mt-3 text-sm"><strong>Retired by ${escapeWorkflowText(status.retirement?.retired_by)}:</strong> ${escapeWorkflowText(status.retirement?.rationale)} The accepted evidence remains historical. This Sprint cannot start.</p>` : ''}
        <p class="mt-3 text-sm leading-6 text-slate-800"><strong>Goal:</strong> ${escapeWorkflowText(plan.goal)}</p>
        <dl class="mt-3 grid gap-2 text-sm sm:grid-cols-3">
            <div><dt class="font-semibold text-slate-600">Owner</dt><dd>${escapeWorkflowText(plan.owner.display_label)}</dd></div>
            <div><dt class="font-semibold text-slate-600">Scope</dt><dd>${plan.selected_stories.length} ${plan.selected_stories.length === 1 ? 'Story' : 'Stories'} · ${plan.total_points} points</dd></div>
            <div><dt class="font-semibold text-slate-600">Tasks</dt><dd>${plan.task_count}</dd></div>
        </dl>
        <div class="mt-4 flex flex-wrap items-start gap-3">${startMarkup}${retryMarkup}</div>
        ${sprintRetryProgressMarkup(status, plan)}
        ${executionMarkup}
        ${sprintAcceptedPlanEvidenceMarkup(plan)}
        ${sprintExecutionHistoryMarkup(context.sprintHistory, status)}
        ${correctionMarkup}
    </section>`;
}

function workspaceSprintContextMarkup(sprintState) {
    if (sprintState?.kind !== 'ready') return '<p class="text-xs text-slate-600">Sprint context unavailable.</p>';
    const status = sprintState.data;
    const sprint = status?.sprint;
    if (!positiveInteger(sprint?.sprint_id)) return '<p class="text-xs text-slate-600">Sprint context unavailable.</p>';
    const attempt = status?.current_retry?.ordinal ? `Attempt ${status.current_retry.ordinal}` : 'Original attempt';
    return `<section class="rounded border border-slate-200 bg-white px-3 py-2 text-xs text-slate-700" data-workspace-sprint-context="true"><strong>Sprint #${sprint.sprint_id}</strong> · ${escapeWorkflowText(status.effective_status || sprint.status || 'Unavailable')} · ${attempt}</section>`;
}

function workspaceSprintBoardNavigationMarkup(sprintState) {
    if (sprintState?.kind !== 'ready') return '';
    const status = sprintState.data;
    const effectiveStatus = status?.effective_status ?? status?.sprint?.status;
    if (effectiveStatus !== 'active') return '';
    return `<button type="button" data-stage-jump="Execution" class="${BUTTON_SECONDARY}">
        <span class="material-symbols-outlined" aria-hidden="true">view_kanban</span>
        <span>Inspect Sprint board</span>
    </button>`;
}

function sprintPlanRetirementBinding(position, actions) {
    const decisions = (Array.isArray(position?.decisions) ? position.decisions : []).filter((item) => (
        item.node_id === 'planning.sprint.retire'
        && item.request_kind === 'retire_sprint_plan' && item.category === 'available'
        && item.reason_code === 'STALE_SPRINT_PLAN_RETIREMENT_AVAILABLE'
        && item.instance_key == null && isSha256Fingerprint(item.decision_fingerprint)
    ));
    const routes = (Array.isArray(actions) ? actions : []).filter((item) => (
        item.node_id === 'planning.sprint.retire' && item.request_kind === 'retire_sprint_plan'
        && item.endpoint === 'sprint/retire' && item.transport === 'semantic'
        && item.instance_key == null && item.availability !== 'locked'
    ));
    if (decisions.length !== 1 || routes.length !== 1) return null;
    const decision = decisions[0];
    const reference = (kind) => {
        const refs = (Array.isArray(decision.fact_references) ? decision.fact_references : []).filter((item) => item.fact_type === kind);
        const ref = refs[0];
        return refs.length === 1 && /^[1-9][0-9]*$/.test(ref.fact_id)
            && Number.isSafeInteger(Number(ref.fact_id)) && isSha256Fingerprint(ref.fingerprint)
            ? ref : null;
    };
    const plan = reference('sprint_plan');
    const accepted = reference('sprint_plan_decision');
    const sprint = reference('sprint');
    if (!plan || !accepted || !sprint || accepted.fingerprint !== plan.fingerprint) return null;
    return { action: routes[0], fields: {
        sprint_plan_artifact_id: Number(plan.fact_id),
        sprint_plan_artifact_decision_id: Number(accepted.fact_id),
        sprint_id: Number(sprint.fact_id), plan_fingerprint: plan.fingerprint,
        expected_decision_fingerprint: decision.decision_fingerprint,
    } };
}

function sprintPlanRetirementMarkup(position, actions) {
    const binding = sprintPlanRetirementBinding(position, actions);
    if (!binding) return '';
    return `<section class="rounded-lg border border-amber-300 bg-amber-50 p-4" data-sprint-plan-retirement="true">
        <h3 class="font-semibold text-amber-950">Retire stale Sprint Plan</h3>
        <p class="mt-2 text-sm">Sprint #${binding.fields.sprint_id} has an accepted plan that is no longer current. Retirement preserves its accepted evidence and releases its planning locks.</p>
        <p class="mt-2 text-sm">Review dependencies explicitly, choose scope, and generate a new plan for human acceptance before starting a replacement Sprint.</p>
        <form class="mt-3 space-y-3" data-sprint-plan-retirement-form="true" data-retirement-binding="${escapeWorkflowText(JSON.stringify(binding.fields))}">
            <label class="block text-sm">Rationale<textarea name="rationale" required class="mt-1 w-full rounded border-slate-300"></textarea></label>
            <button type="submit" class="${BUTTON_SECONDARY}">Retire unstarted plan</button>
        </form>
    </section>`;
}

async function submitSprintPlanRetirement(form) {
    if (activeCockpitAction || activeDeliveryUnreconciled || form.dataset.submitting === 'true') return false;
    const binding = sprintPlanRetirementBinding(lifecycleState.position, lifecycleState.actions);
    let rendered;
    try { rendered = JSON.parse(form.dataset.retirementBinding); } catch (_error) { return false; }
    const rationale = form.querySelector('[name="rationale"]')?.value.trim() ?? '';
    if (!binding || lifecycleState.position?.project_id !== selectedProjectId
        || !Object.entries(binding.fields).every(([key, value]) => rendered[key] === value)) {
        setProjectError('The displayed retirement action changed. Reload before recovery.');
        return false;
    }
    if (!rationale) { setProjectError('Enter a rationale before retirement.'); return false; }
    if (!form.dataset.retirementToken || form.dataset.retirementRationale !== rationale) {
        form.dataset.retirementToken = crypto.randomUUID();
        form.dataset.retirementRationale = rationale;
    }
    const token = form.dataset.retirementToken;
    const button = form.querySelector('button[type="submit"]');
    const sequence = dashboardLoadSequence + 1;
    let completed = false;
    form.dataset.submitting = 'true';
    if (button) button.disabled = true;
    setCockpitActionBusy(true, 'retire_sprint_plan', { token, busyLabel: 'Retiring unstarted plan...' });
    try {
        await postAction(binding.action, { ...binding.fields, rationale, idempotency_key: token });
        completed = true;
        if (!await loadDashboard() && !isDashboardReconciled(sequence)) activeDeliveryUnreconciled = true;
        return true;
    } catch (error) {
        if (completed) activeDeliveryUnreconciled = true;
        setProjectError(error.message);
        return false;
    } finally {
        delete form.dataset.submitting;
        if (button) button.disabled = activeDeliveryUnreconciled;
        setCockpitActionBusy(false, 'retire_sprint_plan', { token });
    }
}

function workspaceScopedActionMarkup(action, label) {
    if (!action) return '';
    const locked = action.availability === 'locked';
    const reason = typeof action.reason_code === 'string' && action.reason_code.trim()
        ? `<p class="mt-2 text-xs text-slate-600">${escapeWorkflowText(action.reason_code)}</p>` : '';
    if (action.request_kind === 'close_story' || action.request_kind === 'record_post_sprint_triage') {
        return workspaceScopedActionFormMarkup(action, label, locked, reason);
    }
    return `<div class="mt-3" data-workspace-scoped-action="${escapeWorkflowText(action.request_kind)}">
        <button type="button" data-direct-action="${escapeWorkflowText(action.request_kind)}" ${deliveryActionBindingAttributes(action)}${locked ? ' disabled aria-disabled="true"' : ''} class="${BUTTON_PRIMARY}">${escapeWorkflowText(label)}</button>${reason}
    </div>`;
}

function workspaceScopedActionFormMarkup(action, label, locked, reason) {
    const requestKind = action.request_kind;
    const disclosureKey = `${requestKind}:${action.instance_key ?? ''}`;
    const fieldId = (name) => `workspace-${requestKind}-${encodeURIComponent(String(action.instance_key ?? ''))}-${name}`;
    const disabled = locked ? ' disabled aria-disabled="true"' : '';
    const fields = requestKind === 'close_story'
        ? `<label>Resolution<select required id="${fieldId('resolution')}" name="resolution"${disabled} class="mt-1 w-full rounded border-slate-300"><option value="" selected disabled>Select resolution</option><option value="Completed">Completed</option><option value="Completed with AC changes">Completed with acceptance criteria changes</option><option value="Partial">Partial</option><option value="Won't Do">Won't Do</option></select></label><label>Delivered<textarea required id="${fieldId('delivered')}" name="delivered"${disabled} class="mt-1 w-full rounded border-slate-300"></textarea></label><label>Evidence<textarea required id="${fieldId('evidence')}" name="evidence"${disabled} class="mt-1 w-full rounded border-slate-300"></textarea></label><label>Known gaps<textarea required id="${fieldId('known-gaps')}" name="known_gaps"${disabled} class="mt-1 w-full rounded border-slate-300"></textarea></label>`
        : `<label>Impact<select required id="${fieldId('impact')}" name="impact"${disabled} class="mt-1 w-full rounded border-slate-300"><option value="" selected disabled>Select impact</option><option value="none">No downstream impact</option><option value="backlog">Backlog update</option><option value="specification">Specification update</option></select></label><label>Learning or decision summary<textarea required id="${fieldId('summary')}" name="summary"${disabled} class="mt-1 w-full rounded border-slate-300"></textarea></label>`;
    const submitLabel = requestKind === 'close_story' ? 'Record Story closure' : 'Record Sprint triage';
    return `<details class="mt-3 rounded border border-teal-200 bg-teal-50 p-2" data-workspace-scoped-action-disclosure="${escapeWorkflowText(disclosureKey)}"><summary class="cursor-pointer text-xs font-semibold text-teal-900">${escapeWorkflowText(label)}</summary><form class="mt-2 grid gap-2 text-xs" data-workspace-scoped-action-form="${escapeWorkflowText(requestKind)}" data-direct-action="${escapeWorkflowText(requestKind)}" ${deliveryActionBindingAttributes(action)}>${fields}<button type="submit"${disabled} class="justify-self-start rounded bg-teal-700 px-2 py-1 font-semibold text-white">${submitLabel}</button><p data-workspace-scoped-action-status="true" hidden></p></form>${reason}</details>`;
}

function workspaceScopedActionFields(form) {
    const requestKind = form?.dataset?.workspaceScopedActionForm;
    const value = (name) => String(form?.elements?.[name]?.value ?? '').trim();
    if (requestKind === 'close_story') {
        const fields = {
            resolution: value('resolution'),
            delivered: value('delivered'),
            evidence: value('evidence'),
            known_gaps: value('known_gaps'),
        };
        return Object.values(fields).every(Boolean) && STORY_RESOLUTION_VALUES.has(fields.resolution)
            ? fields
            : null;
    }
    if (requestKind === 'record_post_sprint_triage') {
        const impact = value('impact');
        const summary = value('summary');
        return ['none', 'backlog', 'specification'].includes(impact) && summary
            ? { impact, canonical_payload: { summary } }
            : null;
    }
    return null;
}

function workspaceCloseStoriesMarkup(sprintState, actions) {
    if (sprintState?.kind !== 'ready') return '<p class="text-sm text-slate-600">Selected Sprint Story closure is unavailable.</p>';
    const status = sprintState.data;
    const stories = Array.isArray(status?.stories) ? status.stories : [];
    const completions = Array.isArray(status?.story_completions) ? status.story_completions : [];
    const completed = new Set(completions.map((item) => item?.story_id).filter(positiveInteger));
    const closeActions = (Array.isArray(actions) ? actions : []).filter((action) => action?.request_kind === 'close_story');
    return `<section class="rounded-lg border border-slate-200 bg-white p-4" data-workspace-close-stories="true"><p class="text-xs font-semibold uppercase tracking-wide text-slate-500">Close Stories</p><h3 class="mt-1 text-base font-semibold text-slate-900">Durable Story completion</h3><ul class="mt-3 space-y-2 text-sm text-slate-700">${stories.length ? stories.map((story) => `<li class="rounded border border-slate-200 bg-slate-50 p-2">Story #${escapeWorkflowText(story.story_id)} · Formal status: ${escapeWorkflowText(story.status || 'Unavailable')} · Completion evidence: ${completed.has(story.story_id) ? 'recorded' : 'Unavailable'}</li>`).join('') : '<li>No retained Story rows are available.</li>'}</ul>${closeActions.map((action) => workspaceScopedActionMarkup(action, `Close Story · ${action.instance_key || 'instance unavailable'}`)).join('')}</section>`;
}

function workspaceReviewClosureMarkup(sprintState, actions) {
    if (sprintState?.kind !== 'ready') return '<p class="text-sm text-slate-600">Selected Sprint review and closure are unavailable.</p>';
    const status = sprintState.data;
    const review = reviewObject(status?.review);
    const closure = reviewObject(status?.closure);
    const transitions = (Array.isArray(actions) ? actions : []).filter((action) => ['review_sprint', 'close_sprint'].includes(action?.request_kind));
    const fact = (label, value) => `<div class="rounded border border-slate-200 bg-slate-50 p-2"><strong>${label}:</strong> ${value ? humanValueMarkup(value) : 'Unavailable'}</div>`;
    return `<section class="rounded-lg border border-slate-200 bg-white p-4 space-y-3" data-workspace-review-close="true"><p class="text-xs font-semibold uppercase tracking-wide text-slate-500">Review and close Sprint</p>${fact('Review', review)}${fact('Closure', closure)}${transitions.map((action) => workspaceScopedActionMarkup(action, action.request_kind === 'review_sprint' ? 'Review Sprint' : 'Close Sprint')).join('')}</section>`;
}

function workspaceTriageMarkup(sprintState, history, actions) {
    if (sprintState?.kind !== 'ready') return '<p class="text-sm text-slate-600">Selected Sprint triage is unavailable.</p>';
    const status = sprintState.data;
    const sprintId = status?.sprint?.sprint_id;
    const retryId = status?.current_retry?.retry_attempt_id ?? null;
    const attempts = history?.project_id === status?.project_id && Array.isArray(history?.execution_attempts)
        ? history.execution_attempts.filter((attempt) => attempt?.sprint_id === sprintId && (attempt?.retry_attempt_id ?? null) === retryId) : [];
    const attempt = attempts.length === 1 ? attempts[0] : null;
    const triage = Array.isArray(attempt?.triage) ? attempt.triage : null;
    const triageAction = (Array.isArray(actions) ? actions : []).find((action) => action?.request_kind === 'record_post_sprint_triage');
    return `<section class="rounded-lg border border-slate-200 bg-white p-4" data-workspace-triage="true"><p class="text-xs font-semibold uppercase tracking-wide text-slate-500">Learn and triage</p><p class="mt-1 text-sm text-slate-700">${attempt ? `Attempt ${escapeWorkflowText(attempt.ordinal)} · ${escapeWorkflowText(attempt.status)}` : 'Retained execution attempt is unavailable for the selected scope.'}</p>${triage ? `<div class="mt-3 text-sm text-slate-700">${triage.length ? triage.map((entry) => `<div class="mt-2 rounded border border-slate-200 bg-slate-50 p-2">${humanValueMarkup(entry)}</div>`).join('') : 'No retained triage entries.'}</div>` : '<p class="mt-3 text-sm text-slate-600">Triage evidence unavailable.</p>'}${workspaceScopedActionMarkup(triageAction, 'Record Sprint triage')}</section>`;
}

function storyDeliveryLockMarkup(position) {
    const decisions = Array.isArray(position?.decisions) ? position.decisions : [];
    const blocked = decisions.filter((decision) => (
        decision.node_id === 'planning.story.generate'
        && decision.category === 'blocked'
        && decision.reason_code === 'STORY_REPLACEMENT_DELIVERED'
    ));
    const message = blocked[0]?.blockers?.find((blocker) => blocker.code === blocked[0].reason_code)?.message;
    const items = blocked.map((decision) => decision.instance_key?.replace(/^backlog_item:/, '')).filter(Boolean);
    return message && items.length
        ? `<p class="rounded-lg border border-slate-200 bg-slate-50 p-4 text-sm text-slate-700"><strong>${escapeWorkflowText(items.join(', '))}</strong> ${escapeWorkflowText(message)}</p>`
        : '';
}

function deliveryPanelMarkup(position, reviews = {}, actions = [], context = {}) {
    const storyItems = Array.isArray(reviews.stories?.items) ? reviews.stories.items : [];
    const backlogState = { position, planningReviews: reviews, actions };
    const backlogContinuation = backlogFeedbackContinuationProjection(backlogState);
    const backlogCorrection = backlogCorrectionActionBinding(backlogState, backlogContinuation);
    const backlog = reviewObject(reviews?.backlog);
    const hasContinuation = backlog !== null
        && Object.prototype.hasOwnProperty.call(backlog, 'continuation');
    const hasTopLevelReview = Boolean(backlog)
        && ('binding' in backlog || 'review' in backlog);
    const exactBacklogAbsence = backlog !== null && Object.keys(backlog).length === 0;
    const validPendingBacklogReview = !hasContinuation && backlogPendingReviewIsValid(backlog);
    const validContinuation = hasContinuation
        && !hasTopLevelReview
        && backlogContinuation.kind === 'display';
    const invalidBacklogReview = !exactBacklogAbsence
        && !validPendingBacklogReview
        && !validContinuation;
    const backlogCard = invalidBacklogReview
        ? backlogProjectionErrorMarkup()
        : (hasContinuation
            ? backlogFeedbackContinuationMarkup(backlogContinuation, backlogCorrection)
            : planningReviewCardMarkup('Backlog review', reviews.backlog, 'backlog'));
    const roadmapCard = planningReviewCardMarkup('Roadmap review', reviews.roadmap, 'roadmap');
    const acceptedRoadmapCard = acceptedRoadmapCardMarkup(context?.acceptedRoadmap);
    const storyReviewCards = storyItems.map((item, index) => {
        const pbiId = item?.binding?.instance_key?.startsWith('backlog_item:')
            ? item.binding.instance_key.slice('backlog_item:'.length)
            : (item?.binding?.instance_key || null);
        const cardTitle = pbiId ? `Story review for ${pbiId}` : `Story review ${index + 1}`;
        return planningReviewCardMarkup(cardTitle, item, 'story', index);
    }).filter(Boolean);
    const sprintPlanCard = planningReviewCardMarkup('Sprint plan review', reviews.sprintPlan, 'sprint', 0);
    const allReviewCards = [backlogCard, roadmapCard, ...storyReviewCards, sprintPlanCard].filter(Boolean);

    const stories = Array.isArray(context?.storyDependencies?.stories)
        ? context.storyDependencies.stories
        : (Array.isArray(lifecycleState?.storyDependencies?.stories)
            ? lifecycleState.storyDependencies.stories
            : []);
    const dependencies = context?.storyDependencies ?? lifecycleState?.storyDependencies ?? {};
    const candidates = Array.isArray(context?.sprintCandidates?.items)
        ? context.sprintCandidates.items
        : (Array.isArray(lifecycleState?.sprintCandidates?.items)
            ? lifecycleState.sprintCandidates.items
            : null);

    const dependencyAction = (Array.isArray(actions) ? actions : []).find(
        (action) => action?.request_kind === 'apply_story_dependencies',
    );

    const readinessSection = storyReadinessMarkup(stories, context);
    const storyDeliveryLockSection = storyDeliveryLockMarkup(position);
    const dependencySection = storyDependencyReviewMarkup(dependencyAction, stories, dependencies);
    const candidateSection = sprintCandidatePoolMarkup(candidates);
    const sprintSection = sprintStatusMarkup(
        context?.sprintStatus,
        position,
        actions,
        context,
    );
    const workspaceSprintSection = sprintStatusMarkup(
        context?.sprintStatus,
        position,
        actions,
        context,
        { includeExecution: false },
    );
    const sprintBoardNavigation = workspaceSprintBoardNavigationMarkup(context?.sprintStatus);
    const taskBoard = workspaceTaskBoardMarkup(context?.sprintStatus, position, actions);

    const availableDeliveryActions = (Array.isArray(actions) ? actions : []).filter((action) => (
        Boolean(DELIVERY_ACTION_CONFIG[action?.request_kind])
        && !((hasContinuation || invalidBacklogReview) && action?.request_kind === 'record_backlog_draft')
        && !(
            typeof context?.sprintStatus?.kind === 'string'
            && context.sprintStatus.kind !== 'absent'
            && context.sprintStatus?.data?.effective_status !== 'retired'
            && action?.request_kind === 'record_sprint_plan'
        )
    ));
    const actionMarkup = availableDeliveryActions.map((action, index) =>
        deliveryGenerationActionMarkup(action, position, reviews, index, context),
    );
    const stageId = workspaceView?.stageId ?? null;
    const actionFor = (requestKind) => actionMarkup.filter((_markup, index) => (
        availableDeliveryActions[index].request_kind === requestKind
    ));
    const stageSections = {
        5: [backlogCard, ...actionFor('record_backlog_draft')],
        6: [acceptedRoadmapCard, roadmapCard, ...actionFor('record_roadmap_draft')],
        7: [...storyReviewCards, readinessSection, storyDeliveryLockSection, dependencySection, candidateSection, ...actionFor('record_story_draft')],
        8: [sprintPlanRetirementMarkup(position, actions), sprintPlanCard, candidateSection, workspaceSprintSection, sprintBoardNavigation, ...actionFor('record_sprint_plan')],
        9: [taskBoard, workspaceSprintContextMarkup(context?.sprintStatus)],
        10: [workspaceCloseStoriesMarkup(context?.sprintStatus, actions)],
        11: [workspaceReviewClosureMarkup(context?.sprintStatus, actions)],
        12: [workspaceTriageMarkup(context?.sprintStatus, context.sprintHistory, actions)],
        13: [candidateSection, sprintExecutionHistoryMarkup(context.sprintHistory, context?.sprintStatus?.data), workspaceSprintSection],
    };
    const sections = (stageId && stageSections[stageId]
        ? stageSections[stageId]
        : [
            sprintPlanRetirementMarkup(position, actions),
            sprintSection,
            `<div class="grid gap-4">${[acceptedRoadmapCard, ...allReviewCards].filter(Boolean).join('')}</div>`,
            readinessSection,
            storyDeliveryLockSection,
            dependencySection,
            candidateSection,
            actionMarkup.length ? actionMarkup.join('') : '',
        ]).filter(Boolean);

    if (sections.length) {
        return `<div class="space-y-4">
            ${sections.join('')}
        </div>`;
    }

    const decisions = Array.isArray(position?.decisions) ? position.decisions : [];
    const deliveryDecision = decisions.find((decision) => {
        const stage = decisionStage(decision);
        return ['Backlog', 'Roadmap', 'Stories', 'Sprint', 'Execution', 'Review'].includes(stage);
    });
    if (!deliveryDecision) {
        return '<p class="text-sm text-slate-600">Delivery begins after the Specification is accepted.</p>';
    }
    return `<p class="text-sm leading-6 text-slate-700"><strong>${escapeWorkflowText(decisionStage(deliveryDecision))}:</strong> ${escapeWorkflowText(stageReason(deliveryDecision))}</p>`;
}

function setText(id, value) {
    const element = document.getElementById(id);
    if (element) element.textContent = value;
}

function setMarkup(id, markup) {
    const element = document.getElementById(id);
    if (element) element.innerHTML = markup;
}

function setProjectError(message) {
    const error = document.getElementById('project-error');
    if (!error) return;
    error.textContent = message;
    error.classList.toggle('hidden', !message);
}

function setInterviewStatus(scope, message) {
    const status = document.getElementById(`${scope}-response-status`);
    if (!status) return;
    status.textContent = message;
    status.hidden = !message;
}

let selectedStageTab = null;
let workspaceView = null;
let workspaceTaskController = null;
let workspaceSprintStatus = null;
let workspaceTaskInventory = null;
let workspaceReadGeneration = 0;
let workspaceRenderScope = null;
let workspaceRenderedRepositoryPath = null;
let workspaceFocusedStageId = null;
let workspaceTaskFocusIntent = null;
let workspaceInventoryConfirmedAt = null;
const workspaceRenderMemory = new Map();

function workspaceStageLabel(stageId) {
    if (typeof AgileForgeWorkspace === 'undefined') return null;
    return AgileForgeWorkspace.stages().find((stage) => stage.id === stageId)?.label ?? null;
}

function workspaceStageForLegacy(stage) {
    return ({
        'Vision': 2,
        'Product Goal': 3,
        'Specification': 4,
        'Backlog': 5,
        'Roadmap': 6,
        'Stories': 7,
        'Sprint': 8,
        'Execution': 9,
        'Review': 11,
        'Repository': 1,
    })[stage] ?? null;
}

function workspaceRenderKey() {
    return [selectedProjectId, workspaceView?.stageId ?? '', workspaceView?.sprintId ?? '', workspaceView?.taskId ?? '', workspaceView?.scopeKey ?? ''].join(':');
}

function persistWorkspaceHistory({ replace = false } = {}) {
    if (typeof window?.history?.pushState !== 'function' || !workspaceView) return;
    const state = { agileForgeWorkspace: { ...workspaceView } };
    if (replace) window.history.replaceState(state, '', window.location.href);
    else window.history.pushState(state, '', window.location.href);
}

function workspaceFocusTaskId(element) {
    const bound = element?.closest?.('[data-workspace-task-id]');
    const boundTaskId = Number.parseInt(bound?.dataset?.workspaceTaskId ?? '', 10);
    if (positiveInteger(boundTaskId)) return boundTaskId;
    const match = String(element?.id ?? '').match(/^workspace-task-(?:row-|tab-)?(\d+)(?:-|$)/);
    const idTaskId = Number.parseInt(match?.[1] ?? '', 10);
    return positiveInteger(idTaskId) ? idTaskId : null;
}

function workspaceOwnsFocus(element) {
    const taskId = workspaceFocusTaskId(element);
    return taskId === null || taskId === workspaceView?.taskId;
}

function captureWorkspaceRenderState() {
    const workbench = document.getElementById('stage-workbench');
    if (!workbench || workspaceRenderScope !== workspaceRenderKey()) return;
    const fields = {};
    workbench.querySelectorAll('input, textarea, select').forEach((field) => {
        const key = workspaceRenderFieldKey(field);
        if (!key) return;
        fields[key] = field.type === 'checkbox' ? Boolean(field.checked) : field.value;
    });
    const disclosures = {};
    workbench.querySelectorAll('details[data-workspace-task-completion-disclosure], details[data-workspace-scoped-action-disclosure], details[data-workspace-roadmap-milestone-disclosure], details[data-specification-revision-registration]').forEach((detail) => {
        const key = workspaceRenderDisclosureKey(detail);
        if (key) disclosures[key] = detail.open;
    });
    const active = document.activeElement;
    const activeKey = active && workbench.contains(active) && workspaceOwnsFocus(active)
        ? active.id : null;
    workspaceRenderMemory.set(workspaceRenderScope, { fields, disclosures, activeKey, scrollTop: workbench.scrollTop, sourceWorktreePath: workspaceRenderedRepositoryPath });
}

function restoreWorkspaceRenderState() {
    const workbench = document.getElementById('stage-workbench');
    const memory = workspaceRenderMemory.get(workspaceRenderKey());
    if (!workbench || !memory) return;
    const sourceWorktreeChanged = memory.sourceWorktreePath !== (lifecycleState.repository?.repository?.worktree_path ?? null);
    workbench.querySelectorAll('input, textarea, select').forEach((field) => {
        const key = workspaceRenderFieldKey(field);
        if (!key || !(key in memory.fields)) return;
        if (sourceWorktreeChanged && field.closest?.('[data-specification-source-form="true"]')) {
            field.value = '';
            return;
        }
        if (field.type === 'checkbox') field.checked = Boolean(memory.fields[key]);
        else field.value = memory.fields[key];
    });
    workbench.querySelectorAll('details[data-workspace-task-completion-disclosure], details[data-workspace-scoped-action-disclosure], details[data-workspace-roadmap-milestone-disclosure], details[data-specification-revision-registration]').forEach((detail) => {
        const key = workspaceRenderDisclosureKey(detail);
        if (Object.prototype.hasOwnProperty.call(memory.disclosures ?? {}, key)) detail.open = memory.disclosures[key];
    });
    workbench.scrollTop = memory.scrollTop;
    if (sourceWorktreeChanged) {
        const form = workbench.querySelector('[data-specification-source-form="true"]');
        if (form) setSpecificationSourceRegistrationStatus(form, 'The repository worktree changed. Select and check the source package for this worktree again.', true);
    }
    const active = document.activeElement;
    const focusIsAvailable = !active || active === document.body || workbench.contains(active);
    if (memory.activeKey && focusIsAvailable) {
        const focused = document.getElementById(memory.activeKey);
        if (focused && workbench.contains(focused) && workspaceOwnsFocus(focused)) focused.focus?.();
    }
}

function workspaceRenderFieldKey(field) {
    const key = field?.id || field?.name;
    if (!key) return null;
    const form = field.closest?.('[data-workspace-scoped-action-form]');
    const actionKey = form?.dataset?.workspaceScopedActionForm;
    const instanceKey = form?.dataset?.deliveryActionInstance;
    return actionKey && instanceKey !== undefined ? `${actionKey}:${instanceKey}:${key}` : key;
}

function workspaceRenderDisclosureKey(detail) {
    return detail?.dataset?.workspaceTaskCompletionDisclosure
        ?? detail?.dataset?.workspaceScopedActionDisclosure
        ?? detail?.dataset?.workspaceRoadmapMilestoneDisclosure
        ?? (detail?.dataset?.specificationRevisionRegistration === 'true' ? 'specification-revision-registration' : null)
        ?? null;
}

function restoreWorkspaceTaskFocusIntent() {
    const taskId = workspaceTaskFocusIntent;
    workspaceTaskFocusIntent = null;
    if (!positiveInteger(taskId) || workspaceView?.taskId !== taskId) return;
    document.getElementById(`workspace-task-row-${taskId}`)?.focus?.();
}

function selectWorkspaceStage(stageId, { pushHistory = false, scroll = false } = {}) {
    if (typeof AgileForgeWorkspace === 'undefined') return;
    if (!Number.isInteger(stageId) || !workspaceStageLabel(stageId)) return;
    captureWorkspaceRenderState();
    const activeStage = Number(document.activeElement?.dataset?.workspaceStage);
    workspaceFocusedStageId = Number.isInteger(activeStage) ? activeStage : null;
    workspaceView = { ...(workspaceView ?? AgileForgeWorkspace.createView()), stageId };
    if (pushHistory) persistWorkspaceHistory();
    renderDashboard();
    if (scroll) updateStageView(true);
}

function ensureWorkspaceView() {
    if (typeof AgileForgeWorkspace === 'undefined') return;
    if (workspaceView !== null) return;
    const position = lifecycleState?.position;
    if (!Array.isArray(position?.decisions)) return;
    const stageId = AgileForgeWorkspace.initialStageId(position, lifecycleState);
    workspaceView = { ...AgileForgeWorkspace.createView(), stageId };
}

function renderWorkspaceMap() {
    if (typeof AgileForgeWorkspace === 'undefined') return;
    const host = document.getElementById('workspace-map-host');
    if (!host) return;
    ensureWorkspaceView();
    const display = currentLifecycleDisplay();
    AgileForgeWorkspace.mount(host, {
        position: lifecycleState.position,
        context: lifecycleState,
        displayProgress: { currentStageIds: display.currentStageIds, primaryStageId: display.primaryStageId },
        displayReadKind: lifecycleDisplayRead.kind,
        view: workspaceView,
        lastConfirmedAt: lastDashboardConfirmedAt,
        onStageSelect: (stageId) => selectWorkspaceStage(stageId, { pushHistory: true, scroll: false }),
        onReturnToCurrent: (stageId) => selectWorkspaceStage(stageId, { pushHistory: true, scroll: true }),
    });
    const focusStage = workspaceFocusedStageId;
    workspaceFocusedStageId = null;
    if (Number.isInteger(focusStage)) document.getElementById(`workspace-stage-${focusStage}`)?.focus?.();
}

function workspacePlannedChecksMarkup(task, completion) {
    let metadata = task?.metadata_json;
    if (typeof metadata === 'string') {
        try { metadata = JSON.parse(metadata); } catch (_error) { metadata = null; }
    }
    const planned = Array.isArray(metadata?.checklist_items) ? metadata.checklist_items.filter((item) => (
        typeof item === 'string' && item.trim()
    )) : [];
    const results = completion && typeof completion.checklist_result === 'object'
        ? completion.checklist_result : {};
    return planned.length
        ? `<section class="mt-3"><p class="text-xs font-semibold uppercase tracking-wide text-slate-500">Planned checks</p><ul class="mt-1 list-disc pl-4 text-xs text-slate-700">${planned.map((item) => {
            const result = results[item];
            return `<li>${escapeWorkflowText(item)}${result ? ` <span class="text-slate-600">(${escapeWorkflowText(result)})</span>` : ' <span class="text-slate-500">(pending result)</span>'}</li>`;
        }).join('')}</ul></section>`
        : '<p class="mt-2 text-xs text-slate-600">No planned checklist is retained for this Task.</p>';
}

function workspaceTaskRepositoryMarkup(completion) {
    const evidence = completion?.repository_evidence;
    const messages = Array.isArray(completion?.repository_warning_messages)
        ? completion.repository_warning_messages : [];
    const warnings = messages.length
        ? `<ul class="mt-2 list-disc pl-4 text-xs text-amber-800">${messages.map((message) => `<li>${escapeWorkflowText(message)}</li>`).join('')}</ul>`
        : '';
    const acknowledged = evidence?.uncommitted_acknowledged === true ? 'Yes' : 'No';
    let observation;
    if (evidence?.state === 'captured') {
        const paths = Array.isArray(evidence.dirty_paths) ? evidence.dirty_paths.slice(0, 50) : [];
        const branch = evidence.detached_head === true ? 'Detached HEAD' : evidence.branch_name;
        observation = `<dl class="mt-1 grid gap-1 text-xs text-slate-600"><div>HEAD: ${escapeWorkflowText(evidence.head_sha)}</div><div>Branch: ${escapeWorkflowText(branch)}</div><div>Worktree: ${escapeWorkflowText(evidence.worktree_path)}</div><div>Bound checkout match: ${evidence.probed_path_matches_binding === true ? 'Yes' : 'No'}</div><div>Dirty: ${evidence.dirty === true ? 'Yes' : 'No'}</div><div>Dirty path count: ${escapeWorkflowText(evidence.dirty_path_count)}</div><div>Dirty paths truncated: ${evidence.dirty_paths_truncated === true ? 'Yes' : 'No'}</div><div>Acknowledgement: ${acknowledged}</div></dl>${paths.length
            ? `<p class="mt-2 text-xs text-slate-600">Showing ${paths.length} of ${escapeWorkflowText(evidence.dirty_path_count)} dirty paths.</p><ul class="mt-1 list-disc break-all pl-4 text-xs text-slate-700">${paths.map((path) => `<li>${escapeWorkflowText(path)}</li>`).join('')}</ul>`
            : ''}`;
    } else if (evidence?.state === 'unavailable') {
        observation = `<p class="mt-1 text-xs text-amber-800">Repository unavailable</p><dl class="mt-1 grid gap-1 text-xs text-slate-600"><div>Worktree: ${escapeWorkflowText(evidence.worktree_path)}</div><div>Bound checkout match: ${evidence.probed_path_matches_binding === true ? 'Yes' : 'No'}</div><div>Acknowledgement: ${acknowledged}</div></dl><p class="mt-2 text-xs text-slate-700">${escapeWorkflowText(evidence.error_summary)}</p>`;
    } else if (evidence?.state === 'not_bound') {
        observation = `<p class="mt-1 text-xs text-slate-600">Repository not bound</p><p class="mt-1 text-xs text-slate-600">Acknowledgement: ${acknowledged}</p>`;
    } else {
        observation = '<p class="mt-1 text-xs text-slate-600">Revision not recorded</p>';
    }
    return `<section class="mt-3 break-words"><p class="text-xs font-semibold uppercase tracking-wide text-slate-500">Repository at completion</p>${observation}${warnings}</section>`;
}

function workspaceTaskDetailMarkup(snapshot) {
    if (!snapshot || snapshot.kind === 'idle' || !snapshot.selection?.taskId) {
        return '<p class="text-sm text-slate-600">Select a Task to inspect its persisted details, checks, and retained activity.</p>';
    }
    if (snapshot.kind === 'loading' && !snapshot.data) return '<p class="text-sm text-slate-600">Loading selected Task…</p>';
    if (snapshot.kind === 'unavailable') return `<p class="text-sm text-amber-800">Task #${snapshot.selection.taskId} is unavailable in the retained Sprint scope. Select another Task.</p>`;
    if (snapshot.kind === 'error') return `<p class="text-sm text-red-800">${escapeWorkflowText(snapshot.error || 'Task detail could not be loaded.')}</p>`;
    const task = snapshot.data?.task;
    if (!task) return '<p class="text-sm text-slate-600">No confirmed Task detail is available.</p>';
    const completion = snapshot.data?.completion;
    const activity = Array.isArray(snapshot.data?.execution?.items) ? snapshot.data.execution.items : [];
    const tab = workspaceView?.tab ?? 'details';
    const taskId = task.task_id;
    const details = `<p class="workspace-task-description mt-1 text-sm text-slate-900">${escapeWorkflowText(task.description || 'No description recorded.')}</p><dl class="mt-2 grid gap-1 text-xs text-slate-600"><div>Formal status: ${escapeWorkflowText(task.status || 'Unavailable')}</div><div>Dependency condition: ${task.dependencies_satisfied === true ? 'satisfied' : (task.dependencies_satisfied === false ? 'not satisfied' : 'Unavailable')}</div><div>Effective Sprint status: ${escapeWorkflowText(snapshot.data?.effective_status || 'Unavailable')}</div><div>Scope: ${escapeWorkflowText(snapshot.data?.current_retry?.sprint_instance_key || `sprint:${task.sprint_id || snapshot.selection?.sprintId || 'Unavailable'}`)}</div></dl>`;
    const checks = `${workspacePlannedChecksMarkup(task, completion)}${completion
        ? `<section class="mt-3"><p class="text-xs font-semibold uppercase tracking-wide text-slate-500">Persisted completion result</p><p class="mt-1 text-xs text-slate-600">Acceptance: ${escapeWorkflowText(completion.acceptance_result || 'Unavailable')}</p><div class="mt-2 text-xs text-slate-700">${humanValueMarkup(completion.checklist_result || {})}</div></section>${workspaceTaskRepositoryMarkup(completion)}`
        : '<p class="mt-3 text-xs text-slate-600">No persisted completion result.</p>'}`;
    const activityMarkup = activity.length
        ? `<ul class="mt-2 space-y-2 text-xs text-slate-700">${activity.map((item) => `<li class="border-t border-slate-200 pt-2"><strong>${escapeWorkflowText(item.changed_at || 'Undated')}</strong> · ${escapeWorkflowText(item.old_status || 'Unknown')} → ${escapeWorkflowText(item.new_status || 'Unknown')}<br>${escapeWorkflowText(item.outcome_summary || 'No outcome summary recorded.')}</li>`).join('')}</ul><p class="mt-3 text-xs text-slate-600">External activity is unavailable; these are retained Task status records only.</p>`
        : '<p class="mt-2 text-xs text-slate-600">Unavailable (no retained execution records). External activity is unavailable.</p>';
    const content = tab === 'checks' ? checks : (tab === 'activity' ? activityMarkup : details);
    return `<section class="rounded-md border border-slate-200 bg-slate-50 p-3" data-workspace-task-detail="${taskId}">
        <p class="text-xs font-semibold uppercase tracking-wide text-slate-500">Selected Task #${taskId}</p>
        <div class="mt-2 flex gap-3 border-b border-slate-200 text-xs" role="tablist" aria-label="Selected Task inspector"><button id="workspace-task-tab-${taskId}-details" class="workspace-tab" type="button" role="tab" data-workspace-task-tab="details" aria-selected="${tab === 'details'}" aria-controls="workspace-task-panel-${taskId}">Details</button><button id="workspace-task-tab-${taskId}-checks" class="workspace-tab" type="button" role="tab" data-workspace-task-tab="checks" aria-selected="${tab === 'checks'}" aria-controls="workspace-task-panel-${taskId}">Checks</button><button id="workspace-task-tab-${taskId}-activity" class="workspace-tab" type="button" role="tab" data-workspace-task-tab="activity" aria-selected="${tab === 'activity'}" aria-controls="workspace-task-panel-${taskId}">Activity</button></div>
        <div id="workspace-task-panel-${taskId}" class="mt-2" role="tabpanel" aria-labelledby="workspace-task-tab-${taskId}-${tab}">${content}</div>
        ${snapshot.kind === 'loading' && snapshot.data ? '<p class="mt-2 text-xs text-slate-600">Refreshing selected Task…</p>' : ''}
        ${snapshot.kind === 'stale' ? `<p class="mt-2 text-xs text-amber-800">Manual refresh failed; showing last confirmed detail. ${escapeWorkflowText(snapshot.error || '')}</p>` : ''}
    </section>`;
}

function workspaceTaskCompletionForm(row) {
    if (!row?.action) return '';
    const taskId = row.task.task_id;
    return `<details class="mt-3 rounded border border-teal-200 bg-teal-50 p-2" data-workspace-task-completion-disclosure="${taskId}"><summary class="cursor-pointer text-xs font-semibold text-teal-900">Record completion for Task #${taskId}</summary><form class="mt-2 grid gap-2 text-xs" data-workspace-task-completion="true" data-workspace-task-id="${taskId}" data-workspace-action-node="${escapeWorkflowText(row.action.node_id)}" data-workspace-action-instance="${escapeWorkflowText(row.action.instance_key)}"><label>Outcome summary<textarea required id="workspace-task-${taskId}-outcome" name="outcome_summary" class="mt-1 w-full rounded border-slate-300"></textarea></label><label>Artifact references (one per line)<textarea required id="workspace-task-${taskId}-artifacts" name="artifact_refs" class="mt-1 w-full rounded border-slate-300"></textarea></label><label>Acceptance result<select required aria-label="Acceptance result" id="workspace-task-${taskId}-acceptance" name="acceptance_result" class="mt-1 w-full rounded border-slate-300"><option value="fully_met">Fully met</option><option value="partially_met">Partially met</option></select></label><label>Checklist evidence (criterion: result, one per line)<textarea required id="workspace-task-${taskId}-checklist" name="checklist_result" class="mt-1 w-full rounded border-slate-300"></textarea></label><label>Worktree path (optional)<input type="text" id="workspace-task-worktree-path" name="worktree_path" class="mt-1 w-full rounded border-slate-300"><span class="mt-1 block text-slate-600">Select the worktree inspected for this completion.</span></label><label class="flex items-start gap-2"><input type="checkbox" id="workspace-task-delivery-ack" name="uncommitted" class="mt-0.5 rounded border-slate-300"><span>I acknowledge uncommitted changes or unavailable repository evidence.</span></label><button type="submit" class="justify-self-start rounded bg-teal-700 px-2 py-1 font-semibold text-white">Record Task completion</button><p data-workspace-task-completion-status="true" hidden></p></form></details>`;
}

function currentWorkspaceTaskRows() {
    if (typeof AgileForgeWorkspace === 'undefined') return [];
    const data = workspaceTaskInventory?.kind === 'ready'
        ? workspaceTaskInventory.data
        : (workspaceSprintStatus?.kind === 'ready' ? workspaceSprintStatus.data : lifecycleState.sprintStatus?.data);
    return AgileForgeWorkspace.taskRows(data, lifecycleState.position, lifecycleState.actions);
}

function workspaceTaskInspectorMarkup(snapshot, rows = currentWorkspaceTaskRows()) {
    const selectedTaskId = workspaceView?.taskId ?? snapshot?.selection?.taskId;
    const sameSubject = snapshot?.selection?.taskId === selectedTaskId
        && snapshot?.selection?.sprintId === currentWorkspaceSprintId();
    const displayed = sameSubject ? snapshot : (selectedTaskId
        ? { kind: 'loading', selection: { taskId: selectedTaskId } } : snapshot);
    const selected = rows.find((row) => row.task.task_id === selectedTaskId);
    return `${workspaceTaskDetailMarkup(displayed)}${workspaceTaskCompletionForm(selected)}`;
}

function renderWorkspaceTaskDetail(snapshot) {
    captureWorkspaceRenderState();
    setMarkup('workspace-task-detail', workspaceTaskInspectorMarkup(snapshot));
    restoreWorkspaceRenderState();
    workspaceRenderScope = workspaceRenderKey();
    workspaceRenderedRepositoryPath = lifecycleState.repository?.repository?.worktree_path ?? null;
}

function workspaceTaskDescriptionPreview(description) {
    const normalized = String(description || 'No description recorded.').replace(/\s+/g, ' ').trim();
    if (normalized.length <= 180) return normalized;
    const boundary = normalized.lastIndexOf(' ', 180);
    return `${normalized.slice(0, boundary > 0 ? boundary : 180)}…`;
}

function workspaceTaskStatusMarkup(row) {
    const formalStatus = escapeWorkflowText(row.task.status || 'Unavailable');
    const formal = `<span class="workspace-task-status-badge" aria-label="Formal status: ${formalStatus}">${formalStatus}</span>`;
    if (row.task.status === 'Done') return formal;
    return `${formal}<span class="workspace-task-status-badge" aria-label="Availability: ${escapeWorkflowText(row.availability || 'Unavailable')}">${escapeWorkflowText(row.availability || 'Unavailable')}</span>`;
}

function workspaceTaskFreshnessMarkup(confirmedAt) {
    if (!confirmedAt) return '';
    const raw = String(confirmedAt);
    const parsed = new Date(raw);
    const label = Number.isNaN(parsed.getTime())
        ? raw
        : parsed.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    return ` · <time datetime="${escapeWorkflowText(raw)}" title="${escapeWorkflowText(raw)}">${escapeWorkflowText(label)}</time>`;
}

function workspaceTaskBoardMarkup(status, position, actions) {
    if (typeof AgileForgeWorkspace === 'undefined' || workspaceView?.stageId !== 9) return '';
    const data = workspaceTaskInventory?.kind === 'ready'
        ? workspaceTaskInventory.data
        : (status?.data ?? status ?? {});
    const rows = AgileForgeWorkspace.taskRows(data, position, actions);
    const counts = AgileForgeWorkspace.taskCounts(rows.map((row) => row.task));
    const detail = workspaceTaskController?.snapshot?.() ?? null;
    const filtered = rows.filter((row) => workspaceView?.filter !== 'open' || row.task.status !== 'Done');
    const selectedSprint = workspaceView?.sprintId ?? data?.sprint?.sprint_id;
    const sprintOptions = Array.isArray(lifecycleState.sprintHistory?.sprints) ? lifecycleState.sprintHistory.sprints : [];
    const selector = sprintOptions.length ? `<label class="text-xs text-slate-600">Sprint <select data-workspace-sprint-select="true">${sprintOptions.map((sprint) => `<option value="${sprint.sprint_id}"${sprint.sprint_id === selectedSprint ? ' selected' : ''}>Sprint #${sprint.sprint_id} · ${escapeWorkflowText(sprint.status || 'Unknown')}</option>`).join('')}</select></label>` : '';
    const inventoryMessage = workspaceTaskInventory?.kind === 'error' ? `<p class="text-xs text-amber-800">${escapeWorkflowText(workspaceTaskInventory.message)}</p>` : '';
    const confirmedInventory = workspaceTaskInventory?.kind === 'ready' || status?.kind === 'ready';
    const noSelectedSprint = status?.kind === 'absent' && !positiveInteger(selectedSprint);
    const inventorySummary = noSelectedSprint
        ? 'No Sprint selected or recorded'
        : (confirmedInventory
            ? `${counts.done}/${counts.total} Done · ${counts.remaining} remaining`
            : 'Task inventory not confirmed');
    const taskRows = filtered.length
        ? `<ul class="workspace-task-list" aria-label="Sprint Tasks">${filtered.map((row) => `<li class="workspace-task-row"><button id="workspace-task-row-${row.task.task_id}" type="button" class="workspace-task-select" data-workspace-task-select="true" data-workspace-task-id="${row.task.task_id}" aria-pressed="${workspaceView?.taskId === row.task.task_id ? 'true' : 'false'}"><span class="workspace-task-identity">Task #${row.task.task_id}</span><span class="workspace-task-preview">${escapeWorkflowText(workspaceTaskDescriptionPreview(row.task.description))}</span><span class="workspace-task-status">${workspaceTaskStatusMarkup(row)}</span></button></li>`).join('')}</ul>`
        : (rows.length
            ? '<p class="workspace-task-empty">No Tasks match this filter</p>'
            : (confirmedInventory ? '<p class="workspace-task-empty">0 Tasks</p>' : ''));
    const freshness = workspaceTaskFreshnessMarkup(workspaceInventoryConfirmedAt || lastDashboardConfirmedAt);
    return `<section class="space-y-3" data-workspace-task-board="true"><div class="workspace-task-toolbar"><p class="workspace-task-summary">${inventorySummary}</p>${selector}<div class="workspace-task-filters"><button type="button" data-workspace-task-filter="all" aria-pressed="${workspaceView?.filter !== 'open'}">All Tasks</button><button type="button" data-workspace-task-filter="open" aria-pressed="${workspaceView?.filter === 'open'}">Open Tasks</button></div><p class="workspace-task-freshness">Manual refresh required${freshness}</p></div>${inventoryMessage}<div class="workspace-task-board">${taskRows}</div><div id="workspace-task-detail">${workspaceTaskInspectorMarkup(detail, rows)}</div></section>`;
}

function currentWorkspaceSprintId() {
    return workspaceView?.sprintId
        ?? workspaceSprintStatus?.data?.sprint?.sprint_id
        ?? lifecycleState.sprintStatus?.data?.sprint?.sprint_id
        ?? null;
}

function workspaceScopeKeyForStatus(status) {
    const sprintId = status?.sprint?.sprint_id;
    if (!positiveInteger(sprintId)) return null;
    const retry = reviewObject(status?.current_retry);
    return positiveInteger(retry?.retry_attempt_id)
        ? `retry:${retry.retry_attempt_id}:sprint:${sprintId}`
        : `sprint:${sprintId}`;
}

function workspaceViewIsCurrentScope() {
    const current = lifecycleState.sprintStatus?.data;
    const selectedState = workspaceSelectedSprintState();
    const selected = selectedState?.kind === 'ready' ? selectedState.data : null;
    if (!positiveInteger(current?.sprint?.sprint_id) || selected?.sprint?.sprint_id !== current.sprint.sprint_id) return false;
    const currentRetry = current.current_retry?.retry_attempt_id ?? null;
    const selectedRetry = selected.current_retry?.retry_attempt_id ?? null;
    return currentRetry === selectedRetry;
}

function workspaceSelectedSprintState() {
    const current = lifecycleState.sprintStatus;
    const sprintId = workspaceView?.sprintId;
    if (!positiveInteger(sprintId)) return current;
    if (workspaceSprintStatus) {
        if (workspaceSprintStatus.kind !== 'ready') return workspaceSprintStatus;
        if (workspaceSprintStatus.data?.sprint?.sprint_id === sprintId) return workspaceSprintStatus;
    }
    return current?.data?.sprint?.sprint_id === sprintId
        ? current
        : { kind: 'loading', message: 'Loading the selected Sprint.' };
}

async function loadWorkspaceTaskInventory(sprintId, { render = true } = {}) {
    if (!positiveInteger(sprintId) || !positiveInteger(selectedProjectId)) return;
    const generation = ++workspaceReadGeneration;
    workspaceTaskInventory = { kind: 'loading', sprintId };
    try {
        const response = await requestJson(`/api/projects/${selectedProjectId}/sprints/${sprintId}/tasks`);
        const data = response?.data;
        if (generation !== workspaceReadGeneration) return;
        if (data?.project_id !== selectedProjectId || data?.sprint_id !== sprintId || !Array.isArray(data?.items)) {
            workspaceTaskInventory = { kind: 'error', sprintId, message: 'The Task inventory response did not match the selected Sprint.' };
        } else {
            workspaceTaskInventory = { kind: 'ready', sprintId, data: { ...data, tasks: data.items } };
            workspaceInventoryConfirmedAt = new Date().toISOString();
        }
    } catch (error) {
        if (generation !== workspaceReadGeneration) return;
        workspaceTaskInventory = { kind: 'error', sprintId, message: error.message || 'Task inventory could not be loaded.' };
    }
    if (render && workspaceView?.stageId === 9 && currentWorkspaceSprintId() === sprintId) renderDashboard();
}

async function refreshWorkspaceInventoryProjection() {
    const sprintId = currentWorkspaceSprintId();
    if (!positiveInteger(sprintId) || !positiveInteger(selectedProjectId)) return true;
    const projectId = selectedProjectId;
    const generation = ++workspaceReadGeneration;
    const matchesSelection = () => generation === workspaceReadGeneration
        && projectId === selectedProjectId && sprintId === currentWorkspaceSprintId();
    const readInventory = workspaceView?.stageId === 9 || Boolean(workspaceTaskInventory);
    const currentSprintId = lifecycleState.sprintStatus?.data?.sprint?.sprint_id;
    if (workspaceView?.sprintId && sprintId !== currentSprintId) {
        try {
            const response = await requestJson(`/api/projects/${selectedProjectId}/sprints/${sprintId}`);
            if (!matchesSelection()) return false;
            const data = response?.data;
            if (data?.project_id !== selectedProjectId || data?.sprint?.sprint_id !== sprintId) {
                throw new Error('The selected Sprint response did not match this Project and Sprint.');
            }
            workspaceSprintStatus = { kind: 'ready', data };
        } catch (error) {
            if (!matchesSelection()) return false;
            workspaceSprintStatus = { kind: 'error', message: error.message || 'Selected Sprint could not be refreshed.' };
        }
    } else if (workspaceView?.sprintId && sprintId === currentSprintId) {
        workspaceSprintStatus = lifecycleState.sprintStatus?.kind === 'ready'
            ? lifecycleState.sprintStatus
            : null;
    } else if (!workspaceView?.sprintId) {
        workspaceSprintStatus = null;
    }
    if (readInventory) await loadWorkspaceTaskInventory(sprintId, { render: false });
    return true;
}

async function selectWorkspaceSprint(sprintId, { pushHistory = true } = {}) {
    if (!positiveInteger(sprintId) || !positiveInteger(selectedProjectId)) return;
    const generation = ++workspaceReadGeneration;
    captureWorkspaceRenderState();
    workspaceView = { ...(workspaceView ?? AgileForgeWorkspace.createView()), sprintId, taskId: null, scopeKey: null };
    if (pushHistory) persistWorkspaceHistory();
    workspaceTaskInventory = null;
    try {
        const response = await requestJson(`/api/projects/${selectedProjectId}/sprints/${sprintId}`);
        if (generation !== workspaceReadGeneration) return;
        const data = response?.data;
        if (data?.project_id !== selectedProjectId || data?.sprint?.sprint_id !== sprintId) {
            throw new Error('The selected Sprint response did not match this Project and Sprint.');
        }
        workspaceSprintStatus = { kind: 'ready', data };
        await loadWorkspaceTaskInventory(sprintId);
    } catch (error) {
        if (generation !== workspaceReadGeneration) return;
        workspaceSprintStatus = { kind: 'error', message: error.message || 'Selected Sprint could not be loaded.' };
    }
    renderDashboard();
}

function selectWorkspaceTask(taskId, { pushHistory = true, focusRow = false, preserveStage = false } = {}) {
    const selectedState = workspaceSelectedSprintState();
    const status = selectedState?.kind === 'ready' ? selectedState.data : null;
    const sprintId = status?.sprint?.sprint_id;
    if (!positiveInteger(taskId) || !positiveInteger(sprintId) || typeof AgileForgeWorkspace === 'undefined') return;
    const scopeKey = workspaceScopeKeyForStatus(status);
    if (!scopeKey) return;
    captureWorkspaceRenderState();
    workspaceTaskFocusIntent = focusRow ? taskId : null;
    workspaceView = {
        ...(workspaceView ?? AgileForgeWorkspace.createView()),
        taskId, sprintId, scopeKey,
        stageId: preserveStage ? workspaceView?.stageId ?? 9 : 9,
    };
    if (pushHistory) persistWorkspaceHistory();
    renderDashboard();
    if (!workspaceTaskController) {
        workspaceTaskController = AgileForgeWorkspace.createController({
            requestJson,
            onChange: (snapshot) => renderWorkspaceTaskDetail(snapshot),
        });
    }
    workspaceTaskController.select({ projectId: selectedProjectId, sprintId, taskId, scopeKey })
        .catch((error) => setProjectError(error.message));
}

function workspaceTaskCompletionBinding(form) {
    if (!workspaceViewIsCurrentScope()) return null;
    const taskId = Number.parseInt(form?.dataset?.workspaceTaskId ?? '', 10);
    const rows = typeof AgileForgeWorkspace === 'undefined'
        ? []
        : AgileForgeWorkspace.taskRows(
            workspaceTaskInventory?.kind === 'ready'
                ? workspaceTaskInventory.data
                : (workspaceSprintStatus?.kind === 'ready'
                    ? workspaceSprintStatus.data
                    : lifecycleState.sprintStatus?.data),
            lifecycleState.position,
            lifecycleState.actions,
        );
    const row = rows.find((item) => item.task.task_id === taskId);
    const action = row?.action;
    const decision = (lifecycleState.position?.decisions ?? []).filter((item) => (
        item?.request_kind === 'complete_task'
        && item?.node_id === action?.node_id
        && item?.instance_key === action?.instance_key
        && item?.category === 'available'
        && typeof item?.decision_fingerprint === 'string'
        && item.decision_fingerprint.trim()
    ));
    if (decision.length !== 1 || !action
        || form.dataset.workspaceActionNode !== action.node_id
        || form.dataset.workspaceActionInstance !== action.instance_key) return null;
    return { taskId, action, decision: decision[0] };
}

function workspaceScopedActionBinding(button) {
    if (!workspaceViewIsCurrentScope()) return null;
    const requestKind = button?.dataset?.directAction;
    const action = captureDeliveryActionBinding(lifecycleState, button, requestKind);
    const decisions = (lifecycleState.position?.decisions ?? []).filter((decision) => (
        decision?.request_kind === requestKind
        && decision?.node_id === action?.node_id
        && decision?.instance_key === action?.instance_key
        && (decision?.category === 'available'
            || (requestKind === 'review_sprint' && decision?.category === 'waiting'))
        && typeof decision?.decision_fingerprint === 'string'
        && decision.decision_fingerprint.trim()
    ));
    return action && decisions.length === 1 && action.availability !== 'locked'
        ? { action, decision: decisions[0] } : null;
}

async function runWorkspaceScopedAction(button) {
    if (button.disabled || activeCockpitAction || activeDeliveryUnreconciled) return;
    const binding = workspaceScopedActionBinding(button);
    if (!binding) {
        setProjectError('This displayed Sprint action changed. Refresh and use the current graph action.');
        return;
    }
    const token = crypto.randomUUID();
    const requiredSequence = dashboardLoadSequence + 1;
    let mutationCompleted = false;
    button.disabled = true;
    button.setAttribute('aria-busy', 'true');
    setCockpitActionBusy(true, binding.action.request_kind, { token, busyLabel: 'Submitting current Sprint action...' });
    try {
        const fields = binding.action.instance_key === null || binding.action.instance_key === undefined
            ? {} : { instance_key: binding.action.instance_key };
        await postAction(binding.action, fields, {
            expectedDecision: binding.decision.decision_fingerprint,
            expectedInstance: binding.action.instance_key,
        });
        mutationCompleted = true;
        const refreshed = await loadDashboard();
        if (!refreshed || !isDashboardReconciled(requiredSequence)) {
            activeDeliveryUnreconciled = true;
            throw new Error('The Sprint action was accepted, but the dashboard could not confirm the current projection. Controls remain locked.');
        }
    } catch (error) {
        if (mutationCompleted && !isDashboardReconciled(requiredSequence)) activeDeliveryUnreconciled = true;
        setProjectError(error.message);
    } finally {
        button.removeAttribute('aria-busy');
        button.disabled = activeDeliveryUnreconciled;
        setCockpitActionBusy(false, binding.action.request_kind, { token });
    }
}

function checklistResult(value) {
    const result = {};
    for (const line of String(value ?? '').split('\n')) {
        const [criterion, ...rest] = line.split(':');
        const outcome = rest.join(':').trim();
        if (!criterion?.trim() || !outcome) return null;
        result[criterion.trim()] = outcome;
    }
    return Object.keys(result).length ? result : null;
}

async function submitWorkspaceTaskCompletion(form) {
    if (activeCockpitAction || activeDeliveryUnreconciled || form.dataset.submitting === 'true') return;
    const binding = workspaceTaskCompletionBinding(form);
    if (!binding) {
        setProjectError('This Task completion action changed. Refresh and use the currently advertised Task action.');
        return;
    }
    const refs = String(form.elements.artifact_refs?.value ?? '').split('\n').map((item) => item.trim()).filter(Boolean);
    const checklist = checklistResult(form.elements.checklist_result?.value);
    const outcome = String(form.elements.outcome_summary?.value ?? '').trim();
    const worktreePath = String(form.elements.worktree_path?.value ?? '');
    if (!outcome || !refs.length || !checklist) {
        setProjectError('Record an outcome, at least one artifact reference, and checklist evidence for this Task.');
        return;
    }
    const submit = form.querySelector('button[type="submit"]');
    const status = form.querySelector('[data-workspace-task-completion-status]');
    form.dataset.submitting = 'true';
    if (submit) submit.disabled = true;
    if (status) { status.hidden = false; status.textContent = 'Recording completion and awaiting authoritative refresh…'; }
    const token = crypto.randomUUID();
    setCockpitActionBusy(true, 'complete_task', { token, busyLabel: 'Recording Task completion...' });
    let mutationCompleted = false;
    const requiredSequence = dashboardLoadSequence + 1;
    try {
        await postAction(binding.action, {
            instance_key: binding.action.instance_key,
            outcome_summary: outcome,
            artifact_refs: refs,
            acceptance_result: form.elements.acceptance_result.value,
            checklist_result: checklist,
            uncommitted: form.elements.uncommitted?.checked === true,
            ...(worktreePath !== '' ? { worktree_path: worktreePath } : {}),
        }, {
            expectedDecision: binding.decision.decision_fingerprint,
            expectedInstance: binding.action.instance_key,
        });
        mutationCompleted = true;
        const refreshed = await loadDashboard();
        if (!refreshed || !isDashboardReconciled(requiredSequence)) {
            activeDeliveryUnreconciled = true;
            throw new Error('Task completion was accepted, but the dashboard could not confirm the current projection. Controls remain locked.');
        }
    } catch (error) {
        if (mutationCompleted && !isDashboardReconciled(requiredSequence)) activeDeliveryUnreconciled = true;
        setProjectError(error.message);
        if (status) { status.hidden = false; status.textContent = error.message; }
    } finally {
        delete form.dataset.submitting;
        if (submit) submit.disabled = activeDeliveryUnreconciled;
        setCockpitActionBusy(false, 'complete_task', { token });
    }
}

function reconcileWorkspaceSelection() {
    if (!workspaceView || typeof AgileForgeWorkspace === 'undefined') return;
    const selectedState = workspaceSelectedSprintState();
    const selectedStatus = selectedState?.kind === 'ready' ? selectedState.data : null;
    const nextScopeKey = workspaceScopeKeyForStatus(selectedStatus);
    const scopeChanged = positiveInteger(workspaceView.taskId)
        && nextScopeKey !== null
        && workspaceView.scopeKey !== nextScopeKey;
    workspaceView = AgileForgeWorkspace.reconcileView(
        scopeChanged ? { ...workspaceView, scopeKey: nextScopeKey } : workspaceView,
        selectedStatus,
    );
    if (!workspaceTaskController) return;
    if (workspaceView.taskAvailability === 'unavailable') {
        workspaceTaskController.unavailable('Task is unavailable in the latest retained Sprint scope.');
        return;
    }
    if (scopeChanged) {
        workspaceTaskController.select({
            projectId: selectedProjectId,
            sprintId: workspaceView.sprintId,
            taskId: workspaceView.taskId,
            scopeKey: workspaceView.scopeKey,
        }).catch((error) => setProjectError(error.message));
        return;
    }
    workspaceTaskController.refresh().catch((error) => setProjectError(error.message));
}

async function submitWorkspaceScopedAction(form) {
    if (activeCockpitAction || activeDeliveryUnreconciled || form.dataset.submitting === 'true') return;
    const binding = workspaceScopedActionBinding(form);
    if (!binding) {
        setProjectError('This displayed Sprint action changed. Refresh and use the current graph action.');
        return;
    }
    const fields = workspaceScopedActionFields(form);
    if (!fields) {
        setProjectError(binding.action.request_kind === 'close_story'
            ? 'Record a resolution, delivered work, evidence, and known gaps for this Story.'
            : 'Select the Sprint impact and record a learning or decision summary.');
        return;
    }
    const submit = form.querySelector('button[type="submit"]');
    const status = form.querySelector('[data-workspace-scoped-action-status]');
    form.dataset.submitting = 'true';
    if (submit) submit.disabled = true;
    if (status) { status.hidden = false; status.textContent = 'Recording current Sprint evidence and awaiting authoritative refresh…'; }
    const token = crypto.randomUUID();
    const requiredSequence = dashboardLoadSequence + 1;
    let mutationCompleted = false;
    setCockpitActionBusy(true, binding.action.request_kind, { token, busyLabel: 'Submitting current Sprint action...' });
    try {
        await postAction(binding.action, {
            instance_key: binding.action.instance_key,
            ...fields,
        }, {
            expectedDecision: binding.decision.decision_fingerprint,
            expectedInstance: binding.action.instance_key,
        });
        mutationCompleted = true;
        const refreshed = await loadDashboard();
        if (!refreshed || !isDashboardReconciled(requiredSequence)) {
            activeDeliveryUnreconciled = true;
            throw new Error('The Sprint action was accepted, but the dashboard could not confirm the current projection. Controls remain locked.');
        }
    } catch (error) {
        if (mutationCompleted && !isDashboardReconciled(requiredSequence)) activeDeliveryUnreconciled = true;
        setProjectError(error.message);
        if (status) { status.hidden = false; status.textContent = error.message; }
    } finally {
        delete form.dataset.submitting;
        if (submit) submit.disabled = activeDeliveryUnreconciled;
        setCockpitActionBusy(false, binding.action.request_kind, { token });
    }
}

function projectLifecycleDisplayProjection(state, readState) {
    const badge = (label, detail = '') => ({ label, detail });
    const names = ['Vision', 'Product Goal', 'Specification', 'Backlog', 'Roadmap', 'Sprint'];
    if (readState?.kind !== 'ready') {
        const label = readState?.kind === 'loading' ? 'Loading…' : 'Unavailable';
        return {
            currentStageIds: [], primaryStageId: null, phaseLabel: label,
            visionLabel: `Vision: ${label}`,
            badges: Object.fromEntries(names.map((name) => [name, badge(label)])),
        };
    }

    const workspaceAvailable = typeof AgileForgeWorkspace !== 'undefined'
        && typeof AgileForgeWorkspace.currentStageIds === 'function'
        && typeof AgileForgeWorkspace.initialStageId === 'function'
        && typeof AgileForgeWorkspace.stages === 'function';
    const currentStageIds = workspaceAvailable
        ? AgileForgeWorkspace.currentStageIds(state?.position, state) : [];
    const primaryStageId = workspaceAvailable
        ? AgileForgeWorkspace.initialStageId(state?.position, state) : null;
    const phaseLabel = !workspaceAvailable ? 'Unavailable'
        : primaryStageId !== null
            ? AgileForgeWorkspace.stages().find((stage) => stage.id === primaryStageId)?.label ?? 'Unavailable'
            : currentStageIds.length > 1 ? 'Multiple current stages' : 'No current stage';

    const text = (value) => typeof value === 'string' && value.trim() ? value.trim() : null;
    const conflict = (projection) => text(projection?.stale_reason)?.endsWith('_CONFLICT');
    const reviewDetail = (review, prefix = 'Review') => {
        const status = text(review?.state);
        return status ? `${prefix}: ${humanizeKey(status)}${text(review.rationale) ? ` · ${review.rationale}` : ''}` : '';
    };
    const pendingReview = (projection) => projection?.review ?? projection?.continuation?.review ?? null;
    const blockedBadge = (stage) => {
        const reasons = (Array.isArray(state?.position?.decisions) ? state.position.decisions : [])
            .filter((decision) => decisionStage(decision) === stage && decision.category === 'blocked')
            .map((decision) => text(decision.reason_code)).filter(Boolean);
        return reasons.length ? badge('Blocked', [...new Set(reasons)].join(' · ')) : badge('Not started');
    };
    const successorDetail = (packet) => ['pending', 'feedback', 'rejected'].includes(packet?.review?.state)
        ? reviewDetail(packet.review, 'Successor review') : '';

    const vision = state?.vision;
    const currentVision = text(vision?.current?.statement);
    const draftVision = text(vision?.candidate?.statement) ?? text(vision?.draft?.statement);
    const snippet = (statement) => statement.length > 80 ? `${statement.slice(0, 80)}…` : statement;
    const visionLabel = conflict(vision) ? 'Vision: Unavailable'
        : currentVision ? `Vision: Accepted · ${snippet(currentVision)}`
            : draftVision ? `Vision: Draft · ${snippet(draftVision)}` : 'Vision: Direction pending';
    const visionBadge = conflict(vision) ? badge('Unavailable', vision.stale_reason)
        : currentVision ? badge('Complete', vision?.candidate || vision?.draft
            ? reviewDetail(vision.review, 'Revision') || 'Revision in progress' : '')
            : draftVision ? badge('Draft', reviewDetail(vision?.review)) : badge('Not started');

    const goal = state?.goal;
    const goalBadge = conflict(goal) ? badge('Unavailable', goal.stale_reason)
        : goal?.active ? badge('Active', goal.candidate ? reviewDetail(goal.review, 'Revision') : '')
            : goal?.candidate ? badge(['feedback', 'rejected'].includes(goal.review?.state) ? humanizeKey(goal.review.state) : 'Review', reviewDetail(goal.review))
                : ['fulfilled', 'abandoned'].includes(goal?.outcome?.outcome)
                    ? badge(humanizeKey(goal.outcome.outcome), text(goal.outcome.rationale) ?? '')
                    : goal?.outcome ? badge('Unavailable') : badge('Not started');

    const specification = state?.specification;
    let specificationBadge;
    if (conflict(specification)) {
        specificationBadge = badge('Unavailable', specification.stale_reason);
    } else if (!specification?.source) {
        specificationBadge = badge('Source not current', text(specification?.stale_reason) ?? 'Current source unavailable');
    } else if (!positiveInteger(specification.source.specification_source_id)
        || !text(specification.source.source_fingerprint)) {
        specificationBadge = badge('Unavailable', 'Current source identity unavailable');
    } else if (!specification.candidate) {
        specificationBadge = badge('Source registered', 'Awaiting structuring');
    } else {
        const candidate = specification.candidate;
        const exactCandidate = positiveInteger(candidate.specification_candidate_id)
            && text(candidate.candidate_fingerprint)
            && candidate.specification_source_id === specification.source.specification_source_id
            && candidate.registered_source_fingerprint === specification.source.source_fingerprint;
        const reviewState = specification.review?.state;
        specificationBadge = exactCandidate && ['accepted', 'pending', 'feedback', 'rejected'].includes(reviewState)
            ? badge(reviewState === 'pending' ? 'Review' : humanizeKey(reviewState), reviewDetail(specification.review))
            : badge('Unavailable', text(specification.stale_reason) ?? 'Current Specification review unavailable');
    }

    const projectId = state?.project?.id ?? state?.position?.project_id;
    const coverage = state?.storyPending;
    const acceptedBacklog = coverage?.accepted_backlog;
    const backlogReview = pendingReview(state?.planningReviews?.backlog);
    let backlogBadge;
    if (!positiveInteger(projectId) || coverage?.project_id !== projectId
        || !Object.prototype.hasOwnProperty.call(coverage, 'accepted_backlog')
        || (acceptedBacklog !== null && (!positiveInteger(acceptedBacklog?.backlog_artifact_id)
            || !text(acceptedBacklog?.artifact_fingerprint)))) {
        backlogBadge = badge('Unavailable', 'Accepted Backlog identity unavailable');
    } else if (acceptedBacklog !== null) {
        backlogBadge = badge('Accepted', successorDetail(backlogReview));
    } else if (['pending', 'feedback', 'rejected'].includes(backlogReview?.review?.state)) {
        backlogBadge = badge(backlogReview.review.state === 'pending' ? 'Review' : humanizeKey(backlogReview.review.state), reviewDetail(backlogReview.review));
    } else {
        backlogBadge = blockedBadge('Backlog');
    }

    const roadmap = state?.acceptedRoadmap;
    const roadmapReview = pendingReview(state?.planningReviews?.roadmap);
    const roadmapBadge = roadmap?.kind !== 'ready'
        ? badge('Unavailable', text(roadmap?.message) ?? 'Accepted Roadmap read unavailable')
        : roadmap.data?.state === 'accepted' ? badge('Accepted', successorDetail(roadmapReview))
            : roadmap.data?.state !== 'absent' ? badge('Unavailable', 'Accepted Roadmap state unavailable')
                : ['pending', 'feedback', 'rejected'].includes(roadmapReview?.review?.state)
                    ? badge(roadmapReview.review.state === 'pending' ? 'Review' : humanizeKey(roadmapReview.review.state), reviewDetail(roadmapReview.review))
                    : blockedBadge('Roadmap');

    const sprint = state?.sprintStatus;
    const sprintStatus = sprint?.data?.effective_status ?? sprint?.data?.sprint?.status;
    const sprintBadge = sprint?.kind === 'absent' ? badge('Not started')
        : sprint?.kind === 'ready' && positiveInteger(projectId)
            && sprint.data?.project_id === projectId
            && positiveInteger(sprint.data?.sprint?.sprint_id)
            && ['planned', 'active', 'completed', 'retired'].includes(sprintStatus)
            ? badge(humanizeKey(sprintStatus))
            : badge('Unavailable', text(sprint?.message) ?? 'Sprint status unavailable');

    return {
        currentStageIds, primaryStageId, phaseLabel, visionLabel,
        badges: { Vision: visionBadge, 'Product Goal': goalBadge, Specification: specificationBadge, Backlog: backlogBadge, Roadmap: roadmapBadge, Sprint: sprintBadge },
    };
}

function currentLifecycleDisplay(position = lifecycleState?.position) {
    return lifecycleDisplayRead.confirmed
        ?? projectLifecycleDisplayProjection({ ...lifecycleState, position }, lifecycleDisplayRead);
}

function resolveActiveWorkflowStage(position) {
    return currentLifecycleDisplay(position).phaseLabel;
}

function findPrimaryWorkflowAction(actions = [], position = {}) {
    const actionList = Array.isArray(actions) ? actions : [];
    const priorities = [
        'retire_sprint_plan',
        'start_sprint',
        'close_sprint',
        'review_sprint',
        'record_sprint_plan',
        'apply_story_dependencies',
        'record_story_draft',
        'record_roadmap_draft',
        'record_backlog_draft',
        'compile_spec',
    ];

    for (const kind of priorities) {
        const found = actionList.find((a) => a?.request_kind === kind);
        if (found) {
            const config = DELIVERY_ACTION_CONFIG[kind] || {};
            const locked = found.availability === 'locked';
            return {
                request_kind: kind,
                action: found,
                label: config.label || humanizeKey(kind),
                description: locked
                    ? lockedActionReason(found)
                    : config.description || 'Current authoritative action for project stage.',
                kind: locked ? 'Locked' : 'Available',
            };
        }
    }

    if (actionList.length > 0) {
        const first = actionList[0];
        const locked = first.availability === 'locked';
        return {
            request_kind: first.request_kind,
            action: first,
            label: humanizeKey(first.request_kind || 'Action'),
            description: locked
                ? lockedActionReason(first)
                : 'Action available for current state.',
            kind: locked ? 'Locked' : 'Available',
        };
    }
    return null;
}

function setCockpitActionBusy(busy, requestKind = null, options = {}) {
    const actionBtn = document.getElementById('cockpit-primary-action-btn');
    const label = document.getElementById('cockpit-primary-action-label');
    const chip = document.getElementById('cockpit-action-stage-chip');
    const description = document.getElementById('cockpit-action-description');

    if (busy) {
        invalidateSprintRetryPreview();
        const config = DELIVERY_ACTION_CONFIG[requestKind];
        const busyText = options.busyLabel || config?.busyLabel || 'Executing...';
        const token = options.token || crypto.randomUUID();
        activeCockpitAction = {
            requestKind,
            token,
            busyLabel: busyText,
        };
        if (actionBtn) {
            actionBtn.disabled = true;
            actionBtn.setAttribute('aria-busy', 'true');
        }
        if (label) {
            label.textContent = busyText;
        }
        if (chip) {
            chip.textContent = 'Executing';
        }
        if (options.description && description) {
            description.textContent = options.description;
        }
        return token;
    }

    if (activeCockpitAction) {
        if (!options.token || activeCockpitAction.token !== options.token) {
            return null;
        }
    }
    activeCockpitAction = null;
    renderTopCockpit();
    return null;
}

function handlePrimaryCockpitAction(primaryAction) {
    if (!primaryAction?.request_kind) return;
    if (activeCockpitAction || activeDeliveryUnreconciled) return;
    const actionBtn = document.getElementById('cockpit-primary-action-btn');
    if (actionBtn?.disabled) return;

    const kind = primaryAction.request_kind;
    if (kind === 'retire_sprint_plan') {
        if (workspaceView) workspaceView = { ...workspaceView, stageId: 8 };
        selectedStageTab = 'Sprint';
        renderDashboard();
        const form = document.querySelector('[data-sprint-plan-retirement-form]');
        form?.scrollIntoView({ behavior: 'smooth', block: 'center' });
        form?.querySelector('[name="rationale"]')?.focus();
        return;
    }

    const directBtn = document.querySelector(`button[data-direct-action="${kind}"]`);
    if (directBtn) {
        if (directBtn.disabled) return;
        directBtn.click();
        return;
    }

    const form = document.querySelector(`form[data-delivery-generation-form="${kind}"]`);
    if (form) {
        selectedStageTab = 'Sprint';
        updateStageView();
        form.scrollIntoView({ behavior: 'smooth', block: 'center' });
        const submit = form.querySelector('button[type="submit"]');
        submit?.focus();
        return;
    }

    if (kind === 'apply_story_dependencies') {
        const depBtn = document.querySelector('button[data-apply-dependencies="true"]');
        if (depBtn) {
            selectedStageTab = 'Stories';
            updateStageView();
            depBtn.scrollIntoView({ behavior: 'smooth', block: 'center' });
            depBtn.focus();
            return;
        }
    }

    selectedStageTab = 'Stories';
    updateStageView();
}

function renderTopCockpit() {
    const project = lifecycleState.project ?? {};
    const goal = lifecycleState.goal ?? {};
    const display = currentLifecycleDisplay();
    const repository = lifecycleState.repository?.repository ?? {};
    const position = lifecycleState.position ?? {};
    const actions = Array.isArray(lifecycleState.actions) ? lifecycleState.actions : [];

    const repoPath = repository.worktree_path || '';
    const repoBadge = document.getElementById('project-repo-badge');
    if (repoBadge) {
        if (repoPath) {
            setText('project-repo-path', repoPath.split('/').pop() || repoPath);
            repoBadge.title = repoPath;
            repoBadge.className = 'hidden md:inline-flex items-center gap-1 rounded bg-slate-100 px-2 py-0.5 font-mono text-xs text-slate-600';
        } else {
            repoBadge.className = 'hidden';
        }
    }

    const activeGoalStatement = goal.active?.statement
        ?? goal.candidate?.statement
        ?? goal.outcome?.statement
        ?? 'No active Product Goal';
    setText('cockpit-goal-statement', activeGoalStatement);
    setText('cockpit-goal-status', display.badges['Product Goal'].label);
    setText('cockpit-vision-anchor', display.visionLabel);
    const completedSprints = Array.isArray(lifecycleState.sprintHistory?.items) ? lifecycleState.sprintHistory.items.length : 0;
    setText('cockpit-cycle-progress', `Cycle ${completedSprints + 1}`);

    const activeStage = display.phaseLabel;
    setText('cockpit-active-stage-label', activeStage);
    const isFramingComplete = Boolean(lifecycleState.specification?.accepted || lifecycleState.specification?.active);
    setText('cockpit-radar-badge', isFramingComplete ? 'Framing: 100%' : 'Framing in Progress');
    const progressBar = document.getElementById('cockpit-progress-bar');
    if (progressBar) {
        let progressPct = 30;
        if (isFramingComplete) progressPct = 60;
        if (display.primaryStageId === workspaceStageForLegacy('Sprint')
            || display.primaryStageId === workspaceStageForLegacy('Execution')) progressPct = 80;
        if (display.primaryStageId === workspaceStageForLegacy('Review')) progressPct = 95;
        progressBar.style.width = `${progressPct}%`;
    }
    setText('cockpit-phase-detail', isFramingComplete ? `Delivery Loop: ${activeStage}` : 'Project Framing Phase');

    const hasRepo = Boolean(repository.worktree_path);
    const stories = Array.isArray(lifecycleState.storyDependencies?.stories) ? lifecycleState.storyDependencies.stories : [];
    const blockedStories = stories.filter((s) => s.structurally_eligible === false || s.dependency_safe === false);
    const unmappedPbis = Array.isArray(lifecycleState.storyPending?.items) ? lifecycleState.storyPending.items.length : 0;

    const healthBadge = document.getElementById('cockpit-health-badge');
    if (!hasRepo && stories.length > 0) {
        setText('cockpit-blocker-text', '⚠ Missing Repository Path');
        setText('cockpit-gap-text', 'Attach local git repo to verify tasks');
        if (healthBadge) {
            healthBadge.textContent = '1 Root Blocker';
            healthBadge.className = 'rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold text-amber-800 font-mono';
        }
    } else if (blockedStories.length > 0) {
        setText('cockpit-blocker-text', `${blockedStories.length} stories pending dependencies`);
        setText('cockpit-gap-text', unmappedPbis > 0 ? `${unmappedPbis} PBIs unmapped` : 'All PBIs mapped');
        if (healthBadge) {
            healthBadge.textContent = 'Attention';
            healthBadge.className = 'rounded bg-amber-50 px-1.5 py-0.5 text-[10px] font-semibold text-amber-700 font-mono';
        }
    } else {
        setText('cockpit-blocker-text', 'Zero active blockers');
        setText('cockpit-gap-text', unmappedPbis > 0 ? `${unmappedPbis} PBIs ready for stories` : 'All PBIs mapped');
        if (healthBadge) {
            healthBadge.textContent = 'Healthy';
            healthBadge.className = 'rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-700 font-mono';
        }
    }

    const primaryAction = findPrimaryWorkflowAction(actions, position);
    const actionBtn = document.getElementById('cockpit-primary-action-btn');

    if (activeCockpitAction) {
        setText('cockpit-primary-action-label', activeCockpitAction.busyLabel || 'Executing...');
        setText('cockpit-action-stage-chip', 'Executing');
        if (actionBtn) {
            actionBtn.disabled = true;
            actionBtn.setAttribute('aria-busy', 'true');
        }
        return;
    }

    if (activeDeliveryUnreconciled) {
        setText('cockpit-primary-action-label', 'Action Unavailable');
        setText('cockpit-action-stage-chip', 'Locked');
        setText('cockpit-action-description', 'Dashboard reload required to confirm current action.');
        if (actionBtn) {
            actionBtn.removeAttribute?.('aria-busy');
            actionBtn.disabled = true;
            actionBtn.onclick = null;
        }
        return;
    }

    if (primaryAction) {
        const primaryLocked = primaryAction.action?.availability === 'locked';
        setText(
            'cockpit-primary-action-label',
            primaryLocked ? 'Action Unavailable' : 'Execute Stage Action',
        );
        setText('cockpit-action-stage-chip', primaryAction.kind || 'Available');
        setText('cockpit-action-description', primaryAction.description || primaryAction.label || 'Proceed with current stage');
        if (actionBtn) {
            actionBtn.removeAttribute?.('aria-busy');
            actionBtn.disabled = primaryLocked;
            actionBtn.onclick = primaryLocked
                ? null
                : () => handlePrimaryCockpitAction(primaryAction);
        }
    } else {
        setText('cockpit-primary-action-label', 'No Action Required');
        setText('cockpit-action-stage-chip', 'Idle');
        setText('cockpit-action-description', 'Awaiting lifecycle transition or human review');
        if (actionBtn) {
            actionBtn.removeAttribute?.('aria-busy');
            actionBtn.disabled = true;
        }
    }
}

function renderMasterStageNav() {
    const display = currentLifecycleDisplay();
    const badgeIds = {
        Vision: 'nav-vision-badge',
        'Product Goal': 'nav-goal-badge',
        Specification: 'nav-specification-badge',
        Backlog: 'nav-backlog-badge',
        Roadmap: 'nav-roadmap-badge',
        Sprint: 'nav-sprint-badge',
    };
    for (const [stage, id] of Object.entries(badgeIds)) {
        const element = document.getElementById(id);
        if (!element) continue;
        element.textContent = display.badges[stage].label;
        element.setAttribute('title', display.badges[stage].detail);
    }

    const stories = Array.isArray(lifecycleState?.storyDependencies?.stories) ? lifecycleState.storyDependencies.stories : [];
    const activeStories = stories.filter((s) => !isStoryCompleted(s));
    setText('nav-stories-count', String(activeStories.length));
}

function updateStageView(shouldScroll = false) {
    if (typeof AgileForgeWorkspace !== 'undefined' && workspaceView?.stageId === null) {
        setText('workbench-stage-title', 'Select a stage');
        setText('workbench-stage-kicker', 'Project lifecycle');
        for (const id of ['vision-panel', 'goal-panel', 'specification-panel', 'repository-panel']) {
            const panel = document.getElementById(id);
            if (panel) panel.hidden = true;
        }
        const delivery = document.getElementById('delivery-panel');
        if (delivery) {
            delivery.hidden = false;
            delivery.innerHTML = '<p class="text-sm text-slate-600">Select a stage above to inspect its work. Current stages and available actions are shown separately on the map.</p>';
        }
        return;
    }
    const activeWorkflowStage = resolveActiveWorkflowStage(lifecycleState.position, lifecycleState.actions);
    const workspaceStage = workspaceView?.stageId;
    const currentStage = workspaceStageLabel(workspaceStage)
        ?? selectedStageTab
        ?? activeWorkflowStage
        ?? 'Stories';

    const stageBtns = typeof document?.querySelectorAll === 'function'
        ? Array.from(document.querySelectorAll('.stage-nav-btn'))
        : [];
    stageBtns.forEach((btn) => {
        const stage = btn.dataset.stage;
        const isCurrent = stage === currentStage;
        if (isCurrent) {
            btn.classList.add('bg-blue-50', 'text-blue-700', 'font-semibold', 'border-l-2', 'border-blue-600');
            btn.classList.remove('text-slate-700', 'text-slate-600');
        } else {
            btn.classList.remove('bg-blue-50', 'text-blue-700', 'font-semibold', 'border-l-2', 'border-blue-600');
            btn.classList.add('text-slate-700');
        }
    });

    setText('workbench-stage-title', currentStage);
    const framingStages = ['Create Project', 'Repository', 'Vision', 'Product Goal', 'Specification', 'Backlog', 'Roadmap'];
    const stageResolved = workspaceStageLabel(workspaceStage) !== null || workspaceStageForLegacy(currentStage) !== null;
    const phase = framingStages.includes(currentStage) ? 'Project Framing' : stageResolved ? 'Delivery Loop' : 'Project lifecycle';
    const currentStageIds = currentLifecycleDisplay().currentStageIds;
    const viewing = Number.isInteger(workspaceStage) && !currentStageIds.includes(workspaceStage);
    setText('workbench-stage-kicker', `${viewing ? 'Viewing · ' : ''}${phase}`);

    const panelMap = {
        'Vision': 'vision-panel',
        'Product Goal': 'goal-panel',
        'Specification': 'specification-panel',
        'Create Project': 'repository-panel',
        'Repository': 'repository-panel',
    };

    const directPanelIds = ['vision-panel', 'goal-panel', 'specification-panel', 'repository-panel'];
    const targetPanelId = panelMap[currentStage] || 'delivery-panel';
    directPanelIds.forEach((panelId) => {
        const panel = document.getElementById(panelId);
        if (panel) panel.hidden = panelId !== targetPanelId;
    });
    const delivery = document.getElementById('delivery-panel');
    if (delivery) delivery.hidden = targetPanelId !== 'delivery-panel';

    if (shouldScroll) {
        const targetEl = document.getElementById(targetPanelId);
        targetEl?.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
    }
}

function updateContextInspector() {
    const specHash = lifecycleState.specification?.active?.spec_hash
        ?? lifecycleState.specification?.candidate?.spec_hash
        ?? 'sha256:verified';
    setText('inspector-spec-provenance', specHash.length > 20 ? specHash.slice(0, 20) + '...' : specHash);

    const goalLineage = lifecycleState.goal?.active?.goal_id
        ? `Goal #${lifecycleState.goal.active.goal_id} (Active)`
        : 'Active Outcome';
    setText('inspector-lineage-text', goalLineage);
}

function renderDashboard() {
    captureWorkspaceRenderState();
    ensureWorkspaceView();
    const selectedSprintState = workspaceSelectedSprintState();
    const usesSprintScope = workspaceView?.stageId >= 8;
    const workspaceState = {
        ...lifecycleState,
        sprintStatus: selectedSprintState,
        actions: !usesSprintScope || workspaceViewIsCurrentScope() || !positiveInteger(workspaceView?.sprintId)
            ? lifecycleState.actions : [],
    };
    const project = lifecycleState.project ?? {};
    setText('project-page-title', project.name || `Project ${selectedProjectId}`);
    document.title = `${project.name || 'Project'} | AgileForge`;
    setText('project-description', project.description || 'No description');
    setText(
        'project-goal-summary',
        lifecycleState.goal?.active?.statement
            ?? lifecycleState.goal?.candidate?.statement
            ?? lifecycleState.goal?.outcome?.statement
            ?? 'Not set',
    );
    setText(
        'workspace-goal-strip',
        lifecycleState.goal?.active?.statement
            ?? lifecycleState.goal?.candidate?.statement
            ?? lifecycleState.goal?.outcome?.statement
            ?? 'No Product Goal has been recorded.',
    );
    setText(
        'project-repository-summary',
        lifecycleState.repository?.repository?.worktree_path ?? 'Not attached',
    );
    setMarkup(
        'lifecycle-stage-strip',
        workflowPositionMarkup(
            lifecycleState.position,
            lifecycleState.actions,
            lifecycleState,
        ),
    );
    setMarkup(
        'vision-panel',
        visionPanelMarkup(lifecycleState.vision, lifecycleState.actions, {
            project: lifecycleState.project,
            repository: lifecycleState.repository?.repository,
        }),
    );
    setMarkup('goal-panel', productGoalPanelMarkup(lifecycleState.goal, lifecycleState.actions));
    setMarkup(
        'specification-panel',
        specificationPanelMarkup(
            lifecycleState.specification,
            lifecycleState.actions,
            lifecycleState.position,
        ),
    );
    setMarkup(
        'repository-panel',
        repositoryPanelMarkup(lifecycleState.repository, lifecycleState.actions),
    );
    setMarkup(
        'delivery-panel',
        deliveryPanelMarkup(
            workspaceState.position,
            workspaceState.planningReviews,
            workspaceState.actions,
            workspaceState,
        ),
    );
    reapplyActiveSpecificationMutation();
    reapplyActiveBacklogCorrectionMutation();
    renderWorkspaceMap();
    renderTopCockpit();
    renderMasterStageNav();
    updateStageView();
    restoreWorkspaceRenderState();
    const sprintForm = document.querySelector('[data-delivery-generation-form="record_sprint_plan"]');
    syncSprintCapacityButton(sprintForm);
    refreshSprintCapacityFit(sprintForm);
    workspaceRenderScope = workspaceRenderKey();
    workspaceRenderedRepositoryPath = lifecycleState.repository?.repository?.worktree_path ?? null;
    reapplySpecificationSourceRecoveryFeedback();
    restoreWorkspaceTaskFocusIntent();
    updateContextInspector();
    if (lifecycleDisplayRead.kind === 'ready' && lastDashboardConfirmedAt) {
        setText('dashboard-refresh-time', `Confirmed ${new Date(lastDashboardConfirmedAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })} · Manual refresh`);
        document.getElementById('dashboard-refresh-time')?.setAttribute('title', `Last confirmed ${lastDashboardConfirmedAt}; manual refresh required`);
    }
    const sprintId = currentWorkspaceSprintId();
    if (workspaceView?.stageId === 9 && positiveInteger(sprintId)
        && workspaceTaskInventory?.sprintId !== sprintId) {
        loadWorkspaceTaskInventory(sprintId);
    }
}

function validationIssueMessage(issue) {
    if (!issue || typeof issue.msg !== 'string') return null;
    const location = (Array.isArray(issue.loc) ? issue.loc : [])
        .filter((part) => part !== 'body')
        .map((part) => humanizeKey(part))
        .join(' > ');
    const message = issue.msg.trim().replace(/[.]+$/, '');
    return `${location ? `${location}: ` : ''}${message}.`;
}

function responseErrorMessage(payload, fallback) {
    const detail = payload?.detail;
    if (Array.isArray(detail)) {
        const validation = detail.map(validationIssueMessage).filter(Boolean).join(' ');
        if (validation) return validation;
    }
    const nestedErrors = detail?.errors;
    return detail?.error?.message
        ?? detail?.message
        ?? (Array.isArray(nestedErrors) ? nestedErrors[0]?.message : null)
        ?? payload?.message
        ?? fallback;
}

async function requestJson(path, options = {}) {
    const response = await fetch(path, options);
    const text = await response.text();
    let payload = {};
    if (text) {
        try {
            payload = JSON.parse(text);
        } catch (_error) {
            throw new Error('The dashboard received an unreadable response.');
        }
    }
    return checkedResponsePayload(payload, response.status, response.ok);
}

function checkedResponsePayload(payload, status, ok) {
    if (!ok) {
        const error = new Error(
            responseErrorMessage(payload, 'The requested action failed.'),
        );
        error.status = status;
        error.code = payload?.detail?.error?.code
            ?? payload?.detail?.errors?.[0]?.code
            ?? payload?.code
            ?? null;
        if (error.code === 'EXTERNAL_PROVIDER_TEMPORARY') {
            error.output = payload?.detail?.output ?? payload?.output;
        }
        error.repositoryRecovery = error.code === 'REPOSITORY_PROVENANCE_STALE'
            ? repositoryBindingRecoveryDisplay(payload?.detail?.output?.repository_recovery) : null;
        error.previewRepositoryRecovery = error.code === 'REPOSITORY_PROVENANCE_STALE'
            ? repositoryBindingRecoveryDisplay(payload?.detail?.repository_recovery) : null;
        throw error;
    }
    return payload;
}

async function requestPlanningReview(url, options) {
    try {
        return await requestJson(url, options);
    } catch (error) {
        if (error.status === 409 && error.code === 'PLANNING_REVIEW_NOT_AVAILABLE') {
            return { data: {} };
        }
        throw error;
    }
}

async function requestAcceptedRoadmap(url, options) {
    try {
        return { kind: 'ready', data: (await requestJson(url, options))?.data ?? {} };
    } catch (error) {
        if (error.name === 'AbortError') throw error;
        return { kind: 'error', code: error.code, message: error.message };
    }
}

async function requestSprintStatus(url, options) {
    try {
        const response = await requestJson(url, options);
        return { kind: 'candidate', data: response?.data };
    } catch (error) {
        if (error.name === 'AbortError') throw error;
        if (error.status === 404 && error.code === 'SPRINT_NOT_FOUND') {
            return { kind: 'absent' };
        }
        return { kind: 'error', message: error.message };
    }
}

async function requestDashboard(base, options = {}) {
    const response = await requestJson(`${base}/dashboard`, options);
    const names = [
        'project', 'position', 'vision', 'goal', 'specification', 'repository',
        'backlogReview', 'roadmapReview', 'acceptedRoadmap', 'storyReviews',
        'sprintPlanReview', 'storyPending', 'storyDependencies', 'sprintCandidates',
        'sprintStatusResponse', 'sprintHistory',
    ];
    const planningReviews = new Set([
        'backlogReview', 'roadmapReview', 'storyReviews', 'sprintPlanReview',
    ]);
    const slots = names.map((name) => {
        const slot = response?.data?.[name];
        if (!Number.isInteger(slot?.status) || slot.status < 200 || slot.status > 599
            || !slot.body || typeof slot.body !== 'object' || Array.isArray(slot.body)) {
            throw new Error('The dashboard received an incomplete dashboard response.');
        }
        return slot;
    });
    return slots.map((slot, index) => {
        const name = names[index];
        try {
            const payload = checkedResponsePayload(slot.body, slot.status, slot.status < 300);
            if (name === 'acceptedRoadmap') return { kind: 'ready', data: payload.data ?? {} };
            if (name === 'sprintStatusResponse') return { kind: 'candidate', data: payload.data };
            return payload;
        } catch (error) {
            if (planningReviews.has(name) && error.status === 409
                && error.code === 'PLANNING_REVIEW_NOT_AVAILABLE') return { data: {} };
            if (name === 'acceptedRoadmap') {
                return { kind: 'error', code: error.code, message: error.message };
            }
            if (name === 'sprintStatusResponse') {
                if (error.status === 404 && error.code === 'SPRINT_NOT_FOUND') return { kind: 'absent' };
                return { kind: 'error', message: error.message };
            }
            throw error;
        }
    });
}

async function loadDashboard() {
    const sequence = ++dashboardLoadSequence;
    const storyMutationAtStart = activeStoryMutation === null
        ? null
        : {
            token: activeStoryMutation.token,
            phase: activeStoryMutation.phase,
        };
    const dependencyMutationAtStart = activeDependencyMutation === null
        ? null
        : {
            token: activeDependencyMutation.token,
            phase: activeDependencyMutation.phase,
        };
    const backlogCorrectionMutationAtStart = activeBacklogCorrectionMutation === null
        ? null
        : {
            token: activeBacklogCorrectionMutation.token,
            phase: activeBacklogCorrectionMutation.phase,
        };
    activeDashboardLoadController?.abort();
    const controller = new AbortController();
    activeDashboardLoadController = controller;
    const base = `/api/projects/${selectedProjectId}`;
    try {
        const options = { signal: controller.signal };
        const [
            project,
            position,
            vision,
            goal,
            specification,
            repository,
            backlogReview,
            roadmapReview,
            acceptedRoadmap,
            storyReviews,
            sprintPlanReview,
            storyPending,
            storyDependencies,
            sprintCandidates,
            sprintStatusResponse,
            sprintHistory,
        ] = await requestDashboard(base, options);
        if (sequence !== dashboardLoadSequence || controller.signal.aborted) return false;
        const sprintPlanReviewData = sprintPlanReview.data ?? {};
        const sprintCandidatesData = sprintCandidates?.data ?? {};
        const positionData = position.data ?? {};
        const positionActions = position.actions ?? [];
        const validatedSprintStatus = sprintStatusResponse.kind === 'candidate'
            ? await validateSprintStatusProjection(
                sprintStatusResponse.data,
                selectedProjectId,
            )
            : null;
        const sprintExecutionAdvertised = positionActions.some((action) => (
            ['start_sprint', 'start_sprint_retry', 'complete_task'].includes(action?.request_kind)
        ));
        const sprintStatusAbsent = sprintStatusResponse.kind === 'absent'
            && !sprintExecutionAdvertised;
        await Promise.all([
            validateSprintOwnerProjection(
                sprintCandidatesData?.sprint_owner,
                sprintCandidatesData?.project_id === selectedProjectId
                    ? selectedProjectId
                    : null,
            ),
            validateSprintOwnerProjection(
                sprintPlanReviewData?.review?.candidate?.sprint_owner,
                sprintPlanReviewData?.review?.project_id === selectedProjectId
                    ? selectedProjectId
                    : null,
            ),
        ]);
        if (sequence !== dashboardLoadSequence || controller.signal.aborted) return false;
        lifecycleState = {
            project: project.data ?? {},
            position: positionData,
            actions: positionActions,
            vision: vision.data ?? {},
            goal: goal.data ?? {},
            specification: specification.data ?? {},
            repository: repository.data ?? {},
            planningReviews: {
                backlog: backlogReview.data ?? {},
                roadmap: roadmapReview.data ?? {},
                stories: storyReviews.data ?? { items: [] },
                sprintPlan: sprintPlanReviewData,
            },
            acceptedRoadmap,
            storyPending: storyPending.data ?? {},
            storyDependencies: storyDependencies?.data ?? {},
            sprintCandidates: sprintCandidatesData,
            sprintStatus: sprintStatusAbsent
                ? { kind: 'absent' }
                : (validatedSprintStatus
                    ? { kind: 'ready', data: validatedSprintStatus }
                    : {
                        kind: 'error',
                        message: sprintStatusResponse.message
                            ?? 'Sprint status projection is incomplete.',
                    }),
            sprintHistory: sprintHistory.data ?? {},
        };
        lifecycleDisplayRead = {
            kind: 'ready',
            confirmed: projectLifecycleDisplayProjection(lifecycleState, { kind: 'ready' }),
        };
        lastDashboardConfirmedAt = new Date().toISOString();
        const backlogFocusMutation = reconcileBacklogCorrectionMutation(
            backlogCorrectionMutationAtStart,
        );
        if (
            storyMutationAtStart?.phase === 'awaiting_authority'
            && activeStoryMutation?.token === storyMutationAtStart.token
            && activeStoryMutation.phase === storyMutationAtStart.phase
        ) {
            activeStoryMutation = null;
        }
        if (
            dependencyMutationAtStart?.phase === 'awaiting_authority'
            && activeDependencyMutation?.token === dependencyMutationAtStart.token
            && activeDependencyMutation.phase === dependencyMutationAtStart.phase
        ) {
            activeDependencyMutation = null;
        }
        if (
            activeSprintMutation?.phase === 'awaiting_authority'
            && sprintStartConfirmed(lifecycleState, activeSprintMutation.binding)
        ) {
            completeSprintStartReconciliation(activeSprintMutation.token);
        }
        if (
            activeSprintRetryMutation?.phase === 'awaiting_authority'
            && sprintRetryConfirmed(lifecycleState, activeSprintRetryMutation)
        ) {
            completeSprintRetryReconciliation(activeSprintRetryMutation.token);
        }
        lastSuccessfulDashboardLoadSequence = sequence;
        await refreshWorkspaceInventoryProjection();
        if (sequence !== dashboardLoadSequence || controller.signal.aborted) return false;
        reconcileWorkspaceSelection();
        const awaitingConfirmation = Boolean(
            (activeBacklogCorrectionMutation !== null
                && (activeBacklogCorrectionMutation.phase === 'awaiting_authority'
                    || activeBacklogCorrectionMutation.phase === 'recovering_failure'))
            || (activeSprintMutation !== null
                && activeSprintMutation.phase === 'awaiting_authority'
                && !sprintStartConfirmed(lifecycleState, activeSprintMutation.binding))
            || (activeSprintRetryMutation !== null
                && activeSprintRetryMutation.phase === 'awaiting_authority'
                && !sprintRetryConfirmed(lifecycleState, activeSprintRetryMutation))
            || (activeStoryMutation !== null && activeStoryMutation.phase === 'awaiting_authority')
            || (activeDependencyMutation !== null && activeDependencyMutation.phase === 'awaiting_authority')
        );
        if (awaitingConfirmation) {
            activeDeliveryUnreconciled = true;
        } else {
            activeDeliveryUnreconciled = false;
            setProjectError('');
        }
        renderDashboard();
        consumeBacklogCorrectionFocus(backlogFocusMutation);
        consumeBacklogFeedbackFocus();
        return true;
    } catch (error) {
        if (sequence !== dashboardLoadSequence || controller.signal.aborted) return false;
        const firstFailure = lifecycleDisplayRead.kind !== 'ready';
        if (firstFailure) {
            lifecycleDisplayRead = { kind: 'unavailable' };
            setText('dashboard-refresh-time', 'Unavailable · Manual refresh required');
        }
        if (error.status === 409) {
            lifecycleState = {
                ...lifecycleState,
                planningReviews: {
                    backlog: {},
                    roadmap: {},
                    stories: { items: [] },
                    sprintPlan: {},
                },
            };
        }
        if (firstFailure || error.status === 409) renderDashboard();
        if (error.status === 409) setProjectError(error.message);
        throw error;
    } finally {
        if (activeDashboardLoadController === controller) {
            activeDashboardLoadController = null;
        }
    }
}

function providerActivityText(snapshot, projectId) {
    if (snapshot?.project_id !== projectId || !Array.isArray(snapshot.calls)) {
        return 'Provider activity is temporarily unavailable.';
    }
    const active = snapshot.calls.flatMap((call) => {
        const ordinal = call?.try_ordinal;
        const maximum = call?.max_attempts;
        if (!Number.isInteger(ordinal) || !Number.isInteger(maximum)
            || ordinal < 1 || ordinal > maximum || maximum > 10) return [];
        const attempt = `Attempt ${ordinal} of ${maximum} · `;
        if (call.state === 'sending') return [attempt + 'Waiting for provider.'];
        if (call.state !== 'retry_scheduled' || typeof call.next_eligible_retry_at !== 'string') {
            return [];
        }
        const eligible = new Date(call.next_eligible_retry_at);
        if (Number.isNaN(eligible.getTime())) return [];
        return [attempt + `Waiting for provider retry. Eligible at ${eligible.toLocaleTimeString()}.`];
    });
    if (active.length) return active.join('\n');
    return snapshot.calls.some((call) => call?.state !== 'terminal')
        ? 'Provider activity is unavailable.' : '';
}

function setProviderActivityStatus(message) {
    const panel = document.getElementById('provider-activity-status');
    if (!panel) return;
    if (panel.textContent !== message) panel.textContent = message;
    panel.hidden = !message;
}

function stopProviderActivity(activity = activeProviderActivity) {
    if (activity === null || activeProviderActivity !== activity) return;
    activeProviderActivity = null;
    window.clearTimeout(activity.timer);
    activity.controller.abort();
    setProviderActivityStatus('');
}

function startProviderActivity(projectId, idempotencyKey) {
    if (!document.getElementById('provider-activity-status')) return null;
    stopProviderActivity();
    const activity = { controller: new AbortController(), timer: null };
    activeProviderActivity = activity;
    const stillCurrent = () => activeProviderActivity === activity && projectId === selectedProjectId;
    const poll = async () => {
        if (!stillCurrent()) {
            stopProviderActivity(activity);
            return;
        }
        try {
            const response = await requestJson(`/api/projects/${projectId}/provider-activity`, {
                cache: 'no-store',
                headers: { 'X-AgileForge-Activity-Key': idempotencyKey },
                signal: activity.controller.signal,
            });
            if (!stillCurrent()) return;
            if (response.data?.project_id === projectId && response.data.settled === true) {
                stopProviderActivity(activity);
                return;
            }
            setProviderActivityStatus(providerActivityText(response.data, projectId));
        } catch (_error) {
            if (stillCurrent()) setProviderActivityStatus('Provider activity is temporarily unavailable.');
        } finally {
            if (stillCurrent()) activity.timer = window.setTimeout(poll, PROVIDER_ACTIVITY_INTERVAL_MS);
            else stopProviderActivity(activity);
        }
    };
    activity.timer = window.setTimeout(poll, PROVIDER_ACTIVITY_INTERVAL_MS);
    return activity;
}

window.addEventListener('pagehide', () => stopProviderActivity());

async function postAction(action, fields = {}, options = {}) {
    if (!action) throw new Error('This action is not available in the current lifecycle state.');
    const headers = { 'Content-Type': 'application/json' };
    if (options.expectedCandidate) {
        headers['X-AgileForge-Expected-Candidate'] = options.expectedCandidate;
    }
    if (options.expectedDecision) {
        headers['X-AgileForge-Expected-Decision'] = options.expectedDecision;
    }
    if (options.expectedInstance) {
        headers['X-AgileForge-Expected-Instance'] = options.expectedInstance;
    }
    if (options.expectedSource) {
        headers['X-AgileForge-Expected-Source'] = options.expectedSource;
    }
    const projectId = selectedProjectId;
    const payload = semanticMutationPayload(fields);
    const activity = PROVIDER_ACTION_ENDPOINTS.has(action.endpoint)
        ? startProviderActivity(projectId, payload.idempotency_key) : null;
    try {
        return await requestJson(`/api/projects/${projectId}/${action.endpoint}`, {
            method: 'POST',
            headers,
            body: JSON.stringify(payload),
        });
    } finally {
        stopProviderActivity(activity);
    }
}

function setDialogError(message) {
    const error = document.getElementById('human-action-error');
    if (!error) return;
    error.textContent = message;
    error.classList.toggle('hidden', !message);
}

function closeHumanDialog() {
    invalidateSprintRetryPreview();
    document.getElementById('human-action-dialog')?.close();
    pendingHumanAction = null;
    setDialogError('');
}

function captureAction(action) {
    if (!action?.request_kind || !action?.endpoint) return null;
    return { ...action };
}

function deliveryActionContainer(control) {
    return control?.closest?.('[data-delivery-generation-action]') ?? control;
}

function deliveryActionBindingElement(control) {
    const container = deliveryActionContainer(control);
    return container?.dataset?.deliveryActionNode ? container : control;
}

function deliveryActionElementMatches(element, action, requestKind) {
    const dataset = element?.dataset ?? {};
    const renderedRequestKind = dataset.deliveryGenerationAction
        ?? dataset.directAction;
    const hasInstance = dataset.deliveryActionHasInstance === 'true'
        || (
            dataset.deliveryActionHasInstance === undefined
            && typeof dataset.deliveryActionInstance === 'string'
        );
    const renderedInstance = hasInstance ? dataset.deliveryActionInstance : null;
    const renderedTransport = dataset.deliveryActionTransport ?? '';
    return renderedRequestKind === requestKind
        && dataset.deliveryActionNode === action?.node_id
        && renderedInstance === (action?.instance_key ?? null)
        && dataset.deliveryActionEndpoint === action?.endpoint
        && renderedTransport === (action?.transport ?? '');
}

function captureDeliveryActionBinding(state, control, requestKind) {
    const bindingElement = deliveryActionBindingElement(control);
    const matches = (Array.isArray(state?.actions) ? state.actions : []).filter(
        (action) => deliveryActionElementMatches(
            bindingElement,
            action,
            requestKind,
        ),
    );
    return matches.length === 1 ? captureAction(matches[0]) : null;
}

function captureSprintStartControlBinding(state, control) {
    const expected = sprintStartBinding(
        state?.sprintStatus?.data,
        state?.position,
        state?.actions,
    );
    const rendered = captureDeliveryActionBinding(state, control, 'start_sprint');
    return expected && rendered && deliveryActionsMatch(expected.action, rendered)
        ? expected
        : null;
}

function captureSprintRetryControlBinding(state, control) {
    const expected = sprintRetryActionBinding(
        state?.sprintStatus?.data,
        state?.position,
        state?.actions,
    );
    const rendered = captureDeliveryActionBinding(state, control, 'retry_sprint');
    return expected && rendered && deliveryActionsMatch(expected.action, rendered)
        ? expected
        : null;
}

function currentDeliveryActionContainers(action, requestKind) {
    const candidates = Array.from(document.querySelectorAll?.(
        `[data-delivery-generation-action="${requestKind}"]`,
    ) ?? []);
    const exact = candidates.find(
        (candidate) => deliveryActionElementMatches(candidate, action, requestKind),
    );
    return exact ? [exact] : [];
}

function deliveryActionsMatch(left, right) {
    return left?.node_id === right?.node_id
        && (left?.instance_key ?? null) === (right?.instance_key ?? null)
        && left?.request_kind === right?.request_kind
        && left?.endpoint === right?.endpoint
        && (left?.transport ?? '') === (right?.transport ?? '');
}

function sprintStartConfirmed(state, binding) {
    const status = state?.sprintStatus;
    const data = status?.kind === 'ready' ? status.data : null;
    if (binding?.kind === 'retry') {
        const retry = reviewObject(data?.current_retry);
        const start = reviewObject(data?.start);
        const retryStartStillAdvertised = (Array.isArray(state?.actions) ? state.actions : [])
            .some((action) => action?.request_kind === 'start_sprint_retry');
        const retryStartDecisionStillPresent = (
            Array.isArray(state?.position?.decisions) ? state.position.decisions : []
        ).some((decision) => (
            decision?.request_kind === 'start_sprint_retry'
            && decision?.reason_code === 'SPRINT_RETRY_READY_TO_START'
        ));
        return Boolean(
            data?.sprint?.sprint_id === binding.sprintId
            && data.sprint.status === 'completed'
            && ['active', 'completed'].includes(data.effective_status)
            && retry?.retry_attempt_id === binding.retryAttemptId
            && retry.ordinal === binding.ordinal
            && ['active', 'completed'].includes(retry.status)
            && retry.sprint_instance_key === binding.instanceKey
            && start?.retry_attempt_id === binding.retryAttemptId
            && isSha256Fingerprint(start.contract_fingerprint)
            && start.decision_fingerprint === binding.decisionFingerprint
            && typeof start.started_by === 'string'
            && start.started_by.trim()
            && typeof start.started_at === 'string'
            && start.started_at.trim()
            && !retryStartStillAdvertised
            && !retryStartDecisionStillPresent
        );
    }
    const sprint = data?.sprint;
    const plan = data?.accepted_plan;
    const start = data?.start;
    const startStillAdvertised = (Array.isArray(state?.actions) ? state.actions : [])
        .some((action) => action?.request_kind === 'start_sprint');
    const startDecisionStillPresent = (
        Array.isArray(state?.position?.decisions) ? state.position.decisions : []
    ).some((decision) => (
        decision?.request_kind === 'start_sprint'
        && decision.reason_code === 'SPRINT_READY_TO_START'
    ));
    return Boolean(
        sprint?.sprint_id === binding.sprintId
        && sprint.status === 'active'
        && plan?.sprint_id === binding.sprintId
        && plan.status === 'active'
        && plan.sprint_plan_artifact_id === binding.sprintPlanArtifactId
        && plan.sprint_plan_artifact_decision_id
            === binding.sprintPlanArtifactDecisionId
        && plan.plan_fingerprint === binding.planFingerprint
        && plan.candidate_set_fingerprint === binding.candidateSetFingerprint
        && plan.task_content_fingerprint === binding.taskContentFingerprint
        && start?.sprint_id === binding.sprintId
        && start.sprint_plan_artifact_id === binding.sprintPlanArtifactId
        && start.sprint_plan_artifact_decision_id
            === binding.sprintPlanArtifactDecisionId
        && start.plan_fingerprint === binding.planFingerprint
        && start.candidate_set_fingerprint === binding.candidateSetFingerprint
        && start.task_content_fingerprint === binding.taskContentFingerprint
        && !startStillAdvertised
        && !startDecisionStillPresent
    );
}

function captureBacklogCorrectionBinding(state, control) {
    const continuation = backlogFeedbackContinuationProjection(state);
    const correction = backlogCorrectionActionBinding(state, continuation);
    const binding = captureDeliveryActionBinding(state, control, 'record_backlog_draft');
    if (continuation.kind !== 'display' || correction.kind !== 'ready'
        || !binding || !deliveryActionsMatch(binding, correction.action)) {
        return null;
    }
    return {
        action: binding,
        backlogArtifactId: continuation.candidate.backlog_artifact_id,
        decisionFingerprint: continuation.decision.decision_fingerprint,
    };
}

function reapplyActiveBacklogCorrectionMutation() {
    const mutation = activeBacklogCorrectionMutation;
    if (!mutation) return;
    currentDeliveryActionContainers(mutation.action, 'record_backlog_draft').forEach((container) => {
        const control = container.querySelector?.('[data-direct-action="record_backlog_draft"]')
            ?? container;
        setDeliveryActionBusy(control, true, 'record_backlog_draft', true);
    });
}

function backlogPendingReview(state) {
    const backlog = reviewObject(state?.planningReviews?.backlog);
    return backlogPendingReviewIsValid(backlog) ? backlog : null;
}

function advertisedBacklogCorrectionAction(action) {
    return action?.node_id === 'backlog.generate'
        || action?.endpoint === 'backlog/generate'
        || action?.request_kind === 'record_backlog_draft';
}

function currentBacklogDecisions(state) {
    const decisions = state?.position?.decisions;
    return Array.isArray(decisions) ? decisions : null;
}

function hasCurrentFeedbackDecision(state, decisionFingerprint) {
    const decisions = currentBacklogDecisions(state);
    return decisions === null || decisions.some((decision) => (
        decision?.decision_fingerprint === decisionFingerprint
        || isBacklogFeedbackContinuationDecision(decision)
    ));
}

function hasAdvertisedBacklogCorrectionAction(state) {
    return !Array.isArray(state?.actions)
        || state.actions.some(advertisedBacklogCorrectionAction);
}

function validNonFeedbackBacklogState(state, mutation) {
    const backlog = reviewObject(state?.planningReviews?.backlog);
    return backlog !== null
        && Object.keys(backlog).length === 0
        && !hasCurrentFeedbackDecision(state, mutation.decisionFingerprint)
        && !hasAdvertisedBacklogCorrectionAction(state);
}

function exactBacklogPendingReferences(decision, candidate, specification, productGoal) {
    const references = Array.isArray(decision?.fact_references)
        ? decision.fact_references
        : null;
    const expected = {
        backlog: [candidate?.backlog_artifact_id, candidate?.artifact_fingerprint],
        specification: [specification?.spec_version_id, specification?.spec_hash],
        product_goal: [productGoal?.product_goal_artifact_id, productGoal?.product_goal_fingerprint],
    };
    if (!references || references.length !== Object.keys(expected).length
        || Object.values(expected).some(([id, fingerprint]) => !isConcreteReviewIdentity(id, fingerprint))) {
        return false;
    }
    return Object.entries(expected).every(([factType, [factId, fingerprint]]) => {
        const matches = references.filter((reference) => reference?.fact_type === factType);
        return matches.length === 1
            && isCanonicalFactReferenceId(matches[0].fact_id)
            && matches[0].fact_id === String(factId)
            && matches[0].fingerprint === fingerprint;
    });
}

function completeCorrectedBacklogCandidate(candidate, mutation) {
    return candidate !== null
        && Number.isInteger(candidate.backlog_artifact_id)
        && candidate.backlog_artifact_id > 0
        && typeof candidate.artifact_fingerprint === 'string'
        && Boolean(candidate.artifact_fingerprint.trim())
        && Number.isInteger(candidate.version_number)
        && candidate.version_number > 0
        && candidate.supersedes_backlog_artifact_id === mutation.backlogArtifactId
        && Array.isArray(candidate.backlog_items)
        && candidate.backlog_items.every((item) => reviewObject(item) !== null)
        && typeof candidate.is_complete === 'boolean'
        && Array.isArray(candidate.clarifying_questions);
}

function correctedPendingBacklogState(state, mutation) {
    const backlog = backlogPendingReview(state);
    const backlogReviewDecisions = currentBacklogDecisions(state)?.filter((decision) => (
        decision?.node_id === 'backlog.review'
        && decision.instance_key === null
        && decision.request_kind === 'decide_backlog'
    ));
    const pendingDecision = backlogReviewDecisions?.filter((decision) => (
        decision?.node_id === 'backlog.review'
        && decision.instance_key === null
        && decision.request_kind === 'decide_backlog'
        && decision.category === 'waiting'
        && decision.recommendation_kind === 'required'
        && decision.reason_code === 'BACKLOG_REVIEW_REQUIRED'
        && decision.decision_fingerprint === backlog?.binding?.decision_fingerprint
    ));
    const review = reviewObject(backlog?.review);
    const candidate = reviewObject(review?.candidate);
    const lineage = reviewObject(review?.lineage);
    const specification = reviewObject(lineage?.specification);
    const productGoal = reviewObject(lineage?.product_goal);
    return backlog !== null
        && Object.keys(backlog).length === 2
        && 'binding' in backlog
        && 'review' in backlog
        && review?.phase === 'backlog'
        && reviewObject(review?.review) !== null
        && review.review.state === 'pending'
        && completeCorrectedBacklogCandidate(candidate, mutation)
        && isConcreteReviewIdentity(specification?.spec_version_id, specification?.spec_hash)
        && isConcreteReviewIdentity(
            productGoal?.product_goal_artifact_id,
            productGoal?.product_goal_fingerprint,
        )
        && backlogReviewDecisions?.length === 1
        && pendingDecision?.length === 1
        && exactBacklogPendingReferences(
            pendingDecision[0],
            candidate,
            specification,
            productGoal,
        )
        && !hasCurrentFeedbackDecision(state, mutation.decisionFingerprint)
        && !hasAdvertisedBacklogCorrectionAction(state);
}

function reconcileBacklogCorrectionMutation(mutationAtStart) {
    if (!mutationAtStart
        || activeBacklogCorrectionMutation?.token !== mutationAtStart.token
        || activeBacklogCorrectionMutation.phase !== mutationAtStart.phase
        || mutationAtStart.phase === 'submitting') {
        return null;
    }
    const mutation = activeBacklogCorrectionMutation;
    const continuation = backlogFeedbackContinuationProjection(lifecycleState);
    const correction = backlogCorrectionActionBinding(lifecycleState, continuation);
    const correctedPending = correctedPendingBacklogState(lifecycleState, mutation);
    const completeContinuation = continuation.kind === 'display'
        && (continuation.mode === 'active'
            ? correction.kind === 'unavailable' && correction.reason === 'active'
            : correction.kind === 'ready');
    const qualifyingBacklogState = mutation.phase === 'recovering_failure'
        ? (completeContinuation || correctedPending || validNonFeedbackBacklogState(lifecycleState, mutation))
        : (correctedPending || validNonFeedbackBacklogState(lifecycleState, mutation));
    const focusMutation = qualifyingBacklogState && mutation.focusIntent
        ? { ...mutation }
        : null;
    if (qualifyingBacklogState) activeBacklogCorrectionMutation = null;
    return focusMutation;
}

function backlogCorrectionFocusSelector(state) {
    const backlog = reviewObject(state?.planningReviews?.backlog);
    if (backlogPendingReviewIsValid(backlog)) return '[data-planning-review-card="backlog"]';
    if (!backlog || (('binding' in backlog || 'review' in backlog) && !backlogPendingReviewIsValid(backlog))) {
        return '[data-backlog-feedback-projection-error="true"]';
    }
    const continuation = backlogFeedbackContinuationProjection(state);
    const correction = backlogCorrectionActionBinding(state, continuation);
    if (continuation.kind !== 'display' || correction.kind === 'error') {
        return '[data-backlog-feedback-projection-error="true"]';
    }
    if (continuation.mode === 'active') return '[data-backlog-feedback-continuation="true"]';
    if (correction.kind === 'ready') return '[data-backlog-correction-action="true"]:not([disabled])';
    return null;
}

function focusBacklogCorrectionTarget() {
    const selector = backlogCorrectionFocusSelector(lifecycleState);
    const target = selector ? document.querySelector(selector) : null;
    const fallback = selector === '[data-backlog-correction-action="true"]:not([disabled])'
        ? document.querySelector('[data-backlog-feedback-continuation="true"]')
        : null;
    (target ?? fallback)?.focus?.();
}

function consumeBacklogCorrectionFocus(mutation = activeBacklogCorrectionMutation) {
    if (!mutation?.focusIntent) return;
    focusBacklogCorrectionTarget();
    if (activeBacklogCorrectionMutation?.token === mutation.token) {
        activeBacklogCorrectionMutation = {
            ...activeBacklogCorrectionMutation,
            focusIntent: false,
        };
    }
}

function consumeBacklogFeedbackFocus() {
    if (!backlogFeedbackFocusIntent) return;
    focusBacklogCorrectionTarget();
    backlogFeedbackFocusIntent = false;
}

function reviewCandidateFingerprint(state, scope) {
    return {
        goal: state?.goal?.candidate?.fingerprint,
        specification: state?.specification?.candidate?.candidate_fingerprint,
        vision: state?.vision?.candidate?.review_fingerprint,
    }[scope] ?? null;
}

function captureReviewBinding(state, scope, decision) {
    const requestKind = {
        goal: 'decide_product_goal_review',
        specification: 'decide_specification',
        vision: 'decide_vision_review',
    }[scope];
    const action = captureAction(findAction(state?.actions, requestKind));
    const expectedCandidate = reviewCandidateFingerprint(state, scope);
    if (!action || typeof expectedCandidate !== 'string' || !expectedCandidate) return null;
    return {
        kind: 'review',
        scope,
        decision,
        action,
        expectedCandidate,
    };
}

function reviewSubmission(binding, rationale) {
    return {
        action: binding.action,
        expectedCandidate: binding.expectedCandidate,
        fields: {
            decision: binding.decision,
            rationale: rationale || 'Accepted in the dashboard.',
        },
    };
}

function capturePlanningReview(scope, index, decision) {
    const reviewState = lifecycleState.planningReviews ?? {};
    const selected = scope === 'story'
        ? reviewState.stories?.items?.[index]
        : {
            backlog: reviewState.backlog,
            roadmap: reviewState.roadmap,
            sprint: reviewState.sprintPlan,
        }[scope];
    return planningReviewBinding(selected, scope, decision);
}

function planningReviewBinding(selected, scope, decision) {
    const binding = selected?.binding;
    if (!binding?.decision_fingerprint) return null;
    if (scope === 'story' && decision === 'accepted' && !isStoryReviewAcceptable(selected?.review)) {
        return null;
    }
    let titleScope = scope === 'sprint' ? 'Sprint plan' : scope;
    let titleSuffix = '';
    if (scope === 'story') {
        const instanceKey = binding.instance_key ?? '';
        const pbiId = instanceKey.startsWith('backlog_item:')
            ? instanceKey.slice('backlog_item:'.length)
            : (instanceKey || null);
        const req = selected?.review?.lineage?.backlog_item?.requirement;
        if (pbiId) {
            titleScope = `Story review for ${pbiId}`;
            if (req) titleSuffix = `: ${req}`;
        }
    }
    const verb = decision === 'accepted' ? 'Accept' : decision === 'feedback' ? 'Request changes for' : 'Reject';
    const titlePrefix = scope === 'story' && binding.instance_key ? `${verb} ` : `${verb} this `;
    return {
        kind: 'planning-review',
        scope,
        decision,
        binding: { ...binding },
        endpoint: {
            backlog: 'backlog/decide',
            roadmap: 'roadmap/decide',
            story: 'story/decide',
            sprint: 'sprint/decide',
        }[scope],
        title: `${titlePrefix}${titleScope}${titleSuffix}`,
        description: 'Confirm the exact evidence shown above. A changed review must be loaded again.',
        label: 'Rationale',
        required: decision !== 'accepted',
        submitLabel: decision === 'accepted' ? 'Accept' : 'Submit',
    };
}

function openHumanDialog(config) {
    if (config.previewOwner !== activeSprintRetryPreview) invalidateSprintRetryPreview();
    pendingHumanAction = config;
    setText('human-action-kicker', config.kicker ?? 'Human decision');
    setText('human-action-title', config.title);
    setText('human-action-description', config.description);
    const retryDetails = document.getElementById('human-action-retry-details');
    if (retryDetails) {
        retryDetails.innerHTML = '';
        retryDetails.classList.add('hidden');
        if (config.retryPreview) {
            retryDetails.innerHTML = retryPreviewDialogMarkup(config.retryPreview);
            retryDetails.classList.remove('hidden');
        }
    }
    const rationaleGroup = document.getElementById('human-action-rationale-group');
    const rationale = document.getElementById('human-action-rationale');
    const rationaleLabel = document.getElementById('human-action-rationale-label');
    const pathGroup = document.getElementById('human-action-path-group');
    const path = document.getElementById('human-action-path');
    const isPath = config.field === 'path';
    const hideRationale = isPath || config.field === 'none' || config.hideRationale === true;
    if (rationaleGroup && rationale && rationaleLabel) {
        rationaleGroup.classList.toggle('hidden', hideRationale);
        rationale.required = !hideRationale && config.required !== false;
        rationale.value = '';
        rationaleLabel.textContent = config.label ?? 'Rationale';
    }
    if (pathGroup && path) {
        pathGroup.classList.toggle('hidden', !isPath);
        path.required = isPath;
        path.value = config.initialPath ?? '';
    }
    const submit = document.getElementById('human-action-submit');
    setText('human-action-submit', config.submitLabel ?? 'Confirm');
    if (submit) {
        submit.disabled = config.submitDisabled === true;
        if (config.submitDisabled === true) {
            submit.setAttribute('aria-disabled', 'true');
        } else {
            submit.removeAttribute('aria-disabled');
        }
        submit.removeAttribute('aria-busy');
    }
    setDialogError('');
    document.getElementById('human-action-dialog')?.showModal();
    window.setTimeout(() => (isPath ? path : hideRationale ? submit : rationale)?.focus(), 0);
}

function retryPreviewForScope(value, projectId, sprintId) {
    const preview = reviewObject(value);
    const blockers = Array.isArray(preview?.blockers) ? preview.blockers : null;
    const provenance = retryPreviewProvenance(preview?.repository_provenance);
    if (
        preview?.project_id !== projectId
        || preview.sprint_id !== sprintId
        || !positiveInteger(preview.next_ordinal)
        || preview.next_ordinal < 2
        || !Array.isArray(preview.story_ids)
        || !preview.story_ids.every(positiveInteger)
        || !Array.isArray(preview.task_ids)
        || !preview.task_ids.every(positiveInteger)
        || typeof preview.preserved_history !== 'string'
        || !preview.preserved_history.trim()
        || !isSha256Fingerprint(preview.expected_state_fingerprint)
        || provenance === null
        || blockers === null
        || !blockers.every((blocker) => (
            reviewObject(blocker) !== null
            && typeof blocker.code === 'string'
            && blocker.code.trim()
            && typeof blocker.reason === 'string'
            && blocker.reason.trim()
            && typeof blocker.subject_type === 'string'
            && blocker.subject_type.trim()
            && (blocker.subject_id === null || positiveInteger(blocker.subject_id))
        ))
    ) return null;
    return { ...preview, repositoryProvenance: provenance };
}

function retryPreviewProvenance(value) {
    if (value === null) return { state: 'unbound' };
    const provenance = reviewObject(value);
    if (provenance?.state === 'invalid' && positiveInteger(provenance.repository_binding_id)) {
        return {
            state: 'invalid',
            repositoryBindingId: provenance.repository_binding_id,
        };
    }
    if (
        provenance?.state !== 'bound'
        || !positiveInteger(provenance.repository_binding_id)
        || typeof provenance.worktree_path !== 'string'
        || !provenance.worktree_path.trim()
        || !(provenance.branch_name === null || (
            typeof provenance.branch_name === 'string' && provenance.branch_name.trim()
        ))
        || typeof provenance.head_sha !== 'string'
        || !provenance.head_sha.trim()
        || !isSha256Fingerprint(provenance.fingerprint)
    ) return null;
    return {
        state: 'bound',
        repositoryBindingId: provenance.repository_binding_id,
        worktreePath: provenance.worktree_path,
        branchName: provenance.branch_name,
        headSha: provenance.head_sha,
        fingerprint: provenance.fingerprint,
    };
}

function retryPreviewDescription(preview) {
    return `Sprint #${preview.sprint_id} will create Attempt ${preview.next_ordinal}. ${preview.preserved_history}`;
}

function retryPreviewDialogMarkup(preview) {
    const scopeItems = [
        ...preview.story_ids.map((storyId) => `Story #${storyId}`),
        ...preview.task_ids.map((taskId) => `Task #${taskId}`),
    ];
    const blockers = preview.blockers.map((blocker) => {
        const subject = blocker.subject_id === null
            ? `${blocker.subject_type}, no subject ID`
            : `${blocker.subject_type} #${blocker.subject_id}`;
        return `<li class="rounded border border-amber-200 bg-amber-50 px-3 py-2" data-sprint-retry-blocker="true">
            <strong>${escapeWorkflowText(blocker.code)}</strong>: ${escapeWorkflowText(blocker.reason)}
            <span class="text-slate-600">(${escapeWorkflowText(subject)})</span>
        </li>`;
    }).join('');
    const provenance = retryPreviewProvenanceMarkup(preview.repositoryProvenance);
    return `<ul class="space-y-1" aria-label="Retry scope">${scopeItems.map((item) => (
        `<li>${escapeWorkflowText(item)}</li>`
    )).join('')}</ul>${provenance}${blockers ? `<ul class="space-y-2" aria-label="Retry blockers">${blockers}</ul>` : ''}`;
}

function retryPreviewProvenanceMarkup(provenance) {
    if (provenance.state === 'unbound') {
        return `<section class="mt-3" aria-label="Repository provenance">
            <h3 class="font-medium text-slate-900">Repository provenance</h3>
            <p class="text-slate-600">No repository is currently bound to this Project.</p>
        </section>`;
    }
    if (provenance.state === 'invalid') {
        return `<section class="mt-3" aria-label="Repository provenance">
            <h3 class="font-medium text-slate-900">Repository provenance</h3>
            <p class="text-slate-600">Repository binding #${escapeWorkflowText(String(provenance.repositoryBindingId))} is unavailable.</p>
        </section>`;
    }
    const branch = provenance.branchName === null
        ? 'Detached HEAD (no branch)'
        : provenance.branchName;
    return `<section class="mt-3" aria-label="Repository provenance">
        <h3 class="font-medium text-slate-900">Repository provenance</h3>
        <dl class="mt-1 grid gap-x-3 gap-y-1 text-sm sm:grid-cols-[max-content_minmax(0,1fr)]">
            <dt class="font-medium text-slate-700">Binding ID</dt>
            <dd class="break-all">#${escapeWorkflowText(String(provenance.repositoryBindingId))}</dd>
            <dt class="font-medium text-slate-700">Worktree path</dt>
            <dd class="break-all">${escapeWorkflowText(provenance.worktreePath)}</dd>
            <dt class="font-medium text-slate-700">Branch</dt>
            <dd class="break-all">${escapeWorkflowText(branch)}</dd>
            <dt class="font-medium text-slate-700">HEAD</dt>
            <dd class="break-all">${escapeWorkflowText(provenance.headSha)}</dd>
            <dt class="font-medium text-slate-700">Binding fingerprint</dt>
            <dd class="break-all">${escapeWorkflowText(provenance.fingerprint)}</dd>
        </dl>
    </section>`;
}

function retryPreviewTarget(state, control) {
    const sprint = reviewObject(state?.sprintStatus?.data?.sprint);
    const sprintId = Number.parseInt(control?.dataset?.sprintRetryTarget ?? '', 10);
    if (
        state?.sprintStatus?.kind !== 'ready'
        || sprint?.status !== 'completed'
        || !positiveInteger(sprintId)
        || sprint.sprint_id !== sprintId
    ) return null;
    return { sprintId, binding: captureSprintRetryControlBinding(state, control) };
}

function retryBindingMatches(left, right) {
    return Boolean(
        left && right
        && left.decisionFingerprint === right.decisionFingerprint
        && left.sprintId === right.sprintId
        && left.instanceKey === right.instanceKey
        && deliveryActionsMatch(left.action, right.action)
    );
}

function sprintRetryConfirmed(state, mutation) {
    const data = state?.sprintStatus?.kind === 'ready'
        ? state.sprintStatus.data
        : null;
    const retry = reviewObject(data?.current_retry);
    const start = sprintStartBinding(data, state?.position, state?.actions);
    const forwardStart = reviewObject(data?.start);
    const exactRetry = Boolean(
        mutation?.retryAttemptId
        && data?.sprint?.sprint_id === mutation.sprintId
        && data.sprint.status === 'completed'
        && retry?.retry_attempt_id === mutation.retryAttemptId
        && retry.sprint_instance_key === `retry:${mutation.retryAttemptId}:sprint:${mutation.sprintId}`
        && data.effective_status === retry.status
    );
    if (!exactRetry) return false;
    if (['active', 'completed'].includes(retry.status)) {
        return Boolean(
            reviewObject(forwardStart)
            && forwardStart.retry_attempt_id === mutation.retryAttemptId
            && isSha256Fingerprint(forwardStart.contract_fingerprint)
            && isSha256Fingerprint(forwardStart.decision_fingerprint)
            && typeof forwardStart.started_by === 'string'
            && forwardStart.started_by.trim()
            && typeof forwardStart.started_at === 'string'
            && forwardStart.started_at.trim()
        );
    }
    return Boolean(
        retry.status === 'planned'
        && start?.kind === 'retry'
        && start.retryAttemptId === mutation.retryAttemptId
        && start.sprintId === mutation.sprintId
        && start.instanceKey === retry.sprint_instance_key
    );
}

function invalidateSprintRetryPreview(owner = null) {
    if (owner === null || activeSprintRetryPreview === owner) {
        activeSprintRetryPreview = null;
    }
}

function retryPreviewOwnerIsCurrent(owner, button) {
    if (
        activeSprintRetryPreview !== owner
        || selectedProjectId !== owner.projectId
        || activeSprintRetryMutation
        || activeCockpitAction
        || activeDeliveryUnreconciled
    ) return false;
    const currentTarget = retryPreviewTarget(lifecycleState, button);
    if (!currentTarget || currentTarget.sprintId !== owner.sprintId) return false;
    return owner.binding === null
        ? currentTarget.binding === null
        : retryBindingMatches(owner.binding, currentTarget.binding);
}

async function openSprintRetryPreview(button) {
    if (activeSprintRetryMutation || activeCockpitAction || activeDeliveryUnreconciled) return false;
    const projectId = selectedProjectId;
    const target = retryPreviewTarget(lifecycleState, button);
    if (!target) {
        setProjectError('This Sprint retry target changed. Reload and review the current Sprint.');
        return false;
    }
    const owner = {
        projectId,
        sprintId: target.sprintId,
        binding: target.binding,
    };
    activeSprintRetryPreview = owner;
    let payload;
    try {
        payload = await requestJson(
            `/api/projects/${projectId}/sprint/${target.sprintId}/retry-preview`,
        );
    } catch (error) {
        if (!retryPreviewOwnerIsCurrent(owner, button)) {
            invalidateSprintRetryPreview(owner);
            return false;
        }
        invalidateSprintRetryPreview(owner);
        setProjectError(error.message);
        return false;
    }
    if (!retryPreviewOwnerIsCurrent(owner, button)) {
        invalidateSprintRetryPreview(owner);
        return false;
    }
    const preview = retryPreviewForScope(payload?.data, projectId, target.sprintId);
    if (!preview) {
        invalidateSprintRetryPreview(owner);
        setProjectError('The retry preview did not match the selected Sprint. Reload and review it again.');
        return false;
    }
    const currentTarget = retryPreviewTarget(lifecycleState, button);
    if (!currentTarget || currentTarget.sprintId !== target.sprintId) {
        invalidateSprintRetryPreview(owner);
        return false;
    }
    const actionCurrent = target.binding === null
        ? currentTarget.binding === null
        : retryBindingMatches(target.binding, currentTarget.binding);
    if (!actionCurrent) {
        invalidateSprintRetryPreview(owner);
        return false;
    }
    const canConfirm = preview.blockers.length === 0 && currentTarget.binding !== null;
    openHumanDialog({
        previewOwner: owner,
        kind: 'sprint-retry',
        button,
        projectId,
        sprintId: target.sprintId,
        binding: currentTarget.binding,
        preview,
        title: `Retry Sprint #${target.sprintId}`,
        description: retryPreviewDescription(preview),
        retryPreview: preview,
        label: 'Retry rationale',
        required: true,
        submitLabel: 'Retry Sprint',
        submitDisabled: !canConfirm,
    });
    return true;
}

function setSprintRetryBusy(button, busy) {
    if (!button) return;
    button.disabled = busy;
    if (busy) {
        button.setAttribute('aria-disabled', 'true');
        button.setAttribute('aria-busy', 'true');
    } else {
        button.removeAttribute('aria-disabled');
        button.removeAttribute('aria-busy');
    }
    const label = button.querySelector?.('[data-sprint-retry-label="true"]');
    if (label) label.textContent = busy ? 'Retrying Sprint...' : 'Retry Sprint';
}

function reviewDialogCopy(scope, decision) {
    const subject = {
        goal: 'Product Goal',
        specification: 'Specification',
        vision: 'Project Vision',
    }[scope];
    if (decision === 'accepted') {
        return {
            title: `Accept ${subject}`,
            description: `Confirm that this exact ${subject} candidate should become current.`,
            required: false,
            submitLabel: 'Accept',
        };
    }
    if (decision === 'feedback') {
        return {
            title: `Give ${subject} feedback`,
            description: 'Record the specific change needed before another review.',
            required: true,
            submitLabel: 'Send feedback',
        };
    }
    return {
        title: `Reject ${subject}`,
        description: `Record why this exact ${subject} candidate cannot proceed.`,
        required: true,
        submitLabel: 'Reject',
    };
}

async function readPositionActions() {
    const payload = await requestJson(`/api/projects/${selectedProjectId}/position`);
    return {
        position: payload.data ?? {},
        actions: payload.actions ?? [],
    };
}

async function submitHumanAction() {
    if (!pendingHumanAction) return;
    if (activeSprintRetryMutation) return;
    if (activeCockpitAction || activeDeliveryUnreconciled) {
        throw new Error('An action is currently executing or awaiting reload. Wait for it to complete.');
    }
    const rationale = document.getElementById('human-action-rationale')?.value.trim() ?? '';
    const path = document.getElementById('human-action-path')?.value.trim() ?? '';
    const pending = pendingHumanAction;

    if (pending.submitDisabled === true) return;

    if (pending.required !== false && pending.field !== 'path' && !rationale) {
        throw new Error('Enter a rationale before continuing.');
    }
    if (pending.field === 'path' && !path) {
        throw new Error('Enter a local repository path.');
    }

    const isDelegatedAction = pending.kind === 'delivery-generation'
        || pending.kind === 'sprint-start'
        || pending.kind === 'sprint-retry';
    const humanToken = isDelegatedAction ? null : crypto.randomUUID();
    if (!isDelegatedAction) {
        setCockpitActionBusy(true, pending.kind, { token: humanToken });
    }
    let mutationCompleted = false;
    let loadSequence = 0;
    try {
        if (pending.kind === 'review') {
            const submission = reviewSubmission(pending, rationale);
            await postAction(submission.action, submission.fields, {
                expectedCandidate: submission.expectedCandidate,
            });
            mutationCompleted = true;
        } else if (pending.kind === 'planning-review') {
            document.querySelectorAll('[data-planning-review]').forEach((button) => {
                button.disabled = true;
            });
            try {
                await postAction(
                    { endpoint: pending.endpoint },
                    {
                        decision: pending.decision,
                        rationale: rationale || 'Accepted in the dashboard.',
                    },
                    {
                        expectedDecision: pending.binding.decision_fingerprint,
                        expectedInstance: pending.binding.instance_key,
                    },
                );
                mutationCompleted = true;
                if (pending.scope === 'backlog' && pending.decision === 'feedback') {
                    backlogFeedbackFocusIntent = true;
                }
            } catch (error) {
                closeHumanDialog();
                let refreshed = false;
                const planningRecoverySequence = dashboardLoadSequence + 1;
                try {
                    refreshed = await loadDashboard() === true;
                } catch (_loadError) {
                    refreshed = false;
                }
                if (!refreshed && !isDashboardReconciled(planningRecoverySequence)) {
                    activeDeliveryUnreconciled = true;
                }
                setProjectError(`This review changed. Review the current evidence again. ${error.message}`);
                return;
            }
        } else if (pending.kind === 'delivery-generation') {
            closeHumanDialog();
            await runDirectAction(
                pending.requestKind,
                pending.button,
                null,
                pending.fields ?? {},
            );
            return;
        } else if (pending.kind === 'sprint-start') {
            await runSprintStart(pending.binding, pending.button);
            return;
        } else if (pending.kind === 'sprint-retry') {
            await runSprintRetry(pending, rationale);
            return;
        } else if (pending.kind === 'goal-outcome') {
            const requestKind = pending.outcome === 'fulfilled'
                ? 'fulfill_product_goal'
                : 'abandon_product_goal';
            await postAction(findAction(lifecycleState.actions, requestKind), { rationale });
            mutationCompleted = true;
        } else if (pending.kind === 'repository') {
            await postAction({ endpoint: 'repository' }, { path });
            mutationCompleted = true;
        } else if (pending.kind === 'vision-revision') {
            await postAction(findAction(lifecycleState.actions, 'begin_vision_revision'), { reason: rationale });
            mutationCompleted = true;
        }
        closeHumanDialog();
        loadSequence = dashboardLoadSequence + 1;
        let refreshed = false;
        try {
            refreshed = await loadDashboard() === true;
        } catch (_loadError) {
            refreshed = false;
        }
        if (!refreshed && !isDashboardReconciled(loadSequence)) {
            activeDeliveryUnreconciled = true;
        }
    } catch (error) {
        if (mutationCompleted && !isDashboardReconciled(loadSequence)) {
            activeDeliveryUnreconciled = true;
        }
        throw error;
    } finally {
        if (!isDelegatedAction) {
            setCockpitActionBusy(false, pending.kind, { token: humanToken });
        }
    }
}

function retryDialogStillCurrent(pending) {
    return selectedProjectId === pending.projectId && pendingHumanAction === pending;
}

function completeSprintRetryReconciliation(token) {
    if (activeSprintRetryMutation?.token === token) activeSprintRetryMutation = null;
}

async function runSprintRetry(pending, rationale) {
    if (activeSprintRetryMutation || activeCockpitAction || activeDeliveryUnreconciled) return false;
    const currentTarget = retryPreviewTarget(lifecycleState, pending.button);
    const preview = retryPreviewForScope(pending.preview, pending.projectId, pending.sprintId);
    if (
        selectedProjectId !== pending.projectId
        || !currentTarget
        || currentTarget.sprintId !== pending.sprintId
        || !preview
        || preview.blockers.length !== 0
        || !retryBindingMatches(pending.binding, currentTarget.binding)
    ) {
        setProjectError('This Sprint retry changed. Reload and review the current preview.');
        return false;
    }
    const token = `dashboard-${crypto.randomUUID()}`;
    activeSprintRetryMutation = {
        token,
        projectId: pending.projectId,
        sprintId: pending.sprintId,
        binding: currentTarget.binding,
        phase: 'submitting',
    };
    setCockpitActionBusy(true, 'retry_sprint', {
        token,
        busyLabel: 'Retrying Sprint...',
    });
    setSprintRetryBusy(pending.button, true);
    const submit = document.getElementById('human-action-submit');
    if (submit) {
        submit.disabled = true;
        submit.setAttribute('aria-disabled', 'true');
        submit.setAttribute('aria-busy', 'true');
    }
    setProjectError('');
    try {
        const result = await postAction(
            currentTarget.binding.action,
            {
                sprint_id: pending.sprintId,
                confirm: true,
                expected_state_fingerprint: preview.expected_state_fingerprint,
                rationale,
                idempotency_key: token,
            },
            {
                expectedDecision: currentTarget.binding.decisionFingerprint,
                expectedInstance: currentTarget.binding.instanceKey,
            },
        );
        const retryAttemptId = result?.data?.output?.retry_attempt_id;
        if (!positiveInteger(retryAttemptId)) {
            activeDeliveryUnreconciled = true;
            throw new Error('Sprint retry was accepted, but the response did not identify its created attempt. Controls remain locked until a successful refresh.');
        }
        if (activeSprintRetryMutation?.token === token) {
            activeSprintRetryMutation = {
                ...activeSprintRetryMutation,
                retryAttemptId,
                phase: 'awaiting_authority',
            };
        }
        if (!retryDialogStillCurrent(pending)) {
            completeSprintRetryReconciliation(token);
            return false;
        }
        closeHumanDialog();
        const loadSequence = dashboardLoadSequence + 1;
        const refreshed = await loadDashboard();
        const mutation = {
            token,
            projectId: pending.projectId,
            sprintId: pending.sprintId,
            retryAttemptId,
        };
        if (
            (refreshed !== true && !isDashboardReconciled(loadSequence))
            || !sprintRetryConfirmed(lifecycleState, mutation)
        ) {
            activeDeliveryUnreconciled = true;
            throw new Error('Sprint retry was accepted, but the authoritative status did not confirm its exact created attempt. Controls remain locked until a successful refresh.');
        }
        completeSprintRetryReconciliation(token);
        return true;
    } catch (error) {
        if (error.status === 409 && retryDialogStillCurrent(pending)) {
            completeSprintRetryReconciliation(token);
            setSprintRetryBusy(pending.button, false);
            setCockpitActionBusy(false, 'retry_sprint', { token });
            await openSprintRetryPreview(pending.button);
            return false;
        }
        throw error;
    } finally {
        if (
            activeSprintRetryMutation?.token === token
            && activeSprintRetryMutation.phase !== 'awaiting_authority'
        ) {
            activeSprintRetryMutation = null;
            setSprintRetryBusy(pending.button, false);
        }
        if (submit && retryDialogStillCurrent(pending)) {
            submit.removeAttribute('aria-busy');
        }
        setCockpitActionBusy(false, 'retry_sprint', { token });
    }
}

async function runBacklogCorrection(binding, button) {
    if (activeBacklogCorrectionMutation || activeCockpitAction || activeDeliveryUnreconciled) return false;
    const token = crypto.randomUUID();
    let mutationCompleted = false;
    let loadSequence = 0;
    activeBacklogCorrectionMutation = {
        token,
        phase: 'submitting',
        action: binding.action,
        backlogArtifactId: binding.backlogArtifactId,
        decisionFingerprint: binding.decisionFingerprint,
        focusIntent: true,
    };
    setDeliveryActionBusy(button, true, 'record_backlog_draft', true);
    setCockpitActionBusy(true, 'record_backlog_draft', { token, busyLabel: 'Correcting Backlog...' });
    setProjectError('');
    try {
        await postAction(binding.action);
        mutationCompleted = true;
        if (activeBacklogCorrectionMutation?.token === token
            && activeBacklogCorrectionMutation.phase === 'submitting') {
            activeBacklogCorrectionMutation = {
                ...activeBacklogCorrectionMutation,
                phase: 'awaiting_authority',
            };
            renderDashboard();
        }
        loadSequence = dashboardLoadSequence + 1;
        const refreshed = await loadDashboard();
        if (refreshed !== true && !isDashboardReconciled(loadSequence)) {
            activeDeliveryUnreconciled = true;
            throw new Error(
                'The Backlog correction was accepted, but the current project projection could not be reloaded. Controls remain locked until a successful refresh.',
            );
        }
        if (activeBacklogCorrectionMutation?.token === token) {
            activeDeliveryUnreconciled = true;
            throw new Error(
                'The Backlog correction was accepted, but the current project projection did not confirm the result. Controls remain locked until a successful refresh.',
            );
        }
    } catch (error) {
        if (mutationCompleted && !isDashboardReconciled(loadSequence)) {
            activeDeliveryUnreconciled = true;
        }
        if (!mutationCompleted
            && activeBacklogCorrectionMutation?.token === token
            && activeBacklogCorrectionMutation.phase === 'submitting') {
            activeBacklogCorrectionMutation = {
                ...activeBacklogCorrectionMutation,
                phase: 'recovering_failure',
            };
            renderDashboard();
            let recovered = false;
            const recoverySequence = dashboardLoadSequence + 1;
            try {
                recovered = await loadDashboard() === true;
            } catch (_loadError) {
                recovered = false;
            }
            if (!recovered && !isDashboardReconciled(recoverySequence)) {
                activeDeliveryUnreconciled = true;
            }
        }
        const localMessage = error.message;
        const currentControls = currentDeliveryActionContainers(
            binding.action,
            'record_backlog_draft',
        );
        setProjectError(localMessage);
        (currentControls.length ? currentControls : [button]).forEach(
            (control) => setDeliveryActionStatus(control, localMessage),
        );
    } finally {
        if (activeBacklogCorrectionMutation?.token === token) {
            reapplyActiveBacklogCorrectionMutation();
        }
        setCockpitActionBusy(false, 'record_backlog_draft', { token });
    }
    return true;
}

function sprintStartBindingsMatch(left, right) {
    if (!left || !right || left.kind !== right.kind) return false;
    if (left.kind === 'retry') {
        return left.decisionFingerprint === right.decisionFingerprint
            && left.sprintId === right.sprintId
            && left.retryAttemptId === right.retryAttemptId
            && left.ordinal === right.ordinal
            && left.instanceKey === right.instanceKey
            && deliveryActionsMatch(left.action, right.action);
    }
    return Boolean(
        left.decisionFingerprint === right.decisionFingerprint
        && left.sprintId === right.sprintId
        && left.sprintPlanArtifactId === right.sprintPlanArtifactId
        && left.sprintPlanArtifactDecisionId === right.sprintPlanArtifactDecisionId
        && left.planFingerprint === right.planFingerprint
        && left.candidateSetFingerprint === right.candidateSetFingerprint
        && left.taskContentFingerprint === right.taskContentFingerprint
    );
}

function completeSprintStartReconciliation(token) {
    if (activeSprintMutation?.token === token) activeSprintMutation = null;
    sprintStartRetry = null;
    closeHumanDialog();
    renderDashboard();
}

async function runSprintStart(binding, button) {
    if (activeSprintMutation || activeCockpitAction || activeDeliveryUnreconciled) return false;
    const token = sprintStartBindingsMatch(sprintStartRetry?.binding, binding)
        ? sprintStartRetry.token
        : `dashboard-${crypto.randomUUID()}`;
    sprintStartRetry = null;
    let mutationCompleted = false;
    let loadSequence = 0;
    activeSprintMutation = { token, binding, phase: 'submitting' };
    button.disabled = true;
    button.setAttribute('aria-disabled', 'true');
    button.setAttribute('aria-busy', 'true');
    const label = button.querySelector?.('[data-sprint-start-label="true"]');
    if (label) label.textContent = 'Starting Sprint...';
    setProjectError('');
    setCockpitActionBusy(true, 'start_sprint', { token, busyLabel: 'Starting Sprint...' });
    try {
        await postAction(
            binding.action,
            binding.kind === 'retry'
                ? { idempotency_key: token, instance_key: binding.instanceKey }
                : { idempotency_key: token },
            {
                expectedDecision: binding.decisionFingerprint,
                ...(binding.kind === 'retry' ? { expectedInstance: binding.instanceKey } : {}),
            },
        );
        mutationCompleted = true;
        if (activeSprintMutation?.token === token) {
            activeSprintMutation = { ...activeSprintMutation, phase: 'awaiting_authority' };
        }
        loadSequence = dashboardLoadSequence + 1;
        const refreshed = await loadDashboard();
        if ((refreshed !== true && !isDashboardReconciled(loadSequence)) || !sprintStartConfirmed(lifecycleState, binding)) {
            activeDeliveryUnreconciled = true;
            throw new Error(
                'Sprint start was accepted, but the authoritative status did not confirm the same Sprint as active. Controls remain locked until a successful refresh.',
            );
        }
        completeSprintStartReconciliation(token);
        return true;
    } catch (error) {
        if (mutationCompleted && !isDashboardReconciled(loadSequence)) {
            activeDeliveryUnreconciled = true;
        }
        if (!mutationCompleted && activeSprintMutation?.token === token) {
            activeSprintMutation = { ...activeSprintMutation, phase: 'reconciling' };
            let refreshed = false;
            const recoverySequence = dashboardLoadSequence + 1;
            try {
                refreshed = await loadDashboard() === true;
            } catch (_loadError) {
                refreshed = false;
            }
            if (!refreshed && !isDashboardReconciled(recoverySequence)) {
                activeDeliveryUnreconciled = true;
            }
            if (refreshed && sprintStartConfirmed(lifecycleState, binding)) {
                completeSprintStartReconciliation(token);
                return true;
            }
            const current = refreshed
                ? sprintStartBinding(
                    lifecycleState?.sprintStatus?.data,
                    lifecycleState?.position,
                    lifecycleState?.actions,
                )
                : null;
            if (current) {
                if (sprintStartBindingsMatch(current, binding)) {
                    sprintStartRetry = { token, binding };
                }
                if (activeSprintMutation?.token === token) activeSprintMutation = null;
                renderDashboard();
                throw new Error(
                    `Sprint start was not confirmed. Review the current Sprint and retry. ${error.message}`,
                );
            }
        }
        throw error;
    } finally {
        setCockpitActionBusy(false, 'start_sprint', { token });
    }
}

async function runDirectAction(requestKind, button, fallbackEndpoint = null, fields = {}, outcomeHooks = null) {
    if (button.disabled || activeCockpitAction || activeDeliveryUnreconciled) return false;
    const projectedAction = findAction(lifecycleState.actions, requestKind);
    if (projectedAction?.availability === 'locked') {
        button.disabled = true;
        setProjectError('This action is currently unavailable. Reload after its requirements are satisfied.');
        return false;
    }
    if (requestKind === 'record_backlog_draft' && activeBacklogCorrectionMutation) return false;
    const backlogCorrection = requestKind === 'record_backlog_draft'
        ? captureBacklogCorrectionBinding(lifecycleState, button)
        : null;
    if (backlogCorrection) return runBacklogCorrection(backlogCorrection, button);
    const isSpecificationStructuring = requestKind === 'structure_specification';
    if (isSpecificationStructuring && activeSpecificationMutation) return false;
    const isDeliveryGeneration = Boolean(DELIVERY_ACTION_CONFIG[requestKind]);
    const actionToken = crypto.randomUUID();
    const setBusy = (targetButton, busy) => {
        if (isSpecificationStructuring) {
            setSpecificationStructuringBusy(targetButton, busy);
        } else if (isDeliveryGeneration) {
            setDeliveryActionBusy(targetButton, busy, requestKind);
        } else {
            setSpecificationContinuationBusy(targetButton, busy);
        }
        setCockpitActionBusy(busy, requestKind, { token: actionToken });
    };
    let specificationBinding = null;
    let specificationMutationToken = null;
    let deliveryBinding = null;
    let deliveryReconciled = false;
    let mutationCompleted = false;
    let loadSequence = 0;
    setBusy(button, true);
    setProjectError('');
    try {
        if (isSpecificationStructuring) {
            const binding = captureSpecificationStructuringBinding(lifecycleState);
            if (!binding) {
                throw new Error(
                    'This Specification action changed. Refresh and choose from the current source state.',
                );
            }
            specificationBinding = binding;
            specificationMutationToken = crypto.randomUUID();
            activeSpecificationMutation = {
                token: specificationMutationToken,
                kind: 'structuring',
            };
            await postAction(
                binding.action,
                {},
                { expectedDecision: binding.expectedDecision },
            );
            mutationCompleted = true;
        } else if (isDeliveryGeneration) {
            const binding = captureDeliveryActionBinding(
                lifecycleState,
                button,
                requestKind,
            );
            if (!binding) {
                throw new Error(
                    'This delivery action changed. Refresh and choose a current action.',
                );
            }
            deliveryBinding = binding;
            const deliveryFields = { ...fields };
            if (requestKind === 'record_sprint_plan') {
                Object.assign(
                    deliveryFields,
                    sprintCapacityFields(lifecycleState, fields.max_story_points),
                );
                const candidateIds = sprintGenerationCandidateIds(lifecycleState);
                if (candidateIds === null) {
                    throw new Error(
                        'Sprint candidate projection changed. Reload and choose the current candidates.',
                    );
                }
                deliveryFields.selected_story_ids = candidateIds;
            }
            if (binding.instance_key !== null && binding.instance_key !== undefined) {
                deliveryFields.instance_key = binding.instance_key;
            }
            let deliveryOptions = {};
            if (requestKind === 'record_story_draft') {
                const details = deliveryGenerationActionDetails(
                    binding,
                    lifecycleState.position,
                    lifecycleState.planningReviews,
                    lifecycleState,
                );
                if (!details) {
                    throw new Error(
                        'This Story action changed. Reload and choose a current action.',
                    );
                }
                if (details.correctionBinding) {
                    deliveryFields.accepted_story_artifact_id = (
                        details.correctionBinding.acceptedStoryArtifactId
                    );
                    deliveryFields.accepted_story_artifact_fingerprint = (
                        details.correctionBinding.acceptedStoryArtifactFingerprint
                    );
                    deliveryOptions = {
                        expectedDecision: details.correctionBinding.expectedDecision,
                    };
                }
            }
            await postAction(binding, deliveryFields, deliveryOptions);
            mutationCompleted = true;
        } else {
            const action = findAction(lifecycleState.actions, requestKind)
                ?? (fallbackEndpoint ? { endpoint: fallbackEndpoint } : null);
            await postAction(action);
            mutationCompleted = true;
        }
        loadSequence = dashboardLoadSequence + 1;
        let refreshed = false;
        try {
            refreshed = await loadDashboard() === true;
        } catch (loadError) {
            refreshed = false;
            throw loadError;
        }
        if (!refreshed && !isDashboardReconciled(loadSequence)) {
            activeDeliveryUnreconciled = true;
        }
        if (isDeliveryGeneration) {
            deliveryReconciled = refreshed || isDashboardReconciled(loadSequence);
            if (!deliveryReconciled) {
                activeDeliveryUnreconciled = true;
                throw new Error(
                    'The dashboard reload was superseded before current delivery actions were confirmed.',
                );
            }
        }
        if (outcomeHooks) {
            if (refreshed || isDashboardReconciled(loadSequence)) outcomeHooks.onReconciled?.();
            else outcomeHooks.onFailure?.({ mutationCompleted, reconciled: false });
        }
    } catch (error) {
        if (mutationCompleted && !isDashboardReconciled(loadSequence)) {
            activeDeliveryUnreconciled = true;
        }
        if (isSpecificationStructuring) {
            let refreshed = false;
            if (!mutationCompleted) {
                const recoverySequence = dashboardLoadSequence + 1;
                try {
                    refreshed = await loadDashboard() === true;
                } catch (_loadError) {
                    refreshed = false;
                }
                if (!refreshed && !isDashboardReconciled(recoverySequence)) {
                    activeDeliveryUnreconciled = true;
                }
            }
            const currentButton = document.querySelector?.(
                '[data-direct-action="structure_specification"]',
            ) ?? button;
            const localMessage = mutationCompleted
                ? `Specification structuring completed, but the dashboard could not reload. ${error.message}`
                : specificationStructuringFailureMessage(
                    specificationBinding,
                    error,
                    refreshed,
                );
            setProjectError(error.message);
            setSpecificationStructuringStatus(currentButton, localMessage);
        } else if (isDeliveryGeneration) {
            if (!mutationCompleted) {
                const recoverySequence = dashboardLoadSequence + 1;
                try {
                    deliveryReconciled = await loadDashboard() === true;
                } catch (_loadError) {
                    deliveryReconciled = false;
                }
                if (!deliveryReconciled && !isDashboardReconciled(recoverySequence)) {
                    activeDeliveryUnreconciled = true;
                }
            } else if (!deliveryReconciled && !isDashboardReconciled(loadSequence)) {
                activeDeliveryUnreconciled = true;
            }
            const localMessage = mutationCompleted
                ? `Delivery generation completed, but the dashboard could not reload. ${error.message}`
                : (requestKind === 'record_sprint_plan'
                    && error.code === 'SPRINT_CAPACITY_REQUIRED'
                    ? 'Enter a positive Maximum story points value before generating a Sprint plan.'
                    : error.message);
            const currentControls = currentDeliveryActionContainers(
                deliveryBinding,
                requestKind,
            );
            setProjectError(localMessage);
            (currentControls.length ? currentControls : [button]).forEach(
                (control) => setDeliveryActionStatus(control, localMessage),
            );
        } else {
            if (outcomeHooks) outcomeHooks.onFailure?.({ mutationCompleted, reconciled: isDashboardReconciled(loadSequence), error });
            else setProjectError(error.message);
            return true;
        }
    } finally {
        if (isSpecificationStructuring) {
            if (activeSpecificationMutation?.token === specificationMutationToken) {
                activeSpecificationMutation = null;
            }
            const currentButton = document.querySelector?.(
                '[data-direct-action="structure_specification"]',
            ) ?? button;
            if (activeDeliveryUnreconciled) {
                currentButton.disabled = true;
            } else {
                setSpecificationStructuringBusy(currentButton, false);
            }
        } else if (isDeliveryGeneration && !deliveryReconciled) {
            setDeliveryActionBusy(button, false, requestKind, true);
        } else if (activeDeliveryUnreconciled) {
            button.disabled = true;
        } else {
            setBusy(button, false);
        }
        setCockpitActionBusy(false, requestKind, { token: actionToken });
    }
    return true;
}

function setDeliveryActionStatus(control, message) {
    const action = deliveryActionContainer(control);
    const status = action?.querySelector?.('[data-delivery-action-status="true"]');
    if (!status) return;
    status.textContent = message;
    status.hidden = !message;
}

function setDeliveryActionBusy(control, busy, requestKind, keepDisabled = false) {
    const action = deliveryActionContainer(control);
    const controls = action?.querySelectorAll?.(
        'button, input, textarea, select',
    ) ?? [control];
    Array.from(controls).forEach((item) => {
        if (item) item.disabled = busy || keepDisabled;
    });
    if (action?.dataset) {
        if (busy) {
            action.dataset.submitting = 'true';
        } else {
            delete action.dataset.submitting;
        }
    }
    const config = DELIVERY_ACTION_CONFIG[requestKind];
    const label = action?.querySelector?.('[data-delivery-action-label="true"]')
        ?? control?.querySelector?.('[data-delivery-action-label="true"]');
    if (busy) {
        control?.setAttribute?.('aria-busy', 'true');
        let busyText = config?.busyLabel ?? 'Generating...';
        if (requestKind === 'record_backlog_draft'
            && (label?.textContent ?? '').startsWith('Regenerate Backlog from feedback')) {
            busyText = 'Regenerating Backlog from feedback...';
        }
        if (requestKind === 'record_story_draft') {
            const instance = action?.dataset?.deliveryActionInstance
                ?? control?.dataset?.deliveryActionInstance;
            const pbiId = instance?.startsWith('backlog_item:')
                ? instance.slice('backlog_item:'.length)
                : (instance || null);
            if (pbiId) {
                const idleText = label?.textContent ?? '';
                const isRevision = idleText.startsWith('Revise');
                const isCorrection = idleText.startsWith('Correct');
                const verb = isRevision ? 'Revising' : isCorrection ? 'Correcting' : 'Generating';
                busyText = `${verb} Stories for ${pbiId}...`;
            }
        }
        if (label) {
            label.dataset.idleLabel = label.textContent;
            label.textContent = busyText;
        }
        setDeliveryActionStatus(
            control,
            busyText,
        );
        return;
    }
    control?.removeAttribute?.('aria-busy');
    if (label?.dataset?.idleLabel) {
        label.textContent = label.dataset.idleLabel;
        delete label.dataset.idleLabel;
    }
}

function specificationStructuringFailureMessage(binding, error, refreshed) {
    const terminalCodes = new Set([
        'SPECIFICATION_PRODUCER_FAILED',
        'INVALID_SPECIFICATION_PAYLOAD',
        'UNSUPPORTED_SPECIFICATION_SCHEMA',
        'SPECIFICATION_OUTPUT_INCOMPLETE',
    ]);
    const terminalFailure = error?.status === 409 && terminalCodes.has(error?.code);
    if (!terminalFailure) {
        const nextStep = refreshed
            ? 'The dashboard was refreshed. Verify the current candidate before retrying.'
            : 'Refresh the dashboard and verify the current candidate before retrying.';
        return `Specification structuring outcome is uncertain. ${error.message} ${nextStep}`;
    }
    const currentState = binding?.mode === 'same-source-feedback'
        ? 'The prior candidate and Feedback remain current.'
        : 'The registered source remains current.';
    return `Specification structuring failed. ${error.message} No new candidate was produced. ${currentState}`;
}

function setSpecificationStructuringStatus(control, message) {
    const action = control?.closest?.(
        '[data-specification-structuring-action="true"]',
    );
    const status = action?.querySelector?.(
        '[data-specification-structuring-status="true"]',
    );
    if (!status) return;
    status.textContent = message;
    status.hidden = !message;
}

function setSpecificationStructuringBusy(control, busy) {
    setSpecificationContinuationBusy(control, busy);
    setSpecificationRevisionRegistrationBusy(control, busy);
    const label = control?.querySelector?.(
        '[data-specification-structuring-label="true"]',
    );
    if (busy) {
        control?.setAttribute?.('aria-busy', 'true');
        if (label) {
            label.dataset.idleLabel = label.textContent;
            label.textContent = 'Structuring Specification...';
        }
        setSpecificationStructuringStatus(
            control,
            'Structuring Specification...',
        );
        return;
    }
    control?.removeAttribute?.('aria-busy');
    if (label?.dataset?.idleLabel) {
        label.textContent = label.dataset.idleLabel;
        delete label.dataset.idleLabel;
    }
}

function setSpecificationContinuationBusy(control, busy) {
    const continuation = control?.closest?.(
        '[data-specification-feedback-continuation="true"]',
    );
    const controls = continuation?.querySelectorAll?.(
        'button, input, textarea, select',
    ) ?? [control];
    Array.from(controls).forEach((item) => {
        if (item) item.disabled = busy;
    });
}

function setSpecificationRevisionRegistrationBusy(control, busy) {
    const sourceState = control?.closest?.(
        '[data-specification-source-state="true"]',
    );
    const revision = sourceState?.querySelector?.(
        '[data-specification-revision-registration="true"]',
    );
    if (!revision) return;
    const controls = revision.querySelectorAll('button, input, textarea, select');
    Array.from(controls).forEach((item) => {
        if (item) item.disabled = busy;
    });
    if (busy) {
        revision.removeAttribute('open');
        revision.setAttribute('aria-disabled', 'true');
        revision.setAttribute('inert', '');
        return;
    }
    revision.removeAttribute('aria-disabled');
    revision.removeAttribute('inert');
}

function setSpecificationSourceRegistrationBusy(form, busy) {
    const panel = form?.closest?.('#specification-panel')
        ?? document.getElementById('specification-panel');
    const controls = panel?.querySelectorAll?.(
        '[data-specification-source-form="true"] button, [data-specification-source-form="true"] input, [data-specification-source-form="true"] textarea, [data-specification-source-form="true"] select, [data-direct-action="structure_specification"]',
    ) ?? [];
    Array.from(controls).forEach((control) => {
        const registrationLocked = control.closest?.('[data-specification-source-form="true"]')
            && findAction(lifecycleState.actions, 'register_specification_source')?.availability === 'locked';
        control.disabled = busy || Boolean(registrationLocked);
        control.toggleAttribute?.('aria-disabled', control.disabled);
    });
}

function reapplySpecificationSourceRecoveryFeedback() {
    const notice = specificationSourceRecoveryNotice();
    const region = document.querySelector('[data-repository-binding-recovery]');
    const feedback = region?.querySelector('[data-repository-recovery-feedback]');
    if (feedback && notice?.feedback) {
        feedback.textContent = notice.feedback;
        feedback.setAttribute('role', notice.feedbackError ? 'alert' : 'status');
    }
    const button = region?.querySelector('[data-repository-recovery-action="refresh"]');
    if (button) button.disabled = Boolean(activeSpecificationMutation || activeCockpitAction || activeDeliveryUnreconciled);
}

function setSpecificationSourceRecoveryFeedback(message, isError = false) {
    const notice = specificationSourceRecoveryNotice();
    if (!notice) return;
    specificationSourceRecoveries.set(selectedProjectId, { ...notice, feedback: message, feedbackError: isError });
    reapplySpecificationSourceRecoveryFeedback();
}

async function refreshSpecificationSourceRecovery(button) {
    const notice = specificationSourceRecoveryNotice();
    if (!notice || button.disabled || activeSpecificationMutation || activeCockpitAction || activeDeliveryUnreconciled) return;
    const projectId = selectedProjectId;
    captureWorkspaceRenderState();
    document.querySelectorAll('[data-specification-source-form="true"]').forEach((form) => {
        delete form.dataset.previewKey;
        delete form.dataset.previewFingerprint;
    });
    setSpecificationSourceRecoveryFeedback('Refreshing the repository binding. Your entered fields are retained.');
    const reconciled = () => {
        if (projectId !== selectedProjectId) return;
        specificationSourceRecoveries.delete(projectId);
        const form = document.querySelector('[data-specification-source-form="true"]');
        if (form) setSpecificationSourceRegistrationStatus(form, 'Repository binding refreshed. Check the selected package again, then retry registration. Your entered fields are retained.');
        const revision = document.querySelector('[data-specification-revision-registration="true"]');
        if (revision) {
            revision.open = true;
            captureWorkspaceRenderState();
        }
    };
    await runDirectAction('refresh_repository_binding', button, 'repository/refresh', {}, {
        onReconciled: reconciled,
        onFailure: ({ mutationCompleted, reconciled: confirmed }) => {
            if (projectId !== selectedProjectId) return;
            if (mutationCompleted && confirmed) { reconciled(); return; }
            const message = mutationCompleted
                ? 'Repository binding refresh completed, but the dashboard could not reload. Reload before checking or registering the source.'
                : 'Repository binding refresh failed. Your entered fields are retained. Try refreshing again.';
            setSpecificationSourceRecoveryFeedback(message, true);
            setProjectError(message);
        },
    });
    if (projectId === selectedProjectId) reapplySpecificationSourceRecoveryFeedback();
}

function setSpecificationSourceRegistrationStatus(form, message, isError = false) {
    const status = form?.querySelector?.('[data-specification-source-status="true"]');
    if (!status) return;
    status.textContent = message;
    status.classList?.toggle?.('text-red-700', isError);
    status.classList?.toggle?.('text-slate-700', !isError);
    status.setAttribute?.('role', isError ? 'alert' : 'status');
    status.setAttribute?.('aria-live', isError ? 'assertive' : 'polite');
    status.setAttribute?.('aria-atomic', 'true');
}

function specificationSourcePreviewKey(fields) {
    return JSON.stringify({
        source_path: fields.source_path,
        preparation_capability: fields.preparation_capability,
        adr_paths: fields.adr_paths,
    });
}

function specificationSourcePreviewMessage(preview) {
    const documents = Array.isArray(preview?.documents) ? preview.documents : [];
    const sizes = documents.map((document) => (
        `${document.relative_path}: ${document.byte_length} bytes`
    )).join('; ');
    return `Checked ${preview?.total_bytes ?? 0} bytes across ${documents.length} document(s). ${sizes} Limits: ${preview?.document_limit_bytes ?? 0} bytes per document and ${preview?.package_limit_bytes ?? 0} bytes for the complete package. No provider run was performed.`;
}

function reapplyActiveSpecificationMutation() {
    const mutation = activeSpecificationMutation;
    if (!mutation) return;
    if (mutation.kind === 'structuring') {
        const button = document.querySelector(
            '[data-direct-action="structure_specification"]',
        );
        if (button) setSpecificationStructuringBusy(button, true);
        return;
    }
    document.querySelectorAll('[data-specification-source-form="true"]').forEach(
        (form) => setSpecificationSourceRegistrationBusy(form, true),
    );
}

function installInteractions() {
    document.addEventListener('click', async (event) => {
        const previewButton = event.target?.closest?.(
            '[data-specification-source-preview="true"]',
        );
        if (!previewButton) return;
        const form = previewButton.closest?.('form[data-specification-source-form="true"]');
        if (!form || previewButton.disabled || form.dataset.previewing === 'true' || form.dataset.submitting === 'true'
            || activeSpecificationMutation || activeCockpitAction || activeDeliveryUnreconciled
            || !captureSpecificationSourceRegistrationBinding(lifecycleState)) return;
        const sourcePath = form.querySelector('[name="source_path"]')?.value ?? '';
        const preparationCapability = form.querySelector('[name="preparation_capability"]')?.value ?? '';
        const adrPaths = form.querySelector('[name="adr_paths"]')?.value ?? '';
        const submission = specificationSourceSubmission(
            lifecycleState.actions,
            sourcePath,
            preparationCapability,
            adrPaths,
        );
        if (!submission.fields.source_path || !submission.fields.preparation_capability) {
            setSpecificationSourceRegistrationStatus(
                form,
                'Enter a source path and select the preparation capability before checking sizes.',
                true,
            );
            return;
        }
        form.dataset.previewing = 'true';
        clearSpecificationSourceRecovery();
        previewButton.disabled = true;
        setSpecificationSourceRegistrationStatus(
            form,
            'Checking the selected package on the secure host. No provider run is performed.',
        );
        try {
            const response = await requestJson(
                `/api/projects/${selectedProjectId}/specifications/source/preview`,
                {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(submission.fields),
                },
            );
            form.dataset.previewKey = specificationSourcePreviewKey(submission.fields);
            if (!isSha256Fingerprint(response.data?.source_fingerprint)) {
                throw new Error('The secure host did not return a checked source identity. Check the package again.');
            }
            form.dataset.previewFingerprint = response.data.source_fingerprint;
            setSpecificationSourceRegistrationStatus(
                form,
                specificationSourcePreviewMessage(response.data),
            );
        } catch (error) {
            delete form.dataset.previewKey;
            delete form.dataset.previewFingerprint;
            const recovery = error.code === 'REPOSITORY_PROVENANCE_STALE'
                ? repositoryBindingRecoveryDisplay(error.previewRepositoryRecovery) : null;
            if (recovery) showSpecificationSourceRecovery(recovery, 'preview');
            else setSpecificationSourceRegistrationStatus(form, error.message, true);
        } finally {
            delete form.dataset.previewing;
            previewButton.disabled = findAction(lifecycleState.actions, 'register_specification_source')?.availability === 'locked';
        }
    });
    document.addEventListener('submit', async (event) => {
        const form = event.target;
        if (form?.dataset?.sprintPlanRetirementForm === 'true') {
            event.preventDefault();
            await submitSprintPlanRetirement(form);
            return;
        }
        if (form?.dataset?.workspaceScopedActionForm) {
            event.preventDefault();
            await submitWorkspaceScopedAction(form);
            return;
        }
        if (form?.dataset?.workspaceTaskCompletion === 'true') {
            event.preventDefault();
            await submitWorkspaceTaskCompletion(form);
            return;
        }
        if (form?.id === 'human-action-form') {
            event.preventDefault();
            if (activeCockpitAction || activeDeliveryUnreconciled) {
                setDialogError('An action is currently executing or awaiting reload. Wait for it to complete.');
                return;
            }
            const submit = document.getElementById('human-action-submit');
            if (submit) submit.disabled = true;
            try {
                await submitHumanAction();
            } catch (error) {
                setDialogError(error.message);
            } finally {
                if (submit) submit.disabled = false;
            }
            return;
        }
        if (form?.dataset?.specificationSourceForm === 'true') {
            event.preventDefault();
            if (form.dataset.submitting === 'true' || activeSpecificationMutation || activeCockpitAction || activeDeliveryUnreconciled) return;
            const binding = captureSpecificationSourceRegistrationBinding(
                lifecycleState,
            );
            if (!binding) {
                setProjectError(
                    'This Specification source choice changed. Refresh and choose from the current state.',
                );
                return;
            }
            const sourcePath = form.querySelector('[name="source_path"]')?.value ?? '';
            const preparationCapability = form.querySelector('[name="preparation_capability"]')?.value ?? '';
            const adrPaths = form.querySelector('[name="adr_paths"]')?.value ?? '';
            const submission = specificationSourceSubmission(
                [binding.action],
                sourcePath,
                preparationCapability,
                adrPaths,
            );
            if (!submission.fields.source_path) {
                setProjectError('Enter a repository-relative Specification source path.');
                return;
            }
            if (!submission.fields.preparation_capability) {
                setProjectError('Select the preparation capability that produced this source.');
                return;
            }
            if (
                form.dataset.previewKey
                !== specificationSourcePreviewKey(submission.fields)
                || !isSha256Fingerprint(form.dataset.previewFingerprint)
            ) {
                setSpecificationSourceRegistrationStatus(
                    form,
                    'Check the selected package before registration so AgileForge can show its exact sizes and limits.',
                    true,
                );
                return;
            }
            const submit = form.querySelector('button[type="submit"]');
            const registrationProjectId = selectedProjectId;
            const registrationRenderScope = workspaceRenderKey();
            form.dataset.submitting = 'true';
            clearSpecificationSourceRecovery();
            const specificationMutationToken = crypto.randomUUID();
            activeSpecificationMutation = {
                token: specificationMutationToken,
                kind: 'source-registration',
            };
            setSpecificationSourceRegistrationBusy(form, true);
            setSpecificationSourceRegistrationStatus(
                form,
                'Registering the checked source package. No provider run is performed.',
            );
            setCockpitActionBusy(
                true,
                'register_specification_source',
                { token: specificationMutationToken, busyLabel: 'Registering source...' },
            );
            setProjectError('');
            let mutationCompleted = false;
            let loadSequence = 0;
            try {
                await postAction(
                    submission.action,
                    submission.fields,
                    {
                        expectedDecision: binding.expectedDecision,
                        expectedSource: form.dataset.previewFingerprint,
                    },
                );
                mutationCompleted = true;
                loadSequence = dashboardLoadSequence + 1;
                let refreshed = false;
                let loadError = null;
                try {
                    refreshed = await loadDashboard() === true;
                } catch (_loadError) {
                    refreshed = false;
                    loadError = _loadError;
                }
                if (!refreshed && !isDashboardReconciled(loadSequence)) {
                    activeDeliveryUnreconciled = true;
                    if (loadError) throw loadError;
                }
                if ((refreshed || isDashboardReconciled(loadSequence)) && selectedProjectId === registrationProjectId) {
                    const revision = document.querySelector('[data-specification-revision-registration="true"]');
                    if (revision) revision.open = false;
                    for (const scope of new Set([registrationRenderScope, workspaceRenderKey()])) {
                        const memory = workspaceRenderMemory.get(scope);
                        if (memory) memory.disclosures = { ...memory.disclosures, 'specification-revision-registration': false };
                    }
                }
            } catch (error) {
                if (mutationCompleted && !isDashboardReconciled(loadSequence)) {
                    activeDeliveryUnreconciled = true;
                }
                const recovery = !mutationCompleted ? sourceRegistrationRecoveryFromError(error) : null;
                if (recovery) showSpecificationSourceRecovery(recovery, 'registration');
                else {
                    setProjectError(error.message);
                    setSpecificationSourceRegistrationStatus(form, error.message, true);
                }
            } finally {
                if (activeSpecificationMutation?.token === specificationMutationToken) {
                    activeSpecificationMutation = null;
                }
                delete form.dataset.submitting;
                const currentForm = document.querySelector(
                    'form[data-specification-source-form="true"]',
                ) ?? form;
                if (activeDeliveryUnreconciled) {
                    setSpecificationSourceRegistrationBusy(currentForm, true);
                    if (submit) submit.disabled = true;
                } else {
                    setSpecificationSourceRegistrationBusy(currentForm, false);
                    if (submit && currentForm === form) submit.disabled = findAction(lifecycleState.actions, 'register_specification_source')?.availability === 'locked';
                }
                setCockpitActionBusy(
                    false,
                    'register_specification_source',
                    { token: specificationMutationToken },
                );
                reapplySpecificationSourceRecoveryFeedback();
            }
            return;
        }
        const deliveryRequestKind = form?.dataset?.deliveryGenerationForm;
        if (DELIVERY_ACTION_CONFIG[deliveryRequestKind]) {
            event.preventDefault();
            if (form.dataset.submitting === 'true') return;
            const submit = form.querySelector('button[type="submit"]');
            if (!submit) return;
            const fields = {};
            if (deliveryRequestKind === 'record_sprint_plan') {
                const teamName = form.querySelector('[name="team_name"]');
                const maxStoryPoints = form.querySelector('[name="max_story_points"]');
                try {
                    Object.assign(fields, sprintTeamOverrideFields(teamName?.value));
                } catch (error) {
                    setProjectError(error.message);
                    return;
                }
                try {
                    Object.assign(
                        fields,
                        sprintCapacityFields(lifecycleState, maxStoryPoints?.value),
                    );
                } catch (error) {
                    setProjectError('Enter a positive whole-number Maximum story points value before generating a Sprint plan.');
                    syncSprintCapacityButton(form);
                    return;
                }
            }
            await runDirectAction(
                deliveryRequestKind,
                submit,
                null,
                fields,
            );
            return;
        }
        const scope = form?.dataset?.interviewScope;
        if (!scope) return;
        event.preventDefault();
        if (form.dataset.submitting === 'true' || activeCockpitAction || activeDeliveryUnreconciled) return;
        const textarea = document.getElementById(`${scope}-response`);
        const text = textarea?.value.trim() ?? '';
        if (!text) return;
        const requestKind = scope === 'vision'
            ? 'record_vision_interview_turn'
            : 'record_product_goal_interview_turn';
        const submit = form.querySelector('button[type="submit"]');
        const submitLabel = submit?.querySelector?.('[data-interview-submit-label]');
        const idleLabel = submitLabel?.textContent ?? 'Send response';
        form.dataset.submitting = 'true';
        if (submit) submit.disabled = true;
        submit?.setAttribute?.('aria-busy', 'true');
        if (submitLabel) submitLabel.textContent = 'Sending...';
        if (textarea) textarea.disabled = true;
        setProjectError('');
        setInterviewStatus(scope, '');
        const interviewToken = crypto.randomUUID();
        setCockpitActionBusy(true, requestKind, { token: interviewToken, busyLabel: 'Sending...' });
        let mutationCompleted = false;
        let loadSequence = 0;
        try {
            await postAction(findAction(lifecycleState.actions, requestKind), { text });
            mutationCompleted = true;
            loadSequence = dashboardLoadSequence + 1;
            let refreshed = false;
            let loadError = null;
            try {
                refreshed = await loadDashboard() === true;
            } catch (_loadError) {
                refreshed = false;
                loadError = _loadError;
            }
            if (!refreshed && !isDashboardReconciled(loadSequence)) {
                activeDeliveryUnreconciled = true;
                if (loadError) throw loadError;
            }
        } catch (error) {
            if (mutationCompleted && !isDashboardReconciled(loadSequence)) {
                activeDeliveryUnreconciled = true;
            }
            setProjectError(error.message);
            setInterviewStatus(scope, `Response was not sent. ${error.message}`);
        } finally {
            delete form.dataset.submitting;
            if (activeDeliveryUnreconciled) {
                if (submit) submit.disabled = true;
                if (textarea) textarea.disabled = true;
            } else {
                if (submit) submit.disabled = false;
                if (textarea) textarea.disabled = false;
            }
            submit?.removeAttribute?.('aria-busy');
            if (submitLabel) submitLabel.textContent = idleLabel;
            setCockpitActionBusy(false, requestKind, { token: interviewToken });
        }
    });

    document.addEventListener('input', (event) => {
        const form = event.target?.closest?.('[data-delivery-generation-form="record_sprint_plan"]');
        if (form && event.target.name === 'max_story_points') {
            syncSprintCapacityButton(form);
            refreshSprintCapacityFit(form);
        }
    });

    document.addEventListener('click', async (event) => {
        const workspaceTask = event.target?.closest?.('[data-workspace-task-select]');
        if (workspaceTask) {
            selectWorkspaceTask(Number.parseInt(workspaceTask.dataset.workspaceTaskId, 10), { focusRow: true });
            return;
        }
        const workspaceTab = event.target?.closest?.('[data-workspace-task-tab]');
        if (workspaceTab && workspaceView) {
            workspaceView = { ...workspaceView, tab: workspaceTab.dataset.workspaceTaskTab };
            persistWorkspaceHistory();
            renderDashboard();
            return;
        }
        const workspaceFilter = event.target?.closest?.('[data-workspace-task-filter]');
        if (workspaceFilter && workspaceView) {
            workspaceView = { ...workspaceView, filter: workspaceFilter.dataset.workspaceTaskFilter };
            persistWorkspaceHistory();
            renderDashboard();
            return;
        }
        const button = event.target.closest('button');
        if (!button) return;
        const fitForm = button.closest('[data-delivery-generation-form="record_sprint_plan"]');
        if (fitForm) {
            if (button.hasAttribute('data-apply-sprint-capacity-fit')) {
                await applySprintCapacityFit(fitForm);
                return;
            }
            if (button.hasAttribute('data-dismiss-sprint-capacity-fit')) {
                dismissSprintCapacityFit(fitForm);
                return;
            }
            if (button.hasAttribute('data-refresh-sprint-capacity-fit')) {
                refreshSprintCapacityFit(fitForm);
                return;
            }
        }
        if (button.dataset.reviewScope) {
            if (activeCockpitAction || activeDeliveryUnreconciled) return;
            const copy = reviewDialogCopy(button.dataset.reviewScope, button.dataset.reviewDecision);
            const binding = captureReviewBinding(
                lifecycleState,
                button.dataset.reviewScope,
                button.dataset.reviewDecision,
            );
            if (!binding) {
                setProjectError('This review changed. Refresh and review the current candidate.');
                return;
            }
            openHumanDialog({
                ...copy,
                ...binding,
            });
            return;
        }
        if (button.dataset.planningReview) {
            if (activeCockpitAction || activeDeliveryUnreconciled) return;
            const binding = capturePlanningReview(
                button.dataset.planningReview,
                Number.parseInt(button.dataset.reviewIndex ?? '0', 10),
                button.dataset.reviewDecision,
            );
            if (!binding) {
                setProjectError('This review changed. Refresh and review the current evidence.');
                return;
            }
            openHumanDialog(binding);
            return;
        }
        if (button.dataset.goalOutcome) {
            if (activeCockpitAction || activeDeliveryUnreconciled) return;
            const fulfilled = button.dataset.goalOutcome === 'fulfilled';
            openHumanDialog({
                kind: 'goal-outcome',
                outcome: button.dataset.goalOutcome,
                title: fulfilled ? 'Fulfill Product Goal' : 'Abandon Product Goal',
                description: fulfilled
                    ? 'Confirm that the observable Goal outcome has been achieved.'
                    : 'Confirm that work on this Goal should stop.',
                label: 'Outcome rationale',
                submitLabel: fulfilled ? 'Fulfill Goal' : 'Abandon Goal',
                required: true,
            });
            return;
        }
        if (button.dataset.repositoryAction === 'attach') {
            if (activeCockpitAction || activeDeliveryUnreconciled) return;
            openHumanDialog({
                kind: 'repository',
                field: 'path',
                title: lifecycleState.repository?.repository ? 'Replace repository' : 'Attach repository',
                description: 'Use the local Git worktree that provides context for this Project.',
                initialPath: lifecycleState.repository?.repository?.worktree_path ?? '',
                submitLabel: lifecycleState.repository?.repository ? 'Replace' : 'Attach',
            });
            return;
        }
        if (button.dataset.repositoryAction === 'refresh') {
            runDirectAction('refresh_repository_binding', button, 'repository/refresh');
            return;
        }
        if (button.dataset.repositoryRecoveryAction === 'refresh') {
            await refreshSpecificationSourceRecovery(button);
            return;
        }
        if (button.dataset.directAction === 'record_story_draft') {
            if (activeCockpitAction || activeDeliveryUnreconciled) return;
            const binding = captureDeliveryActionBinding(
                lifecycleState,
                button,
                'record_story_draft',
            );
            if (!binding) {
                setProjectError('This delivery action changed. Refresh and choose a current action.');
                return;
            }
            const details = deliveryGenerationActionDetails(
                binding,
                lifecycleState.position,
                lifecycleState.planningReviews,
                lifecycleState,
            );
            if (!details || !details.requirement) {
                setProjectError('Requirement summary unavailable for this Story action. Refresh the project state.');
                return;
            }
            openHumanDialog({
                kind: 'delivery-generation',
                requestKind: 'record_story_draft',
                button,
                binding,
                title: `${details.intentVerb} Stories for ${details.pbiId}`,
                description: `Confirm Story ${details.intentLabel.toLowerCase()} for ${details.pbiId}: ${details.requirement}`,
                submitLabel: `${details.intentVerb} Stories`,
                field: 'none',
                required: false,
                hideRationale: true,
            });
            return;
        }
        if (button.dataset.directAction === 'start_sprint') {
            if (activeCockpitAction || activeDeliveryUnreconciled) return;
            const binding = captureSprintStartControlBinding(lifecycleState, button);
            if (!binding) {
                setProjectError(
                    'This Sprint start action changed. Reload and review the current accepted Sprint.',
                );
                return;
            }
            openHumanDialog({
                kind: 'sprint-start',
                binding,
                button,
                title: binding.kind === 'retry'
                    ? `Start Sprint retry Attempt ${binding.ordinal}`
                    : `Start Sprint #${binding.sprintId}`,
                description: binding.kind === 'retry'
                    ? `Confirm starting Attempt ${binding.ordinal} for the exact scoped Sprint retry shown on this page.`
                    : 'Confirm starting the exact accepted Sprint plan shown on this page.',
                submitLabel: 'Start Sprint',
                field: 'none',
                required: false,
                hideRationale: true,
            });
            return;
        }
        if (button.dataset.directAction === 'retry_sprint') {
            await openSprintRetryPreview(button);
            return;
        }
        if (button.closest?.('[data-workspace-scoped-action]')) {
            await runWorkspaceScopedAction(button);
            return;
        }
        if (button.dataset.directAction) {
            runDirectAction(button.dataset.directAction, button);
            return;
        }
        if (button.dataset.storyStructuralReconcileId || button.dataset.storySelectionIntent) {
            if (activeStoryMutation || activeCockpitAction || activeDeliveryUnreconciled) return;
            const storyId = Number.parseInt(
                button.dataset.storyStructuralReconcileId || button.dataset.storySelectionId,
                10,
            );
            if (!Number.isInteger(storyId) || storyId <= 0) return;
            const intent = button.dataset.storySelectionIntent || null;
            const fingerprint = button.dataset.storySelectionFingerprint || null;
            if (intent && !isSha256Fingerprint(fingerprint)) {
                setProjectError('Story Sprint-selection state is unavailable. Reload the current project projection.');
                return;
            }
            const controls = Array.from(document.querySelectorAll('[data-story-selection-intent], [data-story-structural-reconcile-id]'));
            const controlStates = captureStoryControlStates(controls);
            const label = button.querySelector('[data-story-selection-label="true"], [data-story-reconcile-label="true"]');
            const idleLabel = label?.textContent ?? '';
            const payload = intent
                ? sprintSelectionMutationPayload(storyId, intent, fingerprint)
                : structuralEligibilityMutationPayload(storyId);
            const token = payload.idempotency_key;
            controls.forEach((control) => {
                control.disabled = true;
                control.setAttribute('aria-busy', 'true');
            });
            activeStoryMutation = {
                token,
                phase: 'submitting',
                payload,
                storyId,
                intent,
                fingerprint,
            };
            let refreshed = false;
            let mutationCompleted = false;
            let loadSequence = 0;
            setCockpitActionBusy(
                true,
                'story_mutation',
                { token, busyLabel: intent ? 'Saving selection...' : 'Running checks...' },
            );
            setProjectError('');
            try {
                if (intent) {
                    if (label) label.textContent = 'Saving selection...';
                    await postStorySelectionMutation(
                        selectedProjectId,
                        storyId,
                        intent,
                        fingerprint,
                        payload,
                    );
                    mutationCompleted = true;
                } else {
                    if (label) label.textContent = 'Running structural checks...';
                    const response = await requestJson(`/api/projects/${selectedProjectId}/story/structural-eligibility/reconcile`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify(payload),
                    });
                    if (response?.ok === false) {
                        const failure = response.errors?.[0];
                        throw new Error(failure?.message || 'Structural eligibility reconciliation was rejected.');
                    }
                    mutationCompleted = true;
                }
                if (
                    activeStoryMutation?.token === token
                    && activeStoryMutation.phase === 'submitting'
                ) {
                    activeStoryMutation = {
                        ...activeStoryMutation,
                        phase: 'awaiting_authority',
                    };
                    renderDashboard();
                }
                loadSequence = dashboardLoadSequence + 1;
                let loadError = null;
                try {
                    refreshed = await loadDashboard() === true;
                } catch (_loadError) {
                    refreshed = false;
                    loadError = _loadError;
                }
                if (!refreshed && !isDashboardReconciled(loadSequence)) {
                    activeDeliveryUnreconciled = true;
                    if (loadError) throw loadError;
                    throw new Error('The update was accepted, but the current project projection could not be reloaded. Controls remain locked until a successful refresh.');
                }
                focusStoryReadiness(storyId);
            } catch (error) {
                if (mutationCompleted && !isDashboardReconciled(loadSequence)) {
                    activeDeliveryUnreconciled = true;
                }
                setProjectError(error.message);
            } finally {
                if (!mutationCompleted && activeStoryMutation?.token === token) {
                    activeStoryMutation = null;
                    restoreStoryControlStates(controlStates);
                    if (label) label.textContent = idleLabel;
                }
                setCockpitActionBusy(false, 'story_mutation', { token });
            }
            return;
        }
        if (button.dataset.applyDependencies) {
            if (activeDependencyMutation || activeCockpitAction || activeDeliveryUnreconciled) return;
            const label = button.querySelector('[data-delivery-action-label="true"]');
            const idleLabel = label?.textContent ?? 'Confirm dependencies';
            const status = button.closest('[data-dependency-review-section]')?.querySelector('[data-delivery-action-status="true"]');
            let mutationCompleted = false;
            let loadSequence = 0;
            let refreshed = false;
            setProjectError('');
            const {
                scopeIds,
                scopeEdges,
                scopeFingerprint,
                isWellFormed,
            } = selectedScopeDependencies(
                lifecycleState.storyDependencies?.stories,
                lifecycleState.storyDependencies,
            );
            if (!isWellFormed || scopeIds.length === 0) {
                setProjectError('Current selected Story scope is unavailable.');
                return;
            }
            const payload = semanticMutationPayload({
                selected_story_ids: scopeIds,
                selected_scope_fingerprint: scopeFingerprint,
                reviewed_edges: scopeEdges.map(({
                    dependent_story_id,
                    prerequisite_story_id,
                    reason,
                }) => ({
                    dependent_story_id,
                    prerequisite_story_id,
                    reason,
                })),
            });
            const token = payload.idempotency_key;
            const controlState = captureStoryControlStates([button]);
            button.disabled = true;
            button.setAttribute('aria-disabled', 'true');
            button.setAttribute('aria-busy', 'true');
            if (label) label.textContent = 'Submitting...';
            if (status) {
                status.textContent = 'Dependency review is being submitted; controls remain locked.';
                status.hidden = false;
            }
            activeDependencyMutation = {
                token,
                phase: 'submitting',
                payload,
                button,
            };
            setCockpitActionBusy(
                true,
                'apply_story_dependencies',
                { token, busyLabel: 'Submitting...' },
            );
            try {
                await postStoryDependencyMutation(
                    selectedProjectId,
                    scopeIds,
                    scopeEdges,
                    scopeFingerprint,
                    payload,
                );
                mutationCompleted = true;
                if (
                    activeDependencyMutation?.token === token
                    && activeDependencyMutation.phase === 'submitting'
                ) {
                    activeDependencyMutation = {
                        ...activeDependencyMutation,
                        phase: 'awaiting_authority',
                    };
                    renderDashboard();
                }
                loadSequence = dashboardLoadSequence + 1;
                let loadError = null;
                try {
                    refreshed = await loadDashboard() === true;
                } catch (_loadError) {
                    refreshed = false;
                    loadError = _loadError;
                }
                if (!refreshed && !isDashboardReconciled(loadSequence)) {
                    activeDeliveryUnreconciled = true;
                    if (loadError) throw loadError;
                    throw new Error('The dependency review was accepted, but the current project projection could not be reloaded. Controls remain locked until a successful refresh.');
                }
            } catch (error) {
                if (mutationCompleted && !isDashboardReconciled(loadSequence)) {
                    activeDeliveryUnreconciled = true;
                }
                setProjectError(error.message);
                if (status) {
                    status.textContent = error.message;
                    status.hidden = false;
                }
            } finally {
                if (shouldUnlockDependencyMutation(mutationCompleted, refreshed || isDashboardReconciled(loadSequence))) {
                    restoreStoryControlStates(controlState);
                    if (label) label.textContent = idleLabel;
                    if (activeDependencyMutation?.token === token) {
                        activeDependencyMutation = null;
                        renderDashboard();
                    }
                }
                setCockpitActionBusy(false, 'apply_story_dependencies', { token });
            }
            return;
        }
        if (button.dataset.stageJump) {
            selectedStageTab = button.dataset.stageJump;
            const workspaceStage = workspaceStageForLegacy(button.dataset.stageJump);
            if (workspaceStage) selectWorkspaceStage(workspaceStage, { pushHistory: true });
            updateStageView(true);
            return;
        }
        if (button.dataset.visionRevision) {
            if (activeCockpitAction || activeDeliveryUnreconciled) return;
            openHumanDialog({
                kind: 'vision-revision',
                title: 'Revise Project Vision',
                description: 'Record why the accepted Vision needs a new revision.',
                label: 'Revision reason',
                submitLabel: 'Begin revision',
                required: true,
            });
        }
    });

    const navButtons = typeof document?.querySelectorAll === 'function'
        ? Array.from(document.querySelectorAll('.stage-nav-btn'))
        : [];
    navButtons.forEach((btn) => {
        btn.addEventListener('click', () => {
            const stage = btn.dataset.stage;
            if (stage) {
                selectedStageTab = stage;
                const workspaceStage = workspaceStageForLegacy(stage);
                if (workspaceStage) selectWorkspaceStage(workspaceStage, { pushHistory: true });
                updateStageView(true);
            }
        });
    });

    document.getElementById('cockpit-view-blockers-btn')?.addEventListener('click', () => {
        selectedStageTab = 'Stories';
        selectWorkspaceStage(7, { pushHistory: true });
        updateStageView(true);
    });

    document.addEventListener('change', (event) => {
        const selector = event.target?.closest?.('[data-workspace-sprint-select]');
        if (selector) selectWorkspaceSprint(Number.parseInt(selector.value, 10));
    });

    document.getElementById('human-action-cancel')?.addEventListener('click', closeHumanDialog);
    document.getElementById('human-action-close')?.addEventListener('click', closeHumanDialog);
    document.getElementById('human-action-dialog')?.addEventListener('close', () => {
        invalidateSprintRetryPreview();
        pendingHumanAction = null;
        setDialogError('');
    });
    document.getElementById('refresh-project')?.addEventListener('click', async (event) => {
        const button = event.currentTarget;
        const restoreFocus = document.activeElement === button;
        button.disabled = true;
        try {
            await loadDashboard();
        } catch (error) {
            setProjectError(error.message);
        } finally {
            button.disabled = false;
            if (restoreFocus && (!document.activeElement || document.activeElement === document.body)) {
                button.focus?.();
            }
        }
    });
}

window.addEventListener('DOMContentLoaded', async () => {
    const idValue = new URLSearchParams(window.location.search).get('id');
    selectedProjectId = Number.parseInt(idValue || '', 10);
    if (!Number.isInteger(selectedProjectId)) {
        window.location.href = '/dashboard';
        return;
    }
    installInteractions();
    const seededWorkspace = window.history.state?.agileForgeWorkspace;
    if (seededWorkspace && typeof AgileForgeWorkspace !== 'undefined') {
        workspaceView = { ...AgileForgeWorkspace.createView(), ...seededWorkspace };
    }
    setText('dashboard-refresh-time', 'Loading lifecycle; manual refresh required');
    renderWorkspaceMap();
    window.addEventListener('popstate', async (event) => {
        const restored = event.state?.agileForgeWorkspace;
        if (!restored || typeof AgileForgeWorkspace === 'undefined') return;
        captureWorkspaceRenderState();
        workspaceView = { ...AgileForgeWorkspace.createView(), ...restored };
        workspaceSprintStatus = null;
        workspaceTaskInventory = null;
        const restoredProjectId = selectedProjectId;
        renderDashboard();
        const refreshed = await refreshWorkspaceInventoryProjection();
        if (!refreshed || selectedProjectId !== restoredProjectId
            || workspaceView.sprintId !== restored.sprintId || workspaceView.taskId !== restored.taskId) return;
        renderDashboard();
        if (positiveInteger(workspaceView.taskId)) selectWorkspaceTask(workspaceView.taskId, { pushHistory: false, preserveStage: true });
    });
    try {
        await loadDashboard();
        if (positiveInteger(workspaceView?.taskId)) selectWorkspaceTask(workspaceView.taskId, { pushHistory: false, preserveStage: true });
        persistWorkspaceHistory({ replace: true });
    } catch (error) {
        setProjectError(error.message);
    }
});
