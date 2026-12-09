import { unique } from './contracts.mjs';

export function tokenize(text) {
  const tokens = [];
  for (const word of text.normalize('NFKC').toLowerCase().match(/[a-z0-9]+(?:[-.:/][a-z0-9]+)*|\p{Script=Han}+/gu) ?? []) {
    if (/\p{Script=Han}/u.test(word)) {
      tokens.push(...word);
      for (let i = 1; i < word.length; i++) tokens.push(word.slice(i - 1, i + 1));
    } else tokens.push(word);
  }
  return tokens;
}
export function lexicalIndex(rows) {
  const df = new Map();
  const docs = rows.map(row => {
    const terms = tokenize([row.title, row.number, row.text].join(' '));
    const freq = new Map();
    for (const t of terms) freq.set(t, (freq.get(t) ?? 0) + 1);
    for (const t of freq.keys()) df.set(t, (df.get(t) ?? 0) + 1);
    return { id: row.id, freq, length: terms.length };
  });
  const avg = docs.reduce((s, d) => s + d.length, 0) / docs.length || 1;
  return (query, limit) => {
    const terms = unique(tokenize(query));
    return docs.map(d => {
      let score = 0;
      for (const t of terms) {
        const tf = d.freq.get(t);
        if (tf) score += Math.log(1 + (docs.length - df.get(t) + 0.5) / (df.get(t) + 0.5))
          * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * d.length / avg));
      }
      return { id: d.id, score };
    }).filter(r => r.score > 0).sort((a, b) => b.score - a.score || a.id.localeCompare(b.id)).slice(0, limit).map(r => r.id);
  };
}
export function rrf(lists) {
  const scores = new Map();
  for (const list of lists) unique(list).forEach((id, i) => scores.set(id, (scores.get(id) ?? 0) + 1 / (61 + i)));
  return [...scores.keys()].sort((a, b) => scores.get(b) - scores.get(a) || a.localeCompare(b));
}
export async function retrieve({ facts, vectors, models }, department, question, queries, topK) {
  const lexical = lexicalIndex(await facts.rows(department));
  const depth = Math.max(20, topK * 3);
  const lexicalRanks = queries.map(q => lexical(q, depth));
  let vectorRanks = [];
  const degraded = [];
  try { vectorRanks = await vectors.search(department, queries, depth); }
  catch { degraded.push('vector_unavailable'); }
  const fused = rrf([...lexicalRanks, ...vectorRanks]);
  const rows = await facts.rows(department, fused);
  const byId = new Map(rows.map(r => [r.id, r]));
  const pool = fused.map(id => byId.get(id)).filter(Boolean).slice(0, depth);
  let evidence = pool;
  if (pool.length > 1) {
    try {
      const scores = await models.rank(question, pool.map(c => [c.title, c.number, c.text].join(' ')));
      if (scores.length !== pool.length || !scores.every(Number.isFinite)) throw new Error('invalid scores');
      evidence = pool.map((row, i) => ({ row, score: scores[i] })).sort((a, b) => b.score - a.score).map(v => v.row);
    } catch { degraded.push('reranker_unavailable'); }
  }
  return { evidence: evidence.slice(0, topK), degraded, lexicalIds: lexicalRanks[0],
    vectorIds: unique(vectorRanks.flat()), fusedIds: fused.slice(0, depth) };
}
