import json
import os
from contextlib import ExitStack

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from pymongo import MongoClient
from redis import Redis

from .contracts import Actor, Hash
from .facts import Facts
from .memory import Memory
from .runtime import PiRuntime
from .vectors import Models, Vectors


class Settings(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    MONGO_URL: str = "mongodb://127.0.0.1:27017"
    MONGO_DB: str = Field("luojia_harness", pattern=r"^[A-Za-z0-9_]+$")
    REDIS_URL: str = "redis://127.0.0.1:6379"
    MILVUS_ADDRESS: str = "127.0.0.1:19530"
    MILVUS_TOKEN: str = ""
    MILVUS_COLLECTION: str = Field("luojia_clauses", pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    VECTOR_DIM: int = Field(512, gt=0)
    MODEL_SERVICE: str = Field("http://127.0.0.1:8763", pattern=r"^https?://")
    PI_BASE_URL: str = Field(pattern=r"^https?://")
    PI_API_KEY: str = Field(min_length=1, repr=False)
    PI_MODEL: str = Field(min_length=1)
    PI_TIMEOUT_MS: int = Field(25000, ge=500, le=120000)
    PRINCIPALS_JSON: str
    PORT: int = Field(8787, ge=1, le=65535)

    @classmethod
    def load(cls):
        from dotenv import load_dotenv

        load_dotenv(".env")
        return cls.model_validate({name: os.environ[name] for name in cls.model_fields if name in os.environ})

    def principals(self):
        actors = TypeAdapter(dict[Hash, Actor]).validate_python(json.loads(self.PRINCIPALS_JSON))
        if not actors:
            raise ValueError("需要配置 PRINCIPALS_JSON")
        return actors


class Service:
    def __init__(self, config):
        self.config = config
        with ExitStack() as stack:
            self.mongo = MongoClient(
                config.MONGO_URL, tz_aware=True, serverSelectionTimeoutMS=4000, socketTimeoutMS=10000
            )
            stack.callback(self.mongo.close)
            self.db = self.mongo[config.MONGO_DB]
            self.redis = Redis.from_url(
                config.REDIS_URL, decode_responses=True, socket_connect_timeout=3, socket_timeout=1.5
            )
            stack.callback(self.redis.close)
            self.models = Models(config.MODEL_SERVICE)
            stack.callback(self.models.http.close)
            self.vectors = Vectors(
                config.MILVUS_ADDRESS,
                config.MILVUS_TOKEN,
                config.MILVUS_COLLECTION,
                config.VECTOR_DIM,
                self.models,
            )
            stack.callback(self.vectors.close)
            self.facts = Facts(self.db, self.vectors)
            self.traces, self.releases, self.candidates = self.db.traces, self.db.releases, self.db.candidates
            self.memory = Memory(self.redis, self.db.memory, self.traces)
            self.runtime = PiRuntime(
                config.PI_BASE_URL, config.PI_API_KEY, config.PI_MODEL, config.PI_TIMEOUT_MS
            )
            self.db.policies.create_index([("department", 1), ("active.clauses.id", 1)])
            self.traces.create_index([("department", 1), ("user", 1), ("session", 1), ("at", -1)])
            self.traces.create_index([("reflection", 1), ("leaseUntil", 1), ("at", 1)])
            self.traces.create_index([("department", 1), ("release", 1), ("group", 1), ("at", -1)])
            self.db.memory.create_index(
                [("department", 1), ("owner", 1), ("layer", 1), ("key", 1)], unique=True
            )
            self.db.memory.create_index("expires", expireAfterSeconds=0)
            self.resources = stack.pop_all()

    def close(self):
        self.resources.close()
