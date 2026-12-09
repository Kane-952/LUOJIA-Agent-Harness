// Opt-in end-to-end check. Every run owns a fresh database and vector collection.
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { once } from 'node:events';
import { settings, connect } from '../src/service.mjs';
import { digest } from '../src/contracts.mjs';
import { httpServer } from '../src/http.mjs';
import { tick } from '../src/evolution.mjs';

const suffix = randomUUID().replaceAll('-', '');
const token = randomUUID();
const actor = { user: 'reviewer_' + suffix, departments: ['academic'], admin: true };
const redisKey = 'luojia:academic:' + actor.user + ':sample';
const e = settings({ ...process.env, MONGO_DB: 'luojia_test_' + suffix, MILVUS_COLLECTION: 'luojia_test_' + suffix,
  PRINCIPALS_JSON: JSON.stringify({ [digest(token)]: actor }) });
const svc = await connect(e);
const server = httpServer(svc, e.principals).listen(0, '127.0.0.1');
await once(server, 'listening');
const url = 'http://127.0.0.1:' + server.address().port;
async function post(route, body, code = 200, key = token) {
  const r = await fetch(url + route, { method: 'POST', headers: { authorization: 'Bearer ' + key, 'content-type': 'application/json' },
    body: JSON.stringify(body) });
  const result = await r.json(); assert.equal(r.status, code, route + ' ' + JSON.stringify(result)); return result;
}
try {
  const req = { department: 'academic', session: 'sample', question: '示例学院课程登记的咨询分机是多少？' };
  await post('/ask', req, 401, 'wrong');
  await post('/ask', { ...req, department: 'finance' }, 403);
  for (const version of ['v1', 'v2']) {
    const manifest = JSON.parse(await readFile(new URL('../examples/policy-' + version + '.json', import.meta.url)));
    await svc.vectors.init(); // Surface adapter errors directly in integration runs.
    await post('/admin/policies', manifest);
  }
  const stored = await svc.facts.collection.findOne({ department: 'academic' });
  assert.equal(stored.archive[0].status, 'archived');
  const result = await post('/ask', req);
  assert.deepEqual(result.degraded, []);
  assert.equal(result.status, 'verified'); assert.match(result.answer, /3208/); assert.doesNotMatch(result.answer, /3101/);
  assert.ok(result.citations.every(c => c.version === 'v2' && c.sourceHash === stored.active.sourceHash));
  const trace = await svc.traces.findOne({ _id: result.traceId });
  assert.equal(trace.stages.filter(s => s.ok).length, 5);
  assert.ok(trace.vectorIds.some(id => stored.active.clauses.some(c => c.id === id)), 'Milvus must return a current id');
  assert.ok(trace.lexicalIds.includes(result.citations[0].id), 'BM25 must recall the cited clause');
  assert.ok(await svc.redis.get(redisKey));
  const feedback = { eventId: randomUUID(), traceId: trace._id, type: 'correction', text: '请在回答中优先展示课程登记的咨询分机。' };
  await post('/feedback', feedback); await post('/feedback', feedback);
  await post('/admin/labels', { traceId: trace._id, expected: result.citations.map(c => c.id) });
  await tick(svc);
  const reflected = await svc.traces.findOne({ _id: trace._id });
  assert.equal(reflected.observations.length, 1); assert.equal(reflected.reflection, 'done');
  assert.ok(await svc.candidates.findOne({ _id: reflected.candidate }));
  console.log(JSON.stringify({ answer: result.answer, stages: trace.stages, degraded: result.degraded, cause: reflected.cause,
    active: stored.active.version, archived: stored.archive[0].version }, null, 2));
} finally {
  server.close();
  await svc.vectors.db.dropCollection({ collection_name: e.MILVUS_COLLECTION }).catch(() => {});
  await svc.traces.client.db(e.MONGO_DB).dropDatabase().catch(() => {});
  await svc.redis.del(redisKey).catch(() => {});
  await svc.close();
}
