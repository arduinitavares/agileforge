# Sprint fixture timings

Run the following in a Linux development container after `uv sync --locked`.
Use a fresh process per trial. This selection exercises prerequisites,
invalidations, persisted retries, CLI rejection and retired plans. It does
not cover the entire suite, the browser, packaging or process cleanup.

```sh
/usr/bin/time -p uv run --locked pytest -q --tb=short --durations=0 \
  tests/workflow/test_superseded_story_dependencies.py::test_reconciled_obsolete_edges_remain_audit_only \
  tests/workflow/test_historical_dependency_retirement.py::test_retirement_identity_refusals_are_atomic \
  tests/workflow/test_dependency_validation_scope.py::test_recorded_invalidation_reuses_one_graph_and_lineage_per_operation \
  tests/workflow/test_sprint_retry_execution.py::test_multistory_retry_scope_keeps_originals_and_candidate_isolated \
  tests/workflow/test_sprint_retry_execution.py::test_retry_stage_preserves_required_older_triage_recovery \
  tests/workflow/test_sprint_retry_transitions.py::test_retry_preview_is_read_only_for_exact_completed_triaged_sprint \
  tests/workflow/test_sprint_retry_transitions.py::test_confirmed_retry_creates_planned_scope_then_requires_explicit_start \
  tests/workflow/test_sprint_retry_transitions.py::test_corrupted_original_contract_fails_closed_before_retry_start \
  tests/adapters/test_cli_sprint_triage.py::test_cli_triage_invalid_inline_preserves_all_durable_rows \
  tests/workflow/test_sprint_plan_retirement_history.py::test_retired_pending_successor_allows_real_next_sprint_plan
```

## Measurement

All four trials passed the same 23 cases. The control was `fee27c59`.
The candidate used the test changes in `ca11c814`. Both used the pinned
Linux amd64 image under emulation on Apple M3 Ultra, Ubuntu 24.04,
24 visible CPUs, 47.7 GiB of memory, ext4, Python 3.13.15, pytest 8.4.2,
SQLite 3.53.1 and uv 0.12.8. Dependencies were warm. Pytest ran serially
with the repository's normal socket restrictions. Separate validation
containers shared the host during these trials. Avoid competing workloads
when comparing future results.

| Trial | Pytest seconds | Command seconds | Setup seconds |
| --- | ---: | ---: | ---: |
| before1 | 125.36 | 128.61 | 21.85 |
| before2 | 121.17 | 124.34 | 19.64 |
| after1 | 53.87 | 57.05 | 0.43 |
| after2 | 52.93 | 55.83 | 0.39 |

Setup is the sum of reported pytest setup phases. Workflow setup performed
inside a test contributes to its call time. In a separate nine-case profile,
recording and accepting Stories consumed 53.7 cumulative seconds and
preparing two multi-Story retry histories consumed 34.5 seconds. These
measurements overlap and include profiler overhead.

The feedback budget for this selection is 75 seconds of command time on
this host. Keep `./agileforge-dev check` as the full validation command on a
clean commit. For #265 compare its pytest stage against 60% of the measured
pre-optimization Linux time at `47ca0038`. Record total command time separately
and check for any increase. Neither budget changes a timeout. The pinned
controller rejects xdist, so the canonical test run remains serial.

Keep phase timings, selection differences, platform and separate command
times with the [issue results](https://github.com/arduinitavares/agileforge/issues/265).
A focused comparison alone cannot establish a full-suite improvement.
