import { randomUUID } from 'node:crypto';
import { z } from 'zod';
import { actions, authorize, base, check, digest, feedbackInput, unique } from './contracts.mjs';
import { execute } from './harness.mjs';

const negative = ['correction', 'dislike'];
const emptyState = department => ({ _id: department, rev: 0, stable: base, previous: null, trial: null, epoch: null, history: [] });
export async function observe(svc, actor, input) {
  const e = feedbackInput.parse(input);
  const owner = { _id: e.traceId, user: actor.user, department: { $in: actor.departments } };
  const event = { id: e.eventId, type: e.type, text: e.text, at: new Date() };
  const patch = { $push: { observations: event } };
  if (negative.includes(e.type) || e.type === 'followup') patch.$set = { reflection: 'pending' };
  const updated = await svc.traces.updateOne({ ...owner, 'observations.id': { $ne: e.eventId }, 'observations.49': { $exists: false } }, patch);
  if (!updated.modifiedCount) {
    const trace = await svc.traces.findOne(owner, { projection: { observations: 1 } });
    check(trace, 404, '记录不存在');
    check(trace.observations.some(o => o.id === e.eventId && o.type === e.type && o.text === e.text), 409, '事件冲突或反馈已满');
  }
}
export async function label(svc, actor, traceId, ids) {
  check(actor.admin, 403, '需要管理员身份');
  const trace = await svc.traces.findOne({ _id: z.uuid().parse(traceId) });
  check(trace, 404, '记录不存在');
  authorize(actor, trace.department);
  const expected = unique(z.array(z.string().regex(/^[0-9a-f]{64}$/)).max(8).parse(ids));
  check((await svc.facts.rows(trace.department, expected)).length === expected.length, 400, '目标必须为本部门现行条款');
  await svc.traces.updateOne({ _id: traceId }, { $set: { label: { expected, by: actor.user, at: new Date() } } });
}
export function score(trace, expected) {
  return trace.citationIds.length === expected.length && expected.every(id => trace.citationIds.includes(id)) &&
    trace.stages.every(s => s.ok) && trace.degraded.length === 0;
}
export function metrics(traces) {
  const count = traces.length;
  const successes = traces.filter(t => t.success && !t.observations.some(e => negative.includes(e.type))).length;
  const triggers = traces.filter(t => t.triggered).length;
  return { count, triggers, successes, successRate: count ? successes / count : null,
    verifierPasses: traces.filter(t => t.success).length, versions: unique(traces.map(t => t.version)) };
}
export function verdict(canary, control, minSamples) {
  if (Math.min(canary.count, control.count) < minSamples) return 'wait';
  if (canary.successRate < 0.75 || canary.successRate < control.successRate - 0.05) return 'rollback';
  return canary.successRate >= control.successRate ? 'promote' : 'wait';
}
async function change(svc, state, fields, event) {
  const result = await svc.releases.updateOne({ _id: state._id, rev: state.rev },
    { $set: fields, $inc: { rev: 1 }, $push: { history: { at: new Date(), ...event } } });
  return result.modifiedCount > 0;
}
async function reflect(svc) {
  const now = new Date(), tag = randomUUID();
  const t = await svc.traces.findOneAndUpdate({
    reflection: 'pending', $or: [{ leaseUntil: { $exists: false } }, { leaseUntil: { $lt: now } }] },
    { $set: { leaseUntil: new Date(+now + 120000), reflectTag: tag } }, { sort: { at: 1 }, returnDocument: 'after' });
  if (!t) return;
  const { cause, action } = await svc.runtime.run('Reflect', { question: t.question, intent: t.intent,
    queries: t.queries, evidenceIds: t.evidenceIds, verifier: t.success, observations: t.observations, degraded: t.degraded });
  const policy = actions.parse(action);
  const version = digest(JSON.stringify([t.department, cause, policy])).slice(0, 20);
  await svc.candidates.updateOne({ _id: version }, { $setOnInsert: { department: t.department, cause, strategy: { version, action: policy },
    status: 'candidate', checkedAt: new Date(0), createdAt: now }, $addToSet: { sources: t._id } }, { upsert: true });
  await svc.traces.updateOne({ _id: t._id, reflectTag: tag, observations: t.observations }, { $set: { reflection: 'done', cause, candidate: version },
    $unset: { leaseUntil: '', reflectTag: '' } });
}
async function replayCandidate(svc, limits) {
  const now = new Date();
  const c = await svc.candidates.findOneAndUpdate({ status: 'candidate', checkedAt: { $lt: new Date(+now - limits.retryMs) } },
    { $set: { checkedAt: now } }, { sort: { checkedAt: 1 }, returnDocument: 'after' });
  if (!c) return;
  await svc.releases.updateOne({ _id: c.department }, { $setOnInsert: emptyState(c.department) }, { upsert: true });
  const state = await svc.releases.findOne({ _id: c.department });
  if (state.trial) return;
  if (state.history.some(e => e.version === c._id)) {
    await svc.candidates.updateOne({ _id: c._id }, { $set: { status: 'evaluated' } });
    return;
  }
  const sourceQuestions = await svc.traces.distinct('question', { _id: { $in: c.sources } });
  const rows = await svc.traces.find({ department: c.department, _id: { $nin: c.sources }, 'label.expected': { $exists: true },
    intent: c.strategy.action.intent, question: { $nin: sourceQuestions } }).sort({ 'label.at': -1 }).limit(80).toArray();
  const seen = new Set(), pairs = [];
  for (const t of rows) {
    if (seen.has(t.question)) continue;
    const expected = t.label.expected;
    if ((await svc.facts.rows(c.department, expected)).length !== expected.length) continue;
    seen.add(t.question);
    const actor = { user: t.user, departments: [t.department] };
    const req = { department: t.department, session: t.session, question: t.question };
    const run = async strategy => (await execute(svc, actor, req, { strategy, context: t.context })).trace;
    const old = await run(state.stable), next = await run(c.strategy);
    if (old.degraded.length || next.degraded.length) return;
    pairs.push({ traceId: t._id, before: score(old, expected), after: score(next, expected), triggered: next.triggered });
    if (pairs.length === limits.replaySize) break;
  }
  if (pairs.length < limits.replaySize) return;
  const pass = pairs.every(p => !p.before || p.after) && pairs.some(p => !p.before && p.after && p.triggered);
  await svc.candidates.updateOne({ _id: c._id }, { $set: { replay: pairs, baseline: state.stable.version } });
  if (!pass) return;
  const trial = { id: randomUUID(), strategy: c.strategy, percent: limits.percent };
  if (await change(svc, state, { trial }, { event: 'canary', version: c._id, epoch: trial.id })) {
    await svc.candidates.updateOne({ _id: c._id }, { $set: { status: 'evaluated' } });
  }
}
export async function monitor(svc, minSamples) {
  for await (const state of svc.releases.find({ $or: [{ trial: { $ne: null } }, { previous: { $ne: null } }] })) {
    if (state.trial) {
      const trial = state.trial;
      const samples = async group => metrics(await svc.traces.find({ department: state._id, release: trial.id, group }).sort({ at: -1 }).limit(100).toArray());
      const canary = await samples('canary'), control = await samples('control');
      const decision = verdict(canary, control, minSamples);
      if (decision === 'wait') continue;
      const fields = decision === 'promote' ? { previous: state.stable, stable: trial.strategy, epoch: trial.id, trial: null } : { trial: null };
      await change(svc, state, fields, { event: decision, version: trial.strategy.version, canary, control });
    } else {
      const live = metrics(await svc.traces.find({ department: state._id, release: state.epoch, group: 'stable', triggered: true })
        .sort({ at: -1 }).limit(100).toArray());
      if (live.count >= minSamples && live.successRate < 0.75) {
        await change(svc, state, { stable: state.previous, previous: null, epoch: null },
          { event: 'rollback', version: state.stable.version, live });
      }
    }
  }
}
export const limits = { replaySize: 4, percent: 20, minSamples: 20, retryMs: 300000 };
export async function tick(svc, settings = limits) {
  await monitor(svc, settings.minSamples);
  // A failing model call must not starve previously generated candidates.
  const errors = [];
  for (const work of [() => reflect(svc), () => replayCandidate(svc, settings)]) {
    try { await work(); } catch (error) { errors.push(error); }
  }
  if (errors.length) throw errors[0];
}
