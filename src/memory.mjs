import { z } from 'zod';
import { id, short } from './contracts.mjs';

export const memoryInput = z.object({ department: id, layer: z.enum(['semantic', 'organization']),
  key: id, text: z.string().trim().min(1).max(700), type: z.enum(['preference', 'glossary', 'calendar', 'faq']),
  expires: z.iso.datetime() }).strict();
const authority = { procedural: 5, organization: 4, working: 3, episodic: 2, semantic: 1 };
const keyFor = (actor, req) => ['luojia', req.department, actor.user, req.session].join(':');
export class MemoryContextBuilder {
  constructor(redis, memory, traces, budget = 3000) { Object.assign(this, { redis, memory, traces, budget }); }
  withStrategy(context, action) {
    const strategy = { layer: 'procedural', type: 'strategy', text: JSON.stringify(action) };
    const result = [];
    for (const item of [strategy, ...context.filter(m => m.layer !== 'procedural')]) {
      if (Buffer.byteLength(JSON.stringify([...result, item])) <= this.budget) result.push(item);
    }
    return result;
  }
  async put(actor, input) {
    const m = memoryInput.parse(input);
    const owner = m.layer === 'semantic' ? actor.user : null;
    await this.memory.updateOne({ department: m.department, layer: m.layer, owner, key: m.key },
      { $set: { ...m, owner, updated: new Date(), expires: new Date(m.expires) } }, { upsert: true });
  }
  async build(actor, req, strategy) {
    const now = new Date();
    const [working, records, episodes] = await Promise.all([
      this.redis.get(keyFor(actor, req)).catch(() => null),
      this.memory.find({ department: req.department, expires: { $gt: now },
        $or: [{ layer: 'semantic', owner: actor.user }, { layer: 'organization', owner: null }] }).sort({ updated: -1 }).limit(100).toArray(),
      this.traces.find({ department: req.department, user: actor.user, session: req.session, at: { $gt: new Date(+now - 7 * 86400000) } },
        { projection: { question: 1, at: 1, entities: 1 } }).sort({ at: -1 }).limit(3).toArray(),
    ]);
    const candidates = records.map(m => ({ layer: m.layer, type: m.type, text: m.text, updated: +m.updated }));
    if (working) candidates.push({ layer: 'working', type: 'entities', text: working, updated: +now });
    for (const e of episodes) candidates.push({ layer: 'episodic', type: 'question', text: e.question, updated: +e.at });
    if (strategy.action) candidates.push({ layer: 'procedural', type: 'strategy', text: JSON.stringify(strategy.action), updated: +now });
    const context = [];
    for (const { updated, ...m } of candidates.sort((a, b) => authority[b.layer] - authority[a.layer] || b.updated - a.updated)) {
      // UTF-8 bytes upper-bound byte-pair tokens, including serialized field names and punctuation.
      if (Buffer.byteLength(JSON.stringify([...context, m])) <= this.budget) context.push(m);
    }
    return context;
  }
  async remember(actor, req, entities) {
    const clean = z.array(short).max(6).parse(entities);
    await this.redis.set(keyFor(actor, req), JSON.stringify(clean), { EX: 1800 });
  }
}
