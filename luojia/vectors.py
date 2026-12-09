import json
from threading import RLock

import httpx
from pymilvus import DataType, MilvusClient


class Models:
    def __init__(self, url):
        self.http = httpx.Client(base_url=url.rstrip("/") + "/", timeout=12)

    def call(self, route, **payload):
        reply = self.http.post(route, json=payload)
        reply.raise_for_status()
        return reply.json()

    def embed(self, texts):
        return self.call("embed", texts=texts)["vectors"]

    def rank(self, question, texts):
        return self.call("rank", question=question, texts=texts)["scores"]


class Vectors:
    def __init__(self, address, token, name, dimension, models):
        self.uri = address if "://" in address else "http://" + address
        self.token, self.name, self.dimension, self.models = token, name, dimension, models
        self.lock = RLock()
        self.client = None

    def connection(self):
        with self.lock:
            if self.client is None:
                self.client = MilvusClient(uri=self.uri, token=self.token, timeout=12)
            return self.client

    def ensure_collection(self):
        with self.lock:
            db = self.connection()
            if not db.has_collection(self.name, timeout=12):
                schema = db.create_schema(auto_id=False, enable_dynamic_field=False)
                schema.add_field("id", DataType.VARCHAR, max_length=64, is_primary=True)
                schema.add_field("department", DataType.VARCHAR, max_length=64)
                schema.add_field("vector", DataType.FLOAT_VECTOR, dim=self.dimension)
                db.create_collection(self.name, schema=schema, timeout=12)
            if not db.list_indexes(self.name, timeout=12):
                indexes = db.prepare_index_params()
                indexes.add_index(
                    "vector", index_name="semantic", index_type="FLAT", metric_type="COSINE", params={}
                )
                db.create_index(self.name, indexes, timeout=12)
            db.load_collection(self.name, timeout=12)

    def index(self, policy):
        self.ensure_collection()
        for offset in range(0, len(policy["clauses"]), 24):
            batch = policy["clauses"][offset : offset + 24]
            embeddings = self.models.embed([f"{policy['title']} {c['number']} {c['text']}" for c in batch])
            rows = [
                {"id": c["id"], "department": policy["department"], "vector": v}
                for c, v in zip(batch, embeddings, strict=True)
            ]
            self.connection().upsert(self.name, rows, timeout=12)

    def search(self, department, queries, limit):
        results = self.connection().search(
            self.name,
            self.models.embed(queries),
            anns_field="vector",
            limit=limit,
            filter="department == " + json.dumps(department),
            consistency_level="Strong",
            search_params={"metric_type": "COSINE"},
            timeout=12,
        )
        return [[hit["id"] for hit in hits] for hits in results]

    def close(self):
        if self.client is not None:
            self.client.close()
