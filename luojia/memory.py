from datetime import datetime, timedelta

from redis.exceptions import RedisError

from .contracts import compact, now

AUTHORITY = {"procedural": 5, "organization": 4, "working": 3, "episodic": 2, "semantic": 1}


def key_for(actor, req):
    return f"luojia:{req.department}:{actor.user}:{req.session}"


class Memory:
    def __init__(self, redis, records, traces, budget=3000):
        self.redis, self.records, self.traces, self.budget = redis, records, traces, budget

    def trim(self, items):
        result = []
        for item in items:
            if len(compact([*result, item]).encode()) <= self.budget:
                result.append(item)
        return result

    def with_strategy(self, context, action):
        strategy = {"layer": "procedural", "type": "strategy", "text": compact(action)}
        return self.trim([strategy, *(m for m in context if m["layer"] != "procedural")])

    def put(self, actor, record):
        owner = actor.user if record.layer == "semantic" else None
        key = {"department": record.department, "layer": record.layer, "owner": owner, "key": record.key}
        expires = datetime.fromisoformat(record.expires.replace("Z", "+00:00"))
        self.records.update_one(
            key,
            {"$set": {**record.model_dump(), "owner": owner, "updated": now(), "expires": expires}},
            upsert=True,
        )

    def build(self, actor, req):
        moment = now()
        scope = {
            "department": req.department,
            "expires": {"$gt": moment},
            "$or": [{"layer": "semantic", "owner": actor.user}, {"layer": "organization", "owner": None}],
        }
        records = self.records.find(scope).sort("updated", -1).limit(100)
        items = [(m["updated"], {k: m[k] for k in ("layer", "type", "text")}) for m in records]
        try:
            working = self.redis.get(key_for(actor, req))
        except RedisError:
            working = None
        if working:
            items.append((moment, {"layer": "working", "type": "entities", "text": working}))
        history = self.traces.find(
            {
                "department": req.department,
                "user": actor.user,
                "session": req.session,
                "at": {"$gt": moment - timedelta(days=7)},
            },
            {"question": 1, "at": 1},
        )
        items.extend(
            (t["at"], {"layer": "episodic", "type": "question", "text": t["question"]})
            for t in history.sort("at", -1).limit(3)
        )
        items.sort(key=lambda pair: (AUTHORITY[pair[1]["layer"]], pair[0]), reverse=True)
        return self.trim(m for _, m in items)

    def remember(self, actor, req, entities):
        try:
            self.redis.set(key_for(actor, req), compact(entities), ex=1800)
        except RedisError:
            pass
