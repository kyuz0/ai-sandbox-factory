import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import test from 'node:test';

// Load the shipped adapter with a synthetic broker; no installed Pi or account is needed.
const fixtureKey = 'factory-reviewed-actions-test';
const dependencies = {
  './packages/pi-auto-review/src/broker/index.ts':
    `export const getBoundaryBroker = () => globalThis[Symbol.for('${fixtureKey}')].broker;`,
  './packages/pi-auto-review/src/managed-child.ts': 'export const managedChild = () => false;',
  './packages/pi-auto-review/src/review/retained-context.ts':
    `export const trackReviewBranch = () => () => globalThis[Symbol.for('${fixtureKey}')].current;`,
  './packages/pi-reviewed-escalation/dialog-admission.ts':
    'export const runManagedApprovalDialog = (_session, present) => present();',
};
const adapter = new URL('../ai_sandbox_factory/containers/dev/security/reviewed-action.mjs', import.meta.url).href;
const hook = registerHooks({ resolve(specifier, context, nextResolve) {
  if (context.parentURL === adapter && Object.hasOwn(dependencies, specifier)) {
    return { url: 'data:text/javascript,' + encodeURIComponent(dependencies[specifier]), shortCircuit: true };
  }
  return nextResolve(specifier, context);
} });
const { reviewedActions } = await import(adapter);
hook.deregister();

function harness(t, decision, mode = 'automatic') {
  const keys = ['PI_SANDBOX_CONTAINER', 'SANDBOX_APPROVAL_MODE'];
  const old = Object.fromEntries(keys.map(key => [key, process.env[key]]));
  process.env.PI_SANDBOX_CONTAINER = '1';
  process.env.SANDBOX_APPROVAL_MODE = mode;
  let confirmations = 0;
  let consumed = 0;
  const fixture = { current: true, broker: {
    review: async () => decision,
    consumeGrant() { consumed++; return true; },
  } };
  globalThis[Symbol.for(fixtureKey)] = fixture;
  t.after(() => {
    for (const key of keys) {
      if (old[key] === undefined) delete process.env[key];
      else process.env[key] = old[key];
    }
    delete globalThis[Symbol.for(fixtureKey)];
  });
  const approve = reviewedActions();
  return { fixture,
    confirmations: () => confirmations,
    consumed: () => consumed,
    run: () => approve({
      ctx: { cwd: '/workspace', hasUI: true,
        sessionManager: { getSessionId: () => 'synthetic-session' },
        ui: { async select() { confirmations++; return 'Allow once'; } } },
      toolCallId: 'synthetic-call', requestFacts: { surface: 'provider-connection' },
      title: 'Test connection?', details: ['Synthetic service'],
    }),
  };
}

test('automatic deferral preserves missing-information feedback without a human dialog', async t => {
  const run = harness(t, { kind: 'deny', denialSource: 'reviewer',
    review: { outcome: 'defer', rationale: 'The destination of the helper is not visible.' } });
  assert.deepEqual(await run.run(), {
    reason: 'Reviewer needs more information. The destination of the helper is not visible.',
  });
  assert.equal(run.confirmations(), 0);
  assert.equal(run.consumed(), 0);
});

for (const [source, review, label] of [
  ['reviewer', { outcome: 'deny' }, 'Reviewer denied access'],
  ['hard-deny', { outcome: 'deny' }, 'Blocked by sandbox policy'],
  ['reviewer', { outcome: 'deny', preflightBlocked: true }, 'Blocked by sandbox policy'],
  ['unavailable', { outcome: 'defer' }, 'Approval unavailable'],
  ['circuit-breaker', { outcome: 'deny' }, 'Approval unavailable'],
]) {
  test(`blocked ${source} decisions retain their actual cause: ${label}`, async t => {
    const run = harness(t, { kind: 'deny', denialSource: source, review: { ...review, rationale: 'Specific reason.' } });
    assert.deepEqual(await run.run(), { reason: label + '. Specific reason.' });
    assert.equal(run.confirmations(), 0);
    assert.equal(run.consumed(), 0);
  });
}

test('assisted deferral still asks for approval and an allowance consumes its grant', async t => {
  const decision = { kind: 'defer', review: { outcome: 'defer' },
    confirmation: { reason: 'Confirm the helper destination.', isCurrent: () => true } };
  const run = harness(t, decision, 'assisted');
  assert.deepEqual(await run.run(), {});
  assert.equal(run.confirmations(), 1);
  decision.kind = 'allow';
  decision.grant = { token: 'one-time-synthetic-grant' };
  assert.deepEqual(await run.run(), {});
  assert.equal(run.consumed(), 1);
  run.fixture.current = false;
  assert.deepEqual(await run.run(), { reason: 'The request was cancelled or changed.' });
  assert.equal(run.consumed(), 1);
});
