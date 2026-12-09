import { createHash } from 'node:crypto';
import { z } from 'zod';

export const id = z.string().regex(/^[A-Za-z0-9_-]{1,64}$/);
export const digest = value => createHash('sha256').update(value).digest('hex');
export const unique = values => [...new Set(values)];
export const short = z.string().trim().min(1).max(160);
export const intents = z.enum(['contact', 'deadline', 'procedure', 'eligibility', 'other']);
export const causes = z.enum(['retrieval', 'intent', 'generation', 'knowledge_gap']);
export const actions = z.object({
  kind: z.enum(['Skill', 'Hook', 'Rule']),
  intent: intents,
  terms: z.array(short).max(5).default([]),
  topK: z.number().int().min(1).max(12).default(5),
  template: z.enum(['clauses', 'steps']).default('clauses'),
  calendar: z.boolean().default(false),
  minEvidence: z.number().int().min(1).max(4).default(1),
}).strict();
export const base = { version: 'baseline', action: null };
export function check(ok, status, message) {
  if (!ok) throw Object.assign(new Error(message), { status });
}
export const askInput = z.object({ department: id, session: id, question: z.string().trim().min(1).max(1800) }).strict();
export const actorSchema = z.object({ user: id, departments: z.array(id).min(1), admin: z.boolean().default(false) });
export const eventType = z.enum(['like', 'dislike', 'correction', 'followup', 'copy']);
export const feedbackInput = z.object({ traceId: z.uuid(), eventId: z.uuid(), type: eventType, text: z.string().trim().max(1000).default('') }).strict();
export const policyInput = z.object({
  department: id, policy: id, version: id, previous: id.nullable(), title: short,
  source: z.string().trim().min(1).max(500), effective: z.iso.datetime(), expires: z.iso.datetime().nullable().default(null),
  sourceText: z.string().min(1).max(500000).optional(),
  clauses: z.array(z.object({ number: short, text: z.string().trim().min(1).max(3000) }).strict()).min(1).max(400),
}).strict().refine(p => new Set(p.clauses.map(c => c.number)).size === p.clauses.length, '条款号重复')
  .refine(p => !p.expires || Date.parse(p.expires) > Date.parse(p.effective), '失效日期必须晚于生效日期')
  .refine(p => p.sourceText === undefined || p.clauses.every(c => p.sourceText.includes(c.text)), '条款必须在原始文本中出现');
export function authorize(actor, department) {
  check(actor.departments.includes(department), 403, '无此部门权限');
}
export const roles = {
  Intent: z.object({ intent: intents }),
  Rewrite: z.object({ queries: z.array(short).max(4), entities: z.array(short).max(6) }),
  Answer: z.object({ citations: z.array(z.string().regex(/^[a-f0-9]{64}$/)).max(8) }),
  Verify: z.object({ supported: z.boolean(), relevant: z.boolean() }),
  Reflect: z.object({ cause: causes, action: actions }),
};
