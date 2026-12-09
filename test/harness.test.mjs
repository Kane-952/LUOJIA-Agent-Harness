import test from 'node:test';
import assert from 'node:assert/strict';
import { digest, base } from '../src/contracts.mjs';
import { assignment, execute } from '../src/harness.mjs';
import { lexicalIndex, rrf } from '../src/retrieval.mjs';
import { MemoryContextBuilder } from '../src/memory.mjs';
import { metrics, verdict } from '../src/evolution.mjs';

const row = { id: digest('current'), title: '课程登记', text: '课程登记咨询分机为 3208。', number: '第三条', department: 'academic' };
const req = { department: 'academic', question: '课程登记电话是多少？', session: 'A' };
const actor = { user: 'student', departments: ['academic'] };
function fixture() {
  const traces = [];
  const roles = { Intent: { intent: 'contact' }, Rewrite: { queries: ['咨询分机'], entities: ['课程登记'] },
    Answer: { citations: [row.id] }, Verify: { supported: true, relevant: true } };
  const memory = new MemoryContextBuilder(null, null, null, 900);
  memory.build = async () => [{ layer: 'organization', type: 'calendar', text: '秋季学期' }];
  memory.remember = async () => {};
  return { roles, traces, svc: { runtime: { run: async role => roles[role] }, memory,
    facts: { rows: async (_d, ids) => !ids || ids.includes(row.id) ? [row] : [] },
    vectors: { search: async () => [[digest('archived'), row.id]] }, models: { rank: async () => [1] },
    releases: { findOne: async () => null }, traces: { insertOne: async t => traces.push(t) } } };
}
test('DAG only publishes rehydrated, current evidence and records the verifier', async () => {
  const { svc, traces } = fixture();
  const { output } = await execute(svc, actor, req);
  assert.deepEqual(traces[0].stages.map(s => s.name), ['Intent', 'Rewrite', 'Retrieval', 'Answer', 'Verify']);
  assert.deepEqual(output.citations, [row]);
  assert.deepEqual(traces[0].evidenceIds, [row.id]);
  assert.equal(traces[0].success, true);
});
test('department permission is checked before reading state or memory', async () => {
  await assert.rejects(execute({}, actor, { ...req, department: 'finance' }), { status: 403 });
});
test('a version change during verification prevents publication', async () => {
  const { svc, roles } = fixture();
  svc.runtime.run = async role => {
    if (role === 'Verify') svc.facts.rows = async () => [];
    return roles[role];
  };
  assert.deepEqual((await execute(svc, actor, req)).output.citations, []);
});
for (const scenario of ['foreign citation', 'verifier rejection', 'verifier timeout', 'generation timeout']) {
  test(scenario + ' returns no policy answer', async () => {
    const { svc, roles } = fixture();
    if (scenario === 'foreign citation') roles.Answer.citations = [digest('FAQ')];
    if (scenario === 'verifier rejection') roles.Verify.supported = false;
    svc.runtime.run = async role => {
      if (role === 'Verify' && scenario === 'verifier timeout' || role === 'Answer' && scenario === 'generation timeout') throw Error('timeout');
      return roles[role];
    };
    const { output } = await execute(svc, actor, req);
    assert.equal(output.status, 'insufficient_evidence'); assert.deepEqual(output.citations, []);
  });
}
test('BM25 retains exact telephone and article terms, RRF combines ranks', () => {
  const lex = lexicalIndex([row, { ...row, id: 'other', number: '第二条', text: '电话 010-12345678' }]);
  assert.equal(lex('010-12345678', 1)[0], 'other');
  assert.equal(lex('第三条 3208', 1)[0], row.id);
  assert.equal(rrf([['a', 'b'], ['b', 'c']])[0], 'b');
});
test('vector outage falls back to scoped BM25 and is observable', async () => {
  const { svc } = fixture();
  svc.vectors.search = async () => { throw Error('offline'); };
  const { output } = await execute(svc, actor, req);
  assert.equal(output.status, 'verified'); assert.ok(output.degraded.includes('vector_unavailable'));
});
test('skill changes queries, depth, presentation and calendar in the executed trace', async () => {
  const { svc, traces } = fixture();
  const strategy = { version: 'v2', action: { intent: 'contact', terms: ['教务咨询'], topK: 9,
    template: 'steps', calendar: true, minEvidence: 1, kind: 'Hook' } };
  svc.releases.findOne = async () => ({ stable: strategy, epoch: 'epoch' });
  const { trace, output } = await execute(svc, actor, req);
  assert.equal(trace.topK, 9); assert.equal(trace.triggered, true); assert.equal(trace.version, 'v2');
  assert.ok(trace.queries.some(q => q.includes('教务咨询'))); assert.deepEqual(trace.calendar, ['秋季学期']);
  assert.match(output.answer, /^1\./); assert.equal(traces.length, 1);
  await execute(svc, actor, req, { context: trace.context, strategy: base });
  assert.equal(traces.length, 1, 'replay must not record a live impression');
});
test('version-stable bucketing and rollback compare matched controls', () => {
  const state = { stable: base, trial: { id: 'rollout3', percent: 20, strategy: { version: 'v2', action: { intent: 'contact' } } } };
  const groups = Array.from({ length: 100 }, (_, i) => assignment(state, String(i), 'contact').group);
  assert.ok(groups.includes('control') && groups.includes('canary'));
  assert.equal(assignment(state, '7', 'contact').group, groups[7]);
  assert.equal(assignment(state, '7', 'other').group, 'stable');
  const good = metrics([{ success: true, triggered: true, version: 'v1', observations: [] }]);
  const bad = metrics([{ success: true, triggered: true, version: 'v2', observations: [{ type: 'correction' }] }]);
  assert.equal(verdict(bad, good, 2), 'wait');
  assert.equal(verdict(bad, good, 1), 'rollback'); assert.equal(verdict(good, good, 1), 'promote');
});
