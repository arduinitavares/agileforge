import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';

const root = new URL('../', import.meta.url);
const read = path => readFileSync(new URL(path, root), 'utf8');
const workflow = read('.github/workflows/issue-triage.yml');

test('only the owner opening an issue can invoke the pinned shared workflow', () => {
  assert.match(workflow, /^on:\n  issues:\n    types: \[opened\]\n\npermissions: \{\}/m);
  const guard = workflow.match(/^    if: >-\n((?:      .+\n)+)/m)?.[1];
  assert.deepEqual(guard?.trim().split(/\s+&&\s+/), [
    "vars.AI_TRIAGE_ENABLED == 'true'",
    "github.repository == 'arduinitavares/agileforge'",
    "github.repository_id == '1078701638'",
    "github.repository_owner_id == '22860948'",
    "github.actor_id == '22860948'",
    'github.triggering_actor == github.actor',
    'github.event.issue.user.id == 22860948',
    "github.event.issue.state == 'open'",
    "github.run_attempt == '1'",
  ]);
  const pin = '35b8c982d23354bbdc75b4740a99dad08f0fca36';
  assert.ok(workflow.includes(`uses: arduinitavares/ai-workflows/.github/workflows/issue-triage.yml@${pin}\n`));
  assert.match(workflow, /    permissions:\n      contents: read\n      issues: write\n    uses:/);
  assert.ok(workflow.endsWith('    secrets:\n      OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}\n'));
  assert.doesNotMatch(workflow, /\b(?:steps|runs-on):|secrets: inherit/);
});

// Exercise Git's non-cone rules with representative paths, including files
// intentionally absent from this checkout.
function selected(t, paths) {
  const block = workflow.match(/^      sparse_checkout: \|\n((?: {8}\S.*\n)+)/m);
  assert.ok(block, 'expected an explicit triage evidence selection');
  const dir = mkdtempSync(join(tmpdir(), 'triage-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const rules = join(dir, 'patterns');
  writeFileSync(rules, block[1].replace(/^ {8}/gm, ''));
  const output = execFileSync('git', ['sparse-checkout', 'check-rules', '--no-cone', '--rules-file', rules],
    { cwd: root, encoding: 'utf8', input: paths.join('\n') + '\n' });
  return output.trim().split('\n').filter(Boolean);
}

test('select project evidence and keep private or generated files out', t => {
  const evidence = [
    '.github/ai-config.json',
    'docs/agents/triage-labels.md',
    'CONTEXT.md',
    'docs/agents/domain.md',
    'services/public/client.py',
    'AGENTS.md',
    'workflow/definitions/planning.py',
    'services/node_attempt_replay.py',
    'frontend/app.js',
    'tests/test_ci_contract.py',
  ];
  const excluded = [
    '.env',
    'credentials.json',
    'tests/fixtures/test_case.py',
    'tests/test_data/test_data.py',
    'services/private/user.py',
    'cli/dev_secrets.py',
    'services/secrets/config.py',
    'services/credentials/client.py',
    'artifacts/log.py',
    'frontend/generated/app.js',
    'specs/story.md',
  ];
  assert.deepEqual(selected(t, [...evidence, ...excluded]), evidence);
});

test('required guidance has usable project rules and label definitions', () => {
  const policy = read('.github/ai-config.json');
  const labels = read('docs/agents/triage-labels.md');
  assert.ok(JSON.parse(policy).rules.trim());
  assert.match(labels, /ready-for-agent/);
  assert.ok([policy, labels].every(text => Buffer.byteLength(text) <= 32000));
});
