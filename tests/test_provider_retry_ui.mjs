import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = fs.readFileSync(new URL('../frontend/project.js', import.meta.url), 'utf8');
const nextTurn = () => new Promise((resolve) => setImmediate(resolve));
const canary = 'provider body <script>private</script>';

function harness() {
    const requests = [];
    const timers = new Map();
    const events = new Map();
    const panel = { textContent: '', hidden: true };
    let timerId = 0;
    const context = vm.createContext({
        AbortController,
        crypto: { randomUUID: () => 'test-uuid' },
        document: {
            getElementById: (id) => id === 'provider-activity-status' ? panel : null,
        },
        window: {
            addEventListener: (event, listener) => events.set(event, listener),
            setTimeout(callback, delay) {
                assert.equal(delay, 1000);
                timers.set(++timerId, callback);
                return timerId;
            },
            clearTimeout: (id) => timers.delete(id),
        },
        fetch(url, options) {
            return new Promise((resolve, reject) => {
                requests.push({
                    url, options, reject,
                    respond(data, status = 200) {
                        resolve({
                            status, ok: status === 200,
                            text: async () => JSON.stringify({ status: 'success', data }),
                        });
                    },
                });
            });
        },
    });
    vm.runInContext(source, context);
    const run = (code) => vm.runInContext(code, context);
    run('selectedProjectId = 7;');
    return {
        requests, timers, panel, run, events,
        tick() {
            assert.equal(timers.size, 1);
            const [[id, callback]] = timers;
            timers.delete(id);
            callback();
        },
    };
}

function call(state, overrides = {}) {
    return {
        activity_id: 9,
        state,
        try_ordinal: 1,
        max_attempts: 3,
        next_eligible_retry_at: null,
        selected_delay_seconds: null,
        outcome: null,
        message: canary,
        ...overrides,
    };
}

function snapshot(calls, overrides = {}) {
    return { project_id: 7, settled: false, calls, ...overrides };
}

test('one scoped read at a time renders only fixed copy and clears with the POST', async () => {
    const h = harness();
    const action = h.run("postAction({ endpoint: 'backlog/generate' })");
    assert.equal(h.requests.length, 1);
    assert.equal(h.requests[0].options.method, 'POST');
    const key = JSON.parse(h.requests[0].options.body).idempotency_key;

    h.tick();
    const send = h.requests[1];
    assert.equal(send.url, '/api/projects/7/provider-activity');
    assert.equal(send.options.headers['X-AgileForge-Activity-Key'], key);
    assert.equal(h.timers.size, 0);
    send.respond(snapshot([call('sending')]));
    await nextTurn();
    assert.equal(h.panel.textContent, 'Attempt 1 of 3 · Waiting for provider.');
    assert.equal(h.panel.hidden, false);

    h.tick();
    h.requests[2].respond(snapshot([call('retry_scheduled', {
        next_eligible_retry_at: '2026-12-12T12:00:05Z',
        selected_delay_seconds: 4,
    })]));
    await nextTurn();
    assert.match(h.panel.textContent, /^Attempt 1 of 3 · Waiting for provider retry\. Eligible at /);
    assert.ok(!h.panel.textContent.includes(canary));

    h.tick();
    h.requests[3].respond(snapshot([call('sending', { try_ordinal: 2 })]));
    await nextTurn();
    assert.equal(h.panel.textContent, 'Attempt 2 of 3 · Waiting for provider.');
    h.requests[0].respond({});
    await action;
    assert.equal(h.panel.hidden, true);
    assert.equal(h.panel.textContent, '');
    assert.equal(h.timers.size, 0);
});

test('read errors clear stale retry copy and terminal evidence clears the indicator', async () => {
    const h = harness();
    const action = h.run("postAction({ endpoint: 'vision/respond' })");
    h.tick();
    h.requests[1].respond(snapshot([call('sending')]));
    await nextTurn();

    h.tick();
    h.requests[2].reject(new Error(canary));
    await nextTurn();
    assert.equal(h.panel.textContent, 'Provider activity is temporarily unavailable.');

    h.tick();
    h.requests[3].respond(snapshot([call('sending', { try_ordinal: 2 })], { project_id: 8 }));
    await nextTurn();
    assert.equal(h.panel.textContent, 'Provider activity is temporarily unavailable.');

    h.tick();
    h.requests[4].respond(snapshot([call('terminal', { outcome: 'success' })]));
    await nextTurn();
    assert.equal(h.panel.hidden, true);
    assert.equal(h.timers.size, 1);

    h.tick();
    h.requests[5].respond(snapshot([call('unknown')], { settled: true }));
    await nextTurn();
    assert.equal(h.panel.hidden, true);
    assert.equal(h.timers.size, 0);
    h.requests[0].respond({});
    await action;
});

test('scope changes, cancellation and unmount ignore delayed reads', async () => {
    for (const stop of ['project', 'cancelled', 'pagehide']) {
        const h = harness();
        const action = h.run("postAction({ endpoint: 'story/correct' })");
        const settlement = action.catch((error) => error);
        h.tick();
        const request = h.requests[1];
        if (stop === 'project') h.run('selectedProjectId = 8;');
        if (stop === 'pagehide') h.events.get('pagehide')();
        if (stop === 'cancelled') {
            h.requests[0].reject(new Error('cancelled'));
            await settlement;
            assert.equal(request.options.signal.aborted, true);
        }
        request.respond(snapshot([call('sending')]));
        await nextTurn();
        assert.equal(h.panel.hidden, true);
        assert.equal(h.timers.size, 0);
        if (stop !== 'cancelled') h.requests[0].respond({});
        await settlement;
    }
});

test('local mutations do not poll provider activity', async () => {
    const h = harness();
    const action = h.run("postAction({ endpoint: 'sprint/retry' })");
    assert.equal(h.timers.size, 0);
    h.requests[0].respond({});
    await action;
    assert.equal(h.requests.length, 1);
});

test('capacity reads neither claim nor interrupt a pending provider action', async () => {
    const h = harness();
    const action = h.run("postAction({ endpoint: 'sprint/generate' })");
    const key = JSON.parse(h.requests[0].options.body).idempotency_key;
    h.tick();
    const progress = h.requests[1];
    assert.equal(progress.options.headers['X-AgileForge-Activity-Key'], key);

    const preview = h.run(`refreshSprintCapacityFit({
        dataset: {}, isConnected: true,
        querySelector: (selector) => selector.includes('max_story_points') ? { value: '3' } : {},
    })`);
    const read = h.requests[2];
    assert.equal(read.url, '/api/projects/7/sprint/capacity-fit?max_story_points=3');
    assert.equal(read.options.headers?.['X-AgileForge-Activity-Key'], undefined);
    read.respond({ project_id: 7, max_story_points: 3, status: 'within_capacity', selected_story_points: 3 });
    await preview;
    assert.equal(progress.options.signal.aborted, false);
    assert.equal(h.timers.size, 0);
    progress.respond(snapshot([call('sending')]));
    await nextTurn();
    assert.equal(h.panel.textContent, 'Attempt 1 of 3 · Waiting for provider.');
    h.requests[0].respond({});
    await action;
    assert.equal(h.timers.size, 0);
    assert.equal(h.panel.hidden, true);
});
