import { MilvusClient, DataType } from '@zilliz/milvus2-sdk-node';

export class ModelService {
  constructor(url, timeout = 12000) { this.url = url; this.timeout = timeout; }
  async call(route, data) {
    const res = await fetch(this.url + route, { method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify(data), signal: AbortSignal.timeout(this.timeout) });
    if (!res.ok) throw new Error('model service ' + res.status);
    return res.json();
  }
  async embed(texts) { return (await this.call('/embed', { texts })).vectors; }
  async rank(question, texts) { return (await this.call('/rank', { question, texts })).scores; }
}
function checked(reply) {
  const status = reply.status ?? reply;
  if (status.error_code && status.error_code !== 'Success' || Number(status.code ?? 0) !== 0) throw new Error('Milvus: ' + status.reason);
  return reply;
}
export class Vectors {
  constructor({ address, token, collection, dimension }, models) {
    this.db = new MilvusClient({ address, token, timeout: 12000, __SKIP_CONNECT__: true });
    this.name = collection; this.dimension = dimension; this.models = models;
  }
  async ready() {
    if (!this.connection) {
      this.db.connect(MilvusClient.sdkInfo.version);
      this.connection = this.db.connectPromise.catch(err => { this.connection = null; throw err; });
    }
    await this.connection;
  }
  async init() {
    await this.ready();
    const opts = { collection_name: this.name };
    if (!checked(await this.db.hasCollection(opts)).value) {
      checked(await this.db.createCollection({ ...opts, fields: [
        { name: 'id', data_type: DataType.VarChar, max_length: 64, is_primary_key: true },
        { name: 'department', data_type: DataType.VarChar, max_length: 64 },
        { name: 'vector', data_type: DataType.FloatVector, dim: this.dimension },
      ] }));
    }
    const indexes = await this.db.listIndexes(opts);
    if (indexes.status?.code !== 700 && indexes.status?.error_code !== 'IndexNotExist' &&
        !/^no index on collection\b/.test(indexes.status?.reason ?? '')) checked(indexes);
    if (!indexes.indexes?.length) checked(await this.db.createIndex({ ...opts, field_name: 'vector', index_name: 'semantic',
      index_type: 'FLAT', metric_type: 'COSINE', params: {} }));
    checked(await this.db.loadCollectionSync(opts));
  }
  async index(policy) {
    await this.ready();
    for (let i = 0; i < policy.clauses.length; i += 24) {
      const batch = policy.clauses.slice(i, i + 24);
      const vectors = await this.models.embed(batch.map(c => [policy.title, c.number, c.text].join(' ')));
      checked(await this.db.upsert({ collection_name: this.name, data: batch.map((c, j) => ({
        id: c.id, department: policy.department, vector: vectors[j] })) }));
    }
  }
  async search(department, queries, limit) {
    await this.ready();
    const embeddings = await this.models.embed(queries);
    return Promise.all(embeddings.map(async vector => {
      const reply = checked(await this.db.search({ collection_name: this.name, data: [vector], anns_field: 'vector',
        filter: 'department == ' + JSON.stringify(department), limit, metric_type: 'COSINE', consistency_level: 'Strong', output_fields: ['id'] }));
      return reply.results.map(hit => hit.id);
    }));
  }
}
