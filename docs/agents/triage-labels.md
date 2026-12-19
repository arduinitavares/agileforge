# Triage labels

Use these mappings for repository issues in `arduinitavares/agileforge`. Role names and GitHub label names are identical.

| Role | GitHub label | Meaning |
| --- | --- | --- |
| `bug` | `bug` | Existing behavior is broken. |
| `enhancement` | `enhancement` | A new feature or improvement is requested. |
| `needs-triage` | `needs-triage` | A maintainer needs to evaluate the issue. |
| `needs-info` | `needs-info` | More information is needed from the reporter. |
| `ready-for-agent` | `ready-for-agent` | The issue is fully specified for an implementation agent. |
| `ready-for-human` | `ready-for-human` | Implementation requires human judgment or access. |
| `wontfix` | `wontfix` | The issue will not be actioned. |

`bug` and `enhancement` are category roles. The remaining five roles are state roles. Every triaged issue should have exactly one category and one state. Additional topic labels may coexist with them.

Use `needs-triage` for undecided issues that need manual assessment. Remove the previous state label when applying a new state. If existing state labels conflict, ask the maintainer to resolve the conflict before changing them. A `ready-for-agent` transition requires the brief described by the triage skill.

Keep the existing GitHub labels and their descriptions where they already exist. Do not rename labels or relabel unrelated issues as part of an individual triage request.

## Automatic issue triage

With `AI_TRIAGE_ENABLED=true`, the [caller](../../.github/workflows/issue-triage.yml)
starts one assessment when the owner opens an undecided issue. Sol 6.2 receives
the issue, project rules, selected excerpts and an index of available passages.
It can request more excerpts to resolve a specific question. Each request uses
OpenAI API credits and must add new evidence. All requests share five minutes.
Sol has no tools. A separate job rechecks the issue before adding labels.

Check the Actions summary for missing evidence or questions. Missing guidance
or an API failure leaves labels unchanged. Follow up manually. Set
`AI_TRIAGE_ENABLED=false` to pause new assessments. To roll back, revert the
migration as a whole so the previous workflow, script and schema return together.

Leave the state unset to opt into automatic triage. Edits and reopens do not
repeat it. The workflow can add a category and one state. It does not post
comments, close issues, start implementation or change AgileForge Projects.
