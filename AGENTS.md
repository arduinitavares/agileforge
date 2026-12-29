# Repository Instructions

Follow the documentation-lookup workflow in the active user-level `AGENTS.md` when dependency behavior, configuration, setup, or versions need verification. Keep its procedure in the `find-docs` skill rather than duplicating it here.

## Agent skills

- Issue tracker: use GitHub Issues in `arduinitavares/agileforge`; read [the tracker conventions](docs/agents/issue-tracker.md).
- Triage labels: use the configured category and state mappings in [triage-labels.md](docs/agents/triage-labels.md).
- Domain docs: use the root `CONTEXT.md` and `docs/adr/`; read [the domain documentation rules](docs/agents/domain.md).

## Pull Request Reviews

When reviewing a pull request, always fetch and consider the existing PR comments before writing the review.

## Worktrees

Remove task-created temporary worktrees after their work has been integrated or deliberately preserved elsewhere, required evidence is retained, and no worker is still using them. Do not force-remove a dirty worktree or discard unique changes merely because the task is ending.

## Development Branch Runtime

Use only uv. For a development branch or linked worktree, invoke that checkout's
`./agileforge-dev`; never use a bare or user-level `agileforge` shim. Run
`info --json` before AgileForge runtime or state mutations through its CLI.
This check is not required for unrelated documentation edits. Each worktree owns
separate profiles, business and ADK trace databases, and UI ports. Older branches
must merge or rebase the launcher change before using it.

AgileForge runs only on Linux. On macOS or Windows hosts, run the launcher,
CLI, and tests inside the Docker Compose container (`docs/linux-containers.md`);
native invocations refuse to start with exit code 2. The pytest suite itself
runs on any host through the autouse guard bypass in `tests/conftest.py`, but
tests that execute the real launcher, API, or product processes are Linux-only.

## Coordinating validation

When several agents work on the same candidate, name one owner for the full
`./agileforge-dev check`. Share the revision, environment, command, status and
log location. Other agents run focused checks for their changes and report the
remaining coverage to the owner. Follow [the validation workflow](README.md#full-validation).

## Typing Style

Keep repo-level style guidance short, specific, and broadly applicable.
Prefer explicit annotations for important module-level values when the type matters for readability, review, or future agent edits.
When a file-level path banner is used, keep the repository-relative path as the first line of the file.

Prefer:
`logger: logging.Logger = logging.getLogger(name=__name__)`

Over:
`logger = logging.getLogger(__name__)`

Prefer:
`# utils/response_parser.py`

Followed by the module docstring and imports.

If a style rule grows beyond a small, reusable convention, move the detailed policy into tooling or a dedicated style document and keep `AGENTS.md` as the short entrypoint.
