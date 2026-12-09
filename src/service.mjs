import { MongoClient } from 'mongodb';
import { createClient } from 'redis';
import { z } from 'zod';
import { actorSchema } from './contracts.mjs';
import { Facts } from './facts.mjs';
import { MemoryContextBuilder } from './memory.mjs';
import { PiRuntime } from './pi.mjs';
import { ModelService, Vectors } from './vectors.mjs';

export function settings(env = process.env) {
  const e = z.object({
    MONGO_URL: z.string().default('mongodb://127.0.0.1:27017'), MONGO_DB: z.string().regex(/^[a-zA-Z0-9_]+$/).default('luojia_harness'),
    REDIS_URL: z.string().default('redis://127.0.0.1:6379'), MILVUS_ADDRESS: z.string().default('127.0.0.1:19530'),
    MILVUS_TOKEN: z.string().optional(), MILVUS_COLLECTION: z.string().regex(/^[A-Za-z][A-Za-z0-9_]*$/).default('luojia_clauses'),
    VECTOR_DIM: z.coerce.number().int().positive().default(512), MODEL_SERVICE: z.url().default('http://127.0.0.1:8763'),
    PI_BASE_URL: z.url(), PI_API_KEY: z.string().min(1), PI_MODEL: z.string().min(1),
    PI_TIMEOUT_MS: z.coerce.number().int().min(500).max(120000).default(25000),
    PRINCIPALS_JSON: z.string(), PORT: z.coerce.number().int().min(1).max(65535).default(8787),
  }).parse(env);
  const principals = z.record(z.string().regex(/^[a-f0-9]{64}$/), actorSchema).parse(JSON.parse(e.PRINCIPALS_JSON));
  if (!Object.keys(principals).length) throw new Error('需要配置 PRINCIPALS_JSON');
  return { ...e, principals };
}
export async function connect(e) {
  const mongo = new MongoClient(e.MONGO_URL, { serverSelectionTimeoutMS: 4000, socketTimeoutMS: 10000 });
  const redis = createClient({ url: e.REDIS_URL, disableOfflineQueue: true,
    socket: { connectTimeout: 3000 }, commandOptions: { timeout: 1500 } });
  redis.on('error', () => {});
  const models = new ModelService(e.MODEL_SERVICE);
  const vectors = new Vectors({ address: e.MILVUS_ADDRESS, token: e.MILVUS_TOKEN || undefined,
    collection: e.MILVUS_COLLECTION, dimension: e.VECTOR_DIM }, models);
  const db = mongo.db(e.MONGO_DB);
  const traces = db.collection('traces'), records = db.collection('memory'), releases = db.collection('releases');
  const facts = new Facts(db.collection('policies'), db.collection('policy_versions'), vectors);
  const close = async () => {
    if (redis.isOpen) redis.destroy();
    await Promise.allSettled([mongo.close(), vectors.db.closeConnection()]);
  };
  try {
    await mongo.connect();
    await Promise.all([
      facts.collection.createIndex({ department: 1, 'active.clauses.id': 1 }),
      traces.createIndex({ department: 1, user: 1, session: 1, at: -1 }),
      traces.createIndex({ reflection: 1, leaseUntil: 1, at: 1 }), traces.createIndex({ department: 1, release: 1, group: 1, at: -1 }),
      records.createIndex({ department: 1, owner: 1, layer: 1, key: 1 }, { unique: true }), records.createIndex({ expires: 1 }, { expireAfterSeconds: 0 }),
    ]);
    void redis.connect().catch(() => {});
    return { facts, vectors, models, releases, traces, candidates: db.collection('candidates'), close,
      memory: new MemoryContextBuilder(redis, records, traces), redis,
      runtime: new PiRuntime({ url: e.PI_BASE_URL, key: e.PI_API_KEY, model: e.PI_MODEL, timeout: e.PI_TIMEOUT_MS }) };
  } catch (err) { await close(); throw err; }
}
