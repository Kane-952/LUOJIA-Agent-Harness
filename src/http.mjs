import { createServer } from 'node:http';
import { z, ZodError } from 'zod';
import { authorize, check, digest, id, policyInput } from './contracts.mjs';
import { label, metrics, observe } from './evolution.mjs';
import { execute } from './harness.mjs';
import { memoryInput } from './memory.mjs';

async function json(req) {
  const chunks = [];
  let bytes = 0;
  for await (const chunk of req) {
    bytes += chunk.length;
    check(bytes <= 2_000_000, 413, '请求体过大');
    chunks.push(chunk);
  }
  try { return JSON.parse(Buffer.concat(chunks).toString('utf8')); } catch { check(false, 400, 'JSON 格式错误'); }
}
export function httpServer(svc, principals) {
  return createServer({ requestTimeout: 30000 }, async (req, res) => {
    const send = (code, payload) => {
      res.writeHead(code, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' });
      res.end(JSON.stringify(payload));
    };
    try {
      const token = /^Bearer ([^\s]+)$/.exec(req.headers.authorization ?? '')?.[1];
      const actor = token && principals[digest(token)];
      check(actor, 401, '身份凭据无效');
      const url = new URL(req.url, 'http://localhost');
      const route = req.method + ' ' + url.pathname;
      if (route === 'POST /ask') return send(200, (await execute(svc, actor, await json(req))).output);
      if (route === 'POST /feedback') { await observe(svc, actor, await json(req)); return send(200, { saved: true }); }
      if (route === 'POST /memory') {
        const m = memoryInput.parse(await json(req));
        authorize(actor, m.department);
        check(m.layer === 'semantic' ? m.type === 'preference' : actor.admin && m.type !== 'preference', 403, '无权写入此记忆层');
        await svc.memory.put(actor, m);
        return send(200, { saved: true });
      }
      check(actor.admin, 403, '需要管理员身份');
      if (route === 'POST /admin/policies') {
        const p = policyInput.parse(await json(req));
        authorize(actor, p.department);
        await svc.vectors.init();
        return send(200, { manifestHash: await svc.facts.publish(p) });
      }
      if (route === 'POST /admin/labels') {
        const { traceId, expected } = await json(req);
        await label(svc, actor, traceId, expected);
        return send(200, { saved: true });
      }
      if (route === 'GET /admin/strategy') {
        const department = id.parse(url.searchParams.get('department'));
        authorize(actor, department);
        const state = await svc.releases.findOne({ _id: department });
        const candidates = await svc.candidates.find({ department }).sort({ createdAt: -1 }).limit(20).toArray();
        const recent = await svc.traces.find({ department }).sort({ at: -1 }).limit(500).toArray();
        const versions = Object.fromEntries([...new Set(recent.map(t => t.version))].map(v => [v, metrics(recent.filter(t => t.version === v))]));
        return send(200, { state, candidates, versions });
      }
      if (route === 'GET /admin/trace') {
        const trace = await svc.traces.findOne({ _id: z.uuid().parse(url.searchParams.get('id')), department: { $in: actor.departments } });
        check(trace, 404, '记录不存在');
        return send(200, trace);
      }
      check(false, 404, '接口不存在');
    } catch (err) {
      const code = err instanceof ZodError ? 400 : err.status >= 400 && err.status < 500 ? err.status : 503;
      send(code, { error: err instanceof ZodError ? '输入字段无效' : code === 503 ? '依赖服务暂不可用' : err.message });
    }
  });
}
