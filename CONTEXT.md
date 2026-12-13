# AgileForge Domain Language

## Project

The single durable aggregate that owns one product's Vision, Product Goals,
Specification, planning, and execution history.

Avoid: workflow session, graph cursor, repository row.

## Project Vision

The accepted enduring direction for a Project. A Vision may guide multiple
Product Goals and can be revised through an explicit reviewed revision.

Avoid: Product Goal, specification, feature request.

## Product Goal

One accepted valuable future state pursued under the current Vision. A Project
has at most one active Product Goal. The goal ends through an explicit fulfilled
or abandoned outcome.

Avoid: Sprint Goal, Backlog item, automatic completion.

## Discovery

Optional investigation performed through `grill-with-docs`, repository work,
research, interviews, or prototypes before an external agent runs `to-spec`.
Discovery is an activity. It is not a persisted artifact, review gate, or
lifecycle node.

Avoid: Discovery Artifact, mandatory phase, accepted lifecycle record.

## Specification Source

An immutable host capture of one external `to-spec` document, the deterministic
present-or-absent `CONTEXT.md` state, applicable ADRs, repository revision, and
exact accepted Vision/Product Goal lineage. It gates Specification structuring
but is not itself human-reviewed.

Avoid: canonical Specification, Discovery Artifact, mutable file reference.

## Specification Candidate

An immutable canonical `agileforge.spec.v2` proposal produced by the internal
Specification Structuring Agent from one exact Specification Source. Human
acceptance creates the reviewed Specification lineage used for delivery.

Avoid: accepted Specification, mutable draft.

## Accepted Specification

The immutable, fingerprint-bound Specification Version created by exact human
acceptance of a Specification Candidate. It governs Backlog, Roadmap, Story,
Sprint, and execution work; supersession changes currentness, not the historical
fact of acceptance.

Avoid: compiled Authority, pending candidate, duplicated rule snapshot.

## Current Accepted Specification

The sole Accepted Specification Version that has not been superseded. It
governs new planning while older accepted versions remain pinned to historical
or already active work.

Avoid: caller-selected latest row, pending amendment, rewritten history.

## Delivery Lineage

The exact Product Goal and Accepted Specification ancestry inherited by a
Backlog and all of its planning and execution descendants.

Avoid: mutable global context, inferred current version, mixed Specification
versions.

## Specification Evidence

A stable Accepted Specification item reference attached to a Backlog item,
Story, Task, finding, or packet. The host proves identity and ancestry; human
review judges whether the reference is semantically relevant.

Avoid: compiled invariant, cue-word classification, ungrounded semantic claim.

## Backlog

The accepted ranked requirements for the active Product Goal and current
Accepted Specification.

Avoid: User Story set, repository inventory, implementation status report.

## Roadmap

A reviewed planning artifact derived from accepted Backlog lineage.

Avoid: Sprint plan, release promise, persisted graph position.

## Story

A reviewed vertical slice derived from accepted Roadmap and Backlog facts.
Readiness and dependency decisions are durable facts.
A Story delivered in a completed Sprint stays in execution history. Changes
to delivered work require a new Backlog item. Correcting a Story set replaces
the whole accepted set, so a single delivered Story locks replacement of that
set even when other Stories in it remain undelivered.

Avoid: Backlog requirement, Task.

## Historical Dependency Retirement

An explicit, append-only operator decision that removes one exact historical
Story dependency edge from current planning authority. Both accepted endpoints
must be Done, Accepted, or members of a completed Sprint. Neither endpoint can
belong to a current planned or active Sprint, and no unresolved Sprint retry can exist.
Membership backed by validated Sprint Plan retirement remains historical and
supplies no current planning lock. A live replacement or unresolved retry still
blocks dependency retirement.
The guarded decision requires the exact edge fingerprint, actor, rationale and
idempotency key. Original dependency rows, accepted reviews, saved invalidation
paths and pinned execution contracts remain unchanged. Reload validates the
retirement audit against its original edge, endpoint lineage and transition receipt.

Avoid: current dependency bypass, automatic cycle repair, historical evidence rewrite.

## Sprint Plan

A reviewed candidate set and Task plan bound to exact Story, dependency,
capacity, and Accepted Specification facts.

Avoid: active Sprint, ad hoc Task list.

## Sprint Plan Retirement

An explicit, append-only operator decision that retires one stale accepted
Sprint Plan and its unstarted planned Sprint. Retirement preserves the accepted
artifact, decision, dependency reviews, membership, Tasks, and audit history.
It releases that plan's current planning locks and permanently prevents its
Sprint from starting. Replacement planning requires explicit dependency review
and human acceptance of a new plan. A started Sprint cannot be retired.

Avoid: accepted-plan rewrite, started-Sprint cancellation, automatic replanning.

## Sprint Owner

The durable accountable role for a Sprint Plan. New plans default to the
project-scoped `solo_project` owner; an explicit meaningful named Team creates
a `named_team` owner. Historical plans without durable owner-kind evidence are
shown as `legacy_named_team` and retain their original label.

A reserved solo-owner Team row is an internal persistence carrier for the
project-scoped role, not evidence of a multi-person Scrum Team.

Avoid: authenticated person, agent identity, sticky preferred Team.

## Workflow Fact

A typed durable record whose current value can affect graph decisions.

Avoid: transient routing flag, provider trace, cached phase state.

## Workflow Position

The available, waiting, blocked, and invalid decisions derived from the current
Workflow Facts. Position is recalculated and is not stored as independent
authority.

Avoid: persisted graph cursor, transport-owned phase.

## Node Attempt

A durable lease and normalized input identity for one model-backed graph node.
Its outcome records success, failure, or obsolescence without becoming routing
authority.

Avoid: Workflow Position, business artifact.

## Repository Binding

The operator-selected repository identity attached to a Project. Deterministic
repository observations may inform Project work without creating a second
lifecycle.

Avoid: Project identity, automatic source ownership.

## Idempotency Receipt

A durable record that replays one exact request kind, key, and request payload.
Changing request semantics requires a new key.

Avoid: stale-guard bypass, retry of a different request.
