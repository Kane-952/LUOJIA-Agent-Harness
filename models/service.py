"""Local BGE and cross-encoder inference for LUOJIA's retrieval service."""
import os
from threading import Lock

from fastapi import FastAPI
from pydantic import BaseModel, Field
from sentence_transformers import CrossEncoder, SentenceTransformer
import torch

torch.set_num_threads(int(os.getenv("MODEL_THREADS", "2")))
device = os.getenv("MODEL_DEVICE", "cpu")
encoder = SentenceTransformer(os.getenv("EMBEDDING_MODEL", "BAAI/bge-small-zh-v1.5"), device=device)
ranker = CrossEncoder(os.getenv("RERANKER_MODEL", "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"), device=device)
app = FastAPI(title="LUOJIA retrieval models")
lock = Lock()


class Texts(BaseModel):
    texts: list[str] = Field(min_length=1, max_length=64)


class Rank(Texts):
    question: str = Field(min_length=1, max_length=1800)


@app.post("/embed")
def embed(body: Texts):
    with lock:
        return {"vectors": encoder.encode(body.texts, normalize_embeddings=True).tolist()}


@app.post("/rank")
def rank(body: Rank):
    with lock:
        pairs = [(body.question, text) for text in body.texts]
        return {"scores": ranker.predict(pairs).reshape(-1).tolist()}
