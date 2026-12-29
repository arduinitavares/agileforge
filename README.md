# AgileForge

[![Python 3.13.15](https://img.shields.io/badge/python-3.13.15-blue.svg)](https://www.python.org/downloads/)
[![Google ADK](https://img.shields.io/badge/Google-ADK-orange.svg)](https://github.com/google/adk-python)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

AgileForge is a developer tool for agent-assisted product planning and
execution governed by one human-accepted Specification.

For coding-agent use, [install the `using-agileforge` skill](docs/agent-skill.md).
It uses MCP first and retains CLI support for administration and recovery.

## Lifecycle

One durable Project owns planning, delivery, and learning across Sprints:

![AgileForge lifecycle: Project, Vision, Product Goal, Specification, Backlog, Roadmap, Stories, Sprint planning and start, Task execution, Story closure, Sprint review and closure, and post-Sprint triage](docs/assets/agileforge-lifecycle.svg)

Read the [lifecycle guide](docs/agileforge-lifecycle.md) for each stage's inputs,
outputs, and human decisions. The [browser view](docs/agileforge-lifecycle.html)
retains the diagram's hover descriptions; open the HTML locally after cloning.

The diagram groups several workflow transitions into each stage. Dashed arrows
show conditional feedback and continuation, not automatic resets. A later Sprint
can reuse current accepted planning; changed requirements use an eligible
Specification amendment and review. `workflow position` and `workflow next`
remain authoritative for the available action, including blockers and recovery.

After a human accepts a Product Goal, an external agent may run
`grill-with-docs`, update the lazily created `CONTEXT.md`, record applicable
ADRs, and run `to-spec`. It registers that exact human-readable source with
AgileForge. AgileForge captures its bytes, the present-or-absent Context state,
ADRs, accepted Vision and Goal fingerprints, and repository revision before an
internal Specification Structuring Agent creates canonical
`agileforge.spec.v2`. A human reviews that exact candidate. The accepted payload
and immutable lineage then bind every downstream planning artifact directly.

Discovery is optional work such as interviews, `grill-with-docs`, research,
repository evidence, ADRs, and prototypes. `grill-with-docs` is preparation
attestation, not proof of an external agent's internal reasoning. Discovery may
contribute to a Specification, but AgileForge does not persist an artifact or
expose a Discovery workflow gate, API, CLI command, or dashboard card. Markdown
and registered source files are evidence for structuring, not downstream
delivery contracts. Delivery consumes only the accepted typed
`agileforge.spec.v2` payload.

`WorkflowDomain.position(project_id)` derives available, waiting, blocked,
invalid, or terminal nodes from durable Project facts. Commands submit typed
requests through `WorkflowDomain.transition(request)`. ADK recipes execute
eligible model work; they do not own routing state.

The current model-backed nodes cover Vision and Product Goal interviews,
Specification structuring, Backlog, Roadmap, Story, and Sprint generation.
Human Specification review remains an explicit workflow transition.

## Architecture

- **Derived workflow graph**: one immutable fact snapshot drives routing and
  transition guards.
- **Accepted Specification**: exact reviewed v2 bytes constrain downstream
  planning and execution.
- **Canonical Specification**: a typed v2 payload contains semantics while an
  immutable envelope binds direct Vision and Product Goal lineage, the exact
  registered `to-spec` source, source preparation attestation, structurer and
  attempt identity, amendment base and diff, and exact
  payload, review-view, and candidate fingerprints.
- **Durable Project facts**: process restarts and execution-trace resets do not
  alter workflow position.
- **Schema validation**: Pydantic and SQLModel define transport and persistence
  boundaries.
- **Repository binding**: a Project may record an operator-selected repository
  path and deterministic repository observations.

## Quick Start

AgileForge runs only on Linux. On macOS or Windows, use the Docker Compose
runtime described in [Run with Docker](#run-with-docker); the launcher, CLI, and
API refuse to start on any other host with exit code 2.

Prerequisites on a Linux host: Python 3.13.15, [uv](https://docs.astral.sh/uv/),
and an OpenRouter key only when running model-backed nodes.

```sh
git clone https://github.com/arduinitavares/agileforge.git
cd agileforge
uv sync --frozen
./agileforge-dev init --profile local --json
./agileforge-dev info --profile local --json
```

Create one Project:

```sh
./agileforge-dev cli --profile local -- project create \
  --name "Example Project" \
  --description "Validated delivery workflow" \
  --repository-path "/absolute/path/to/repository" \
  --idempotency-key project-create-1 \
  --actor operator
```

Read graph authority before every workflow mutation:

```sh
./agileforge-dev cli --profile local -- workflow position --project-id 1
./agileforge-dev cli --profile local -- workflow next --project-id 1
```

Stable release: `agileforge workflow next --project-id 1`

Current checkout: `./agileforge-dev cli --profile local -- workflow next --project-id 1`

Current checkout UI: `./agileforge-dev ui --profile local --port auto`

Provenance: `./agileforge-dev info --profile local --json`

Execute the command template returned by `workflow next`. After the external
agent produces its source, the graph advertises `specification source register`;
after immutable capture, it advertises `specification structure`. AgileForge
derives and validates internal guards from the current durable position.
Operators provide only task-specific semantic fields and transport metadata
such as idempotency key and actor. Source registration takes
repository-relative source and applicable ADR paths. Humans never enter raw
workflow JSON, candidate IDs, fingerprints, or lineage identifiers for
structuring or review. Use a new idempotency key for each distinct request.

The Specification v2 cutover is a hard break. Initialize a fresh profile and
business database when moving from a checkout that used the former Discovery or
Specification schema; AgileForge does not migrate or read those records.

Start the checkout-local dashboard:

```sh
./agileforge-dev ui --profile local --port auto
```

Provider-backed launcher children ignore the checkout `.env`. Pass an
operator-owned regular secrets file explicitly:

```sh
export AGILEFORGE_SECRETS_FILE="$HOME/.config/agileforge/provider.env"
./agileforge-dev info --profile local --secrets-file "$AGILEFORGE_SECRETS_FILE" --json
./agileforge-dev cli --profile local --secrets-file "$AGILEFORGE_SECRETS_FILE" -- workflow next --project-id 1
```

Credential values are not included in launcher output. The checkout launcher
owns its profile database, trace database, model configuration, and child
runtime environment. The redacted preflight reports `configured_models`,
`provider_credentials`, and `child_runtime_environment`; it never reports
credential values.

If an accepted unstarted Sprint Plan becomes stale, use the explicit
[Sprint Plan recovery](docs/sprint-plan-recovery.md) before replacement planning.

To review and apply a dependency-safe selection for a lower capacity, see
[Sprint capacity fitting](docs/sprint-capacity-fit.md).

## Run with Docker

With a reviewed production image available locally as `agileforge-production:local`,
initialize an empty installation once, then start the app:

```sh
docker compose run --rm production init --profile default
docker compose up -d
```

Open <http://localhost:8766/dashboard>. Use `docker compose logs -f` for logs and
`docker compose stop` to stop the app. Both `stop` and `down` retain its named
volumes; `down --volumes` deletes the stored data. Initialization refuses an
existing profile. Existing installations use the backup/restore workflow.

Only Docker with Compose is needed to run the packaged app. See the
[container runbook](docs/linux-containers.md#run-the-packaged-app) for image
selection, separate installations, credentials, and building from source.

The same runtime provides an authenticated [MCP endpoint](docs/mcp.md) with typed
Project, artifact and workflow tools and separate Codex and AGY connection examples.

## Development

For the Linux/amd64 container workflow, use the
[container runbook](docs/linux-containers.md). It covers Compose startup,
agent commands, installed production runtime, and verified backup/restore.
Native execution is supported on Linux only; macOS and Windows hosts run the
same commands through the container.

Use the checkout's locked Python 3.13.15 environment and the same `pyrepo-check`
controller pinned in the development stage of `Dockerfile`. Run from the
checkout root.

Install the controller separately; `uv sync --frozen` does not install it:

```sh
uv tool install --python 3.13.15 "git+https://github.com/arduinitavares/pyrepo-check.git@ac41bbe8e8588b8f4232979c47d26be37d78d413"
uv tool update-shell
```

Restart the terminal if the executable directory was added to `PATH`. Confirm
`pyrepo-check --help` works before running the commands below.

`pyrepo-check` provisions and invokes the repository Python through uv; the full
gate remains `./agileforge-dev check`.
Quality checks do not require an initialized operator profile. Before runtime
mutations, inspect the selected existing profile with
`./agileforge-dev info --profile <name> --json`.

### Everyday feedback

Select the owning tests, then expand to their callers when a contract changes:

```sh
# Pure graph decisions, fingerprints, ordering and guard properties.
pyrepo-check --python 3.13.15 pytest tests/workflow/test_graph_properties.py

# Database fixture ownership and canonical fingerprint compatibility.
pyrepo-check --python 3.13.15 pytest tests/test_db_tools.py tests/test_agent_workbench_fingerprints.py tests/workflow/test_fingerprints.py

# One persisted retry lifecycle, including reloads and stale actions.
pyrepo-check --python 3.13.15 pytest tests/workflow/test_sprint_retry_execution.py::test_multistory_retries_preserve_history_reload_and_reject_stale_actions

# File-oriented checks for the changed Python files.
pyrepo-check --python 3.13.15 ruff annotations ty bandit workflow/fingerprints.py tests/conftest.py
```

These are focused selections. The pure graph file does not exercise database
transactions, API adapters, browser behavior, packaged installation or process
ownership. A changed fixture, shared hash, persistence contract or runtime
launcher needs its regression tests and the full gate. Focused coverage reports
are guidance, not a full-suite coverage result.

### Full validation

```sh
./agileforge-dev check
```

This still runs lock validation, the canonical Python quality checks and pytest,
the registered Node suites, whitespace validation and isolated distribution
verification in the existing order. Default pytest selection still excludes
`integration` and blocks external sockets. No timeout, platform marker or
required check is relaxed by the performance changes.

GitHub Actions runs the full gate once in the pinned Linux test image. That
job also verifies the launcher, installed AMD64 image and Compose startup.
Separate jobs exercise the ARM64 image and the complete frontend suite.

The real launcher smoke checks require a clean checkout. Commit the candidate
locally before this gate; uncommitted changes cause acceptance-mode
initialization to fail. Run it before requesting final review or merging, after
changes to shared test fixtures or workflow authority, and when focused results
leave affected callers uncertain. Follow the separate operator acceptance
checklist when real provider or product acceptance is needed; this gate does not
perform those workflows.

#### When several agents share a machine

Agree on one full run for each clean commit and required environment. Before
starting, check the coordinator’s status for that revision. For a run in
progress, use its log to track progress and use the focused commands above
for independent questions. Overlapping full suites on one emulated host have
[caused launcher timeouts](https://github.com/arduinitavares/agileforge/issues/265#issuecomment-7667164530).

The owner records the commit (`git rev-parse HEAD`), clean status, image ID,
platform, command, exit status, stage timings and a private log path. Keep
logs outside the checkout. Report a failed stage to the group before retrying.
An exact matching result can cover the shared run. Changed code, a different
required platform or missing evidence needs fresh validation. Keep independent
reviews, CI and any separate acceptance or benchmark trials in place.

#### Waiting for agents and checks

Give each running check one observer. Keep its run ID, commit and log location
with the coordinator so a second agent can find the result without starting a
second watch. For example, a reviewer can check a changed fixture's callers
while the validation owner runs the gate.

- When the host delivers agent completions, use that notification to retrieve
  the result. A timeout on the wait says nothing about the worker's exit status.
- When monitoring a PR, use the host's check and review notifications. On a
  change, verify the current head and inspect new failures or review comments.
  A green result on an earlier commit cannot qualify a later push.
- For a local process with no notifications, keep its existing session. If
  the next step depends on it, use a blocking wait that returns on completion.
  Use shorter waits when the process may need input or a deadline is close.
  Keep the command's own timeout and failure handling intact.

For a quiet ten-minute job, checking every 30 seconds takes 20 status calls.
One completion notification and a single result read can replace those calls.
The job still takes ten minutes. Record the elapsed time and the number of
status calls separately when evaluating a workflow change.

### Isolation and the optimization boundary

The autouse database guard is installed for every test. Its getters request the
function-scoped `engine` fixture on demand; an explicit `engine` or `session`
argument also constructs it normally. All requests in that test resolve to the
same fixture. A per-test lock also serializes concurrent first requests from
background or TestClient threads. Pure tests no longer build an unused schema.
Each requested engine still creates a new in-memory SQLite database and the
complete current schema. The first request in a pytest session builds the
empty schema from the collected models. Later tests copy those immutable
bytes into fresh connections, with foreign keys still enforced. If SQLite
lacks either image API, the fixture builds the schema for each test. Direct
calls to `fresh_test_engine` without an image and file-backed fixtures also run
real DDL.
Task completion and packet tests that need a standard started Sprint build it
once per worker and checklist through real planning and acceptance. Only
immutable SQLite bytes and IDs survive setup. Each case restores an independent
database before binding its repository or creating any retries. Custom CLI
checklists and tests of seed creation use their own setup.

Dependency and retry tests also reuse committed histories built through the
real workflow. Each case gets a fresh database. File-backed retry tests create
an exclusive file in their own temporary directory and reopen it normally.
Domains, mutable replay inputs, failure injection and repository bindings
belong to the individual test. Exercise the copy and replay boundaries with
`uv run --locked pytest -q tests/workflow/test_execution_template.py tests/workflow/test_sprint_templates.py`
inside the development container. This four-case check took 16.53 seconds in
pytest on the emulated Linux host described in the [timing notes](docs/testing/sprint-fixture-timings.md).

The fixture reuses the existing foreign-key connection listener in `models.db`.
It adds no duplicate engine-local or global listeners. Cleanup disposes the owned
in-memory pool in `finally`, including after setup failure, instead of issuing
DROP statements and disabling foreign keys. File-backed persistence, migration,
rollback and process-ownership tests keep their existing real resources.

Canonical normalization returns exact built-in JSON scalar values before
checking the more expensive datetime and container protocols. Subclasses keep
the previous dispatch path. Key-collision rejection, datetime conversion,
canonical bytes and SHA-256 inputs are unchanged. During a single workflow snapshot read,
a clean session with an active SQLite transaction can reuse an exact verified
Specification by Project, version and hash. Current-approval checks still run.
No result carries over to the next read. Pytest still runs serially.

The dashboard's `GET /api/projects` and CLI `project list` share a count-only
projection. Story and Sprint counts are grouped in SQL rather than loading child
records or scanning them once per Project. Counts exclude superseded Stories,
include every Sprint status, and remain zero for Projects without matching rows.
Each call reads current database state; no count cache or schema change is used.

Artifact-lineage cycle checks and accepted-ancestor selection visit each parent
at most once per pass, keeping long revision chains linear rather than quadratic.
Traversal state is local to the call: no lineage facts or validation outcomes
are cached between reads. Parent, branch, version, and cycle errors retain their
existing precedence, and feedback or rejected descendants alone never supersede
an accepted artifact.

### Reproducing measurements

Retain the complete output in a new file for each run. Pytest reports every
setup, call and teardown duration through the repository's `--durations=0
--durations-min=0` configuration. This adds reporting without changing selection.
Sum by phase and module to see cumulative costs; the runner's separate top-ten
summary alone cannot establish where the suite spends all its time.

Write logs outside the checkout so their creation does not make acceptance-mode
smoke tests reject the checkout as dirty. On Linux, for example:

```sh
/usr/bin/time -p ./agileforge-dev check > ../canonical-unique-run.log 2>&1
/usr/bin/time -p pyrepo-check --python 3.13.15 pytest tests/workflow/test_graph_properties.py > ../focused-unique-run.log 2>&1
```

Keep the exit code, commit and diff, platform and filesystem, CPU/memory,
Python/dependency/controller versions, exact command and selected node IDs.
Record whether dependencies and browser binaries are already installed. Run
one benchmark workload at a time, with fresh Python processes and fresh test
databases; compare warm dependency caches separately from environment setup.
Measure pytest time and total command wall time separately. The full gate also
performs checks and package verification outside pytest.

### Measured feedback and budgets

For current Linux Sprint fixtures, see the [reproducible 23-case comparison](docs/testing/sprint-fixture-timings.md).
The earlier #265 measurements below used a Core Ultra 7 165H host, Windows 11
and Ubuntu 22.04 under WSL2 on ext4, with Python 3.13.15 and warm dependencies.
The baseline source was `6d434f4d`; each pair uses the same selected test nodes.
Linux used the CI-pinned controller `8651b8b`; the Windows pair used `a417a5f`
on both sides. Compare results within each environment, not across platforms.

| Selection | Environment | Before wall time | Final wall time | Fixed target |
| --- | --- | ---: | ---: | ---: |
| 45 pure graph tests | Linux | 5.90s | 3.78s | <=5.31s |
| Graph plus one retry lifecycle, 46 tests | Linux | 56.35s | 40.45-40.76s | <=50.71s |
| Same 46 tests | Windows | 67.34s | 51.28-52.23s | <=60.60s |
| Same 46 tests with `--coverage` | Linux | 81.54s | 73.82-78.01s | <=73.39s, missed |

The pure graph fixture phases fell from 3.44s to 1.26s, meeting their target of
at least a 50% reduction. Earlier pure-command repeats took 3.76s and 8.23s;
both spent 1.46s in pytest, so the slower command missed its wall budget outside
pytest. All trials are retained. The covered selection also missed its target;
these results do not establish that every issue acceptance criterion is met.

The Linux baseline spent 4574.96s in pytest and 5032.40s in the command before
two launcher smoke failures stopped later stages. The uncommitted timing config
violated the clean-checkout requirement; both tests passed after a local commit.
That incomplete command is not a comparable full-gate baseline. The investigation
targets were <=4117.46s for the matching pytest stage and <=4529.16s for the full
command. The final canonical result belongs in the retained validation report.
Budgets are measurement targets, not test timeouts or universal CI guarantees.

The historical Windows runs of 5,547.66 and 6,106.09 pytest seconds used different
revisions and are not a controlled before/after comparison. Linux development
and CI measurements must remain separate from them. Container and platform
cutover work belongs to issue #263.

See [CONTEXT.md](CONTEXT.md) for domain language,
[docs/agent-cli-manual.md](docs/agent-cli-manual.md) for the command contract,
and
[docs/testing/workflow-graph-acceptance-checklist.md](docs/testing/workflow-graph-acceptance-checklist.md)
for operator acceptance evidence. The active synthetic String Calculator
dogfooding campaign follows
[docs/testing/string-calculator-dogfooding-plan.md](docs/testing/string-calculator-dogfooding-plan.md).
