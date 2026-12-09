// Real MongoDB release transitions with controlled pi outputs and retrieval fixtures.
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { MongoClient } from 'mongodb';
import { base, digest } from '../src/contracts.mjs';
import { execute, assignment } from '../src/harness.mjs';
import { observe, label, tick, monitor } from '../src/evolution.mjs';
import { MemoryContextBuilder } from '../src/memory.mjs';

const mongo = new MongoClient(process.env.MONGO_URL, { serverSelectionTimeoutMS: 4000 });
const db = mongo.db('luojia_release_test_' + randomUUID().replaceAll('-', ''));
const candidates = db.collection('candidates'), releases = db.collection('releases'), traces = db.collection('traces');
const student = { user: 'student', departments: ['academic'] };
const admin = { ...student, admin: true };
const department = 'academic';
const item = { id: digest('official'), title: '登记办法', number: '第一条', department, text: '申请材料包括成绩单。' };
const action = { kind: 'Skill', intent: 'procedure', terms: ['材料清单'], topK: 7, template: 'steps', calendar: false, minEvidence: 1 };
const memory = new MemoryContextBuilder({ get: async () => null, set: async () => {} }, db.collection('memory'), traces);
const lab = { traces, candidates, releases, memory, facts: { rows: async (_d, ids) => !ids || ids.includes(item.id) ? [item] : [] },
  vectors: { search: async () => [[item.id]] }, models: { rank: async () => [1] }, runtime: { run: async (role, payload) => {
    if (role === 'Intent') return { intent: 'procedure' };
    if (role === 'Rewrite') return { queries: [], entities: [] };
    if (role === 'Reflect') return { cause: 'generation', action };
    if (role === 'Answer') return { citations: payload.template === 'steps' || payload.question.startsWith('对照') ? [item.id] : [] };
    if (role === 'Verify') return { supported: true, relevant: true };
    throw Error('unknown role');
  } } };
const settings = { replaySize: 4, minSamples: 2, percent: 50, retryMs: 0 };
const request = question => ({ department, session: 'demo', question });
try {
  const expires = new Date(Date.now() + 86400000).toISOString();
  const own = { department, key: 'summary', layer: 'semantic', type: 'preference', text: '本人偏好', expires };
  await memory.put(student, own);
  await memory.put({ ...student, user: 'another' }, { ...own, text: '其他用户偏好' });
  await memory.put(admin, { ...own, layer: 'organization', type: 'calendar', text: '本部门秋季校历' });
  await memory.put(admin, { ...own, layer: 'organization', type: 'calendar', department: 'other', text: '其他部门校历' });
  await memory.put(student, { ...own, key: 'expired', text: '过期偏好', expires: '2020-01-01T00:00:00Z' });
  const context = await memory.build(student, request('示例'), base);
  assert.deepEqual(context.map(m => m.text), ['本部门秋季校历', '本人偏好']);
  assert.ok(Buffer.byteLength(JSON.stringify(memory.withStrategy(context, action))) <= memory.budget);
  // The four independently labeled questions predate the observed bad case.
  for (const q of ['材料是什么', '需要交什么', '如何办理', '申请怎么准备']) {
    const { trace } = await execute(lab, student, request(q));
    await label(lab, admin, trace._id, [item.id]);
    await traces.updateOne({ _id: trace._id }, { $set: { reflection: 'done' } });
  }
  const source = (await execute(lab, student, request('学生想登记课程'))).trace;
  const event = { traceId: source._id, eventId: randomUUID(), type: 'correction', text: '需要列出办理步骤' };
  await observe(lab, student, event);
  await assert.rejects(observe(lab, { ...student, user: 'other' }, event), { status: 404 });
  await tick(lab, settings);
  const state = await releases.findOne({ _id: department });
  assert.equal(state.stable.version, base.version); assert.ok(state.trial);
  const candidate = await candidates.findOne({ _id: state.trial.strategy.version });
  assert.equal(candidate.replay.length, 4); assert.ok(candidate.replay.every(p => p.after && !p.before && p.triggered));
  const users = { control: [], canary: [] };
  for (let i = 0; users.control.length < 2 || users.canary.length < 2; i++) {
    const name = 'sample' + i, group = assignment(state, name, 'procedure').group;
    if (users[group].length < 2) users[group].push(name);
  }
  for (const [group, members] of Object.entries(users)) for (const user of members) {
    const { trace } = await execute(lab, { ...student, user }, request('对照问答'));
    assert.equal(trace.group, group); assert.equal(trace.triggered, group === 'canary');
  }
  await monitor(lab, settings.minSamples);
  assert.equal((await releases.findOne({ _id: department })).stable.version, candidate._id);
  for (const user of users.canary) {
    const principal = { ...student, user };
    const { trace } = await execute(lab, principal, request('已发布策略请求'));
    await observe(lab, principal, { ...event, traceId: trace._id, eventId: randomUUID(), type: 'dislike' });
  }
  await monitor(lab, settings.minSamples);
  const final = await releases.findOne({ _id: department });
  assert.deepEqual(final.history.map(e => e.event), ['canary', 'promote', 'rollback']);
  assert.equal(final.stable.version, base.version);
  const after = await execute(lab, student, request('回滚后'));
  assert.equal(after.trace.triggered, false);
  console.log('4 paired replays, 2 canary + 2 control, promotion and automatic rollback passed');
} finally { await db.dropDatabase(); await mongo.close(); }
