import { check, digest, policyInput } from './contracts.mjs';

function prepare(input) {
  const p = policyInput.parse(input);
  p.effective = new Date(p.effective).toISOString();
  if (p.expires) p.expires = new Date(p.expires).toISOString();
  const sourceText = p.sourceText ?? p.clauses.map(c => c.number + '\n' + c.text).join('\n\n');
  const sourceHash = digest(sourceText);
  const manifestHash = digest(JSON.stringify(p));
  return { ...p, sourceHash, manifestHash, status: 'active',
    clauses: p.clauses.map(c => ({ ...c, id: digest(manifestHash + '\0' + c.number) })) };
}
export class Facts {
  constructor(collection, versions, vectors) { Object.assign(this, { collection, versions, vectors }); }
  async publish(input) {
    const next = prepare(input);
    const key = next.department + '/' + next.policy;
    // Future versions can be submitted at their effective time. The current head stays readable until then.
    const now = Date.now();
    check(Date.parse(next.effective) <= now && (!next.expires || Date.parse(next.expires) > now), 400, '版本须处于生效期');
    const old = await this.collection.findOne({ _id: key });
    if (old?.active?.manifestHash === next.manifestHash) return next.manifestHash;
    check((old?.active?.version ?? null) === next.previous, 409, '前序版本不匹配');
    check(![old?.active, ...(old?.archive ?? [])].some(p => p?.version === next.version), 409, '版本号已使用');
    // Stage immutable vector ids first. Readers always resolve ids against the active Mongo head.
    await this.vectors.index(next);
    const { status, ...snapshot } = next;
    await this.versions.updateOne({ _id: next.manifestHash }, { $setOnInsert: snapshot }, { upsert: true });
    try {
      if (!old) await this.collection.insertOne({ _id: key, department: next.department, active: next, archive: [] });
      else {
        const result = await this.collection.updateOne({ _id: key, 'active.manifestHash': old.active.manifestHash },
          { $set: { active: next }, $push: { archive: { version: old.active.version, previous: old.active.previous,
            manifestHash: old.active.manifestHash, sourceHash: old.active.sourceHash, status: 'archived' } } });
        check(result.modifiedCount === 1, 409, '版本已变更');
      }
    } catch (err) {
      if (err.code !== 11000 && err.status !== 409) throw err;
      const winner = await this.collection.findOne({ _id: key }, { projection: { 'active.manifestHash': 1 } });
      check(winner?.active?.manifestHash === next.manifestHash, 409, '版本已变更');
    }
    return next.manifestHash;
  }
  async rows(department, ids) {
    if (ids && !ids.length) return [];
    const now = new Date().toISOString();
    const filter = { department, 'active.status': 'active', 'active.effective': { $lte: now },
      $or: [{ 'active.expires': null }, { 'active.expires': { $gt: now } }] };
    if (ids) filter['active.clauses.id'] = { $in: ids };
    const result = [];
    for await (const { active: p } of this.collection.find(filter, { projection: { active: 1 } })) {
      for (const c of p.clauses) if (!ids || ids.includes(c.id)) result.push({ ...c, policy: p.policy, version: p.version,
        department, title: p.title, source: p.source, sourceHash: p.sourceHash, effective: p.effective });
    }
    return result;
  }
}
