import { randomUUID } from 'node:crypto';
import { askInput, authorize, base, digest, unique } from './contracts.mjs';
import { retrieve } from './retrieval.mjs';

export function assignment(state, user, intent) {
  const stable = state?.stable ?? base;
  const trial = state?.trial;
  if (!trial || trial.strategy.action.intent !== intent) return { group: 'stable', strategy: stable, release: state?.epoch ?? null };
  const bucket = parseInt(digest(trial.id + '/' + user).slice(0, 8), 16) % 100;
  const treatment = bucket < trial.percent;
  return { group: treatment ? 'canary' : 'control', strategy: treatment ? trial.strategy : stable, release: trial.id };
}
export async function execute(svc, actor, input, replay) {
  const req = askInput.parse(input);
  authorize(actor, req.department);
  const { runtime, facts, memory } = svc;
  const stages = [], degraded = [];
  async function stage(name, fn, fallback) {
    const start = Date.now();
    try { const value = await fn(); stages.push({ name, ms: Date.now() - start, ok: true }); return value; }
    catch (err) {
      stages.push({ name, ms: Date.now() - start, ok: false });
      degraded.push(name + '_unavailable');
      return fallback;
    }
  }
  const state = replay ? null : await svc.releases.findOne({ _id: req.department });
  const initial = replay ? replay.context.filter(m => m.layer !== 'procedural') : await memory.build(actor, req, base);
  const { intent } = await stage('Intent', () => runtime.run('Intent', { question: req.question, context: initial }), { intent: 'other' });
  const assigned = replay ? { group: 'replay', strategy: replay.strategy, release: null } : assignment(state, actor.user, intent);
  const action = assigned.strategy.action?.intent === intent ? assigned.strategy.action : null;
  const context = action ? memory.withStrategy(initial, action) : initial;
  const calendar = action?.calendar ? context.filter(m => m.layer === 'organization' && m.type === 'calendar').map(m => m.text) : [];
  const glossary = ['综测=综合测评', '国奖=国家奖学金', '保研=推免', ...context.filter(m => m.type === 'glossary').map(m => m.text)];
  const rewritten = await stage('Rewrite', () => runtime.run('Rewrite', { question: req.question, intent, context, glossary, calendar }),
    { queries: [], entities: [] });
  const queries = unique([req.question, ...rewritten.queries, ...(action?.terms ?? []).map(t => req.question + ' ' + t),
    ...calendar.map(t => req.question + ' ' + t)]).slice(0, 12);
  const topK = action?.topK ?? 5;
  const retrieval = await stage('Retrieval', () => retrieve(svc, req.department, req.question, queries, topK),
    { evidence: [], degraded: [], lexicalIds: [], vectorIds: [], fusedIds: [] });
  degraded.push(...retrieval.degraded);
  const { evidence } = retrieval;
  const minEvidence = action?.minEvidence ?? 1;
  const enough = evidence.length >= minEvidence && (!action?.calendar || calendar.length > 0);
  const template = action?.template ?? 'clauses';
  const draft = await stage('Answer', () => enough ? runtime.run('Answer', {
    question: req.question, intent, evidence, template, calendar }) : { citations: [] }, { citations: [] });
  const verified = await stage('Verify', async () => {
    const ids = unique(draft.citations);
    if (ids.length < minEvidence || ids.some(id => !evidence.some(c => c.id === id))) return [];
    const selected = ids.map(id => evidence.find(c => c.id === id));
    const v = await runtime.run('Verify', { question: req.question, selected, calendar });
    if (!v.supported || !v.relevant) return [];
    const fresh = new Map((await facts.rows(req.department, ids)).map(c => [c.id, c]));
    if (ids.some(id => !fresh.has(id))) return [];
    return ids.map(id => fresh.get(id));
  }, []);
  const success = verified.length > 0;
  const trace = { _id: randomUUID(), at: new Date(), user: actor.user, ...req, intent,
    entities: rewritten.entities, context, stages, queries, topK, template, calendar, minEvidence,
    lexicalIds: retrieval.lexicalIds, vectorIds: retrieval.vectorIds, fusedIds: retrieval.fusedIds, evidenceIds: evidence.map(c => c.id),
    citationIds: verified.map(c => c.id), success, degraded, group: assigned.group, release: assigned.release,
    version: assigned.strategy.version, triggered: !!action, observations: [], reflection: success ? 'idle' : 'pending' };
  if (!replay) {
    await svc.traces.insertOne(trace);
    await memory.remember(actor, req, rewritten.entities).catch(() => {});
  }
  const answer = success ? verified.map((c, i) => (template === 'steps' ? (i + 1) + '. ' : '') +
    c.text + '〔' + c.title + ' ' + c.number + '〕').join('\n') : '当前有效条款不足以回答这个问题。';
  return { trace, output: { traceId: trace._id, status: success ? 'verified' : 'insufficient_evidence', answer, citations: verified, degraded } };
}
