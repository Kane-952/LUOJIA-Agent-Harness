import unicodedata
from collections import Counter
from math import isfinite, log1p

import regex

WORDS = regex.compile(r"[a-z0-9]+(?:[-.:/][a-z0-9]+)*|\p{Script=Han}+")


def tokenize(text):
    for word in WORDS.findall(unicodedata.normalize("NFKC", text).lower()):
        if word.isascii():
            yield word
        else:
            yield from word
            yield from (a + b for a, b in zip(word, word[1:]))


class BM25:
    def __init__(self, clauses):
        self.docs = []
        self.df = Counter()
        for clause in clauses:
            counts = Counter(tokenize(" ".join(clause[k] for k in ("title", "number", "text"))))
            self.df.update(counts.keys())
            self.docs.append((clause["id"], counts, counts.total()))
        self.average = sum(d[2] for d in self.docs) / max(len(self.docs), 1) or 1

    def search(self, query, limit):
        weights = {
            term: log1p((len(self.docs) - self.df[term] + 0.5) / (self.df[term] + 0.5))
            for term in dict.fromkeys(tokenize(query))
        }
        scores = []
        for key, counts, length in self.docs:
            norm = 1.2 * (0.25 + 0.75 * length / self.average)
            score = sum(
                weight * counts[term] * 2.2 / (counts[term] + norm)
                for term, weight in weights.items()
                if term in counts
            )
            if score:
                scores.append((-score, key))
        return [key for _, key in sorted(scores)[:limit]]


def rrf(ranks):
    scores = Counter()
    for ids in ranks:
        for i, key in enumerate(dict.fromkeys(ids)):
            scores[key] += 1 / (61 + i)
    return sorted(scores, key=lambda key: (-scores[key], key))


def retrieve(svc, department, question, queries, top_k):
    index = BM25(svc.facts.rows(department))
    depth = max(20, top_k * 3)
    lexical = [index.search(q, depth) for q in queries]
    degraded = []
    try:
        dense = svc.vectors.search(department, queries, depth)
    except Exception:
        dense = []
        degraded.append("vector_unavailable")
    fused = rrf([*lexical, *dense])
    active = {c["id"]: c for c in svc.facts.rows(department, fused)}
    pool = [active[key] for key in fused if key in active][:depth]
    if len(pool) > 1:
        try:
            scores = svc.models.rank(
                question, [" ".join(c[k] for k in ("title", "number", "text")) for c in pool]
            )
            if len(scores) != len(pool) or not all(map(isfinite, scores)):
                raise ValueError("invalid reranker scores")
            pool = [c for _, c in sorted(zip(scores, pool), key=lambda pair: -pair[0])]
        except Exception:
            degraded.append("reranker_unavailable")
    return {
        "evidence": pool[:top_k],
        "degraded": degraded,
        "lexicalIds": lexical[0],
        "vectorIds": list(dict.fromkeys(i for rank in dense for i in rank)),
        "fusedIds": fused[:depth],
    }
