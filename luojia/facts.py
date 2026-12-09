from pymongo.errors import DuplicateKeyError

from .contracts import Policy, compact, digest, now, require, timestamp


def prepare(policy: Policy):
    source = policy.model_dump()
    if policy.sourceText is None:
        source.pop("sourceText")
    original = policy.sourceText or "\n\n".join(f"{c.number}\n{c.text}" for c in policy.clauses)
    manifest = digest(compact(source))
    return {
        **source,
        "sourceHash": digest(original),
        "manifestHash": manifest,
        "status": "active",
        "clauses": [{**c.model_dump(), "id": digest(manifest + "\0" + c.number)} for c in policy.clauses],
    }


class Facts:
    def __init__(self, db, vectors):
        self.policies, self.versions, self.vectors = db.policies, db.policy_versions, vectors

    def publish(self, policy: Policy):
        new = prepare(policy)
        moment = timestamp(now())
        require(
            new["effective"] <= moment and (not new["expires"] or moment < new["expires"]),
            400,
            "版本须处于生效期",
        )
        key = policy.department + "/" + policy.policy
        current = self.policies.find_one({"_id": key})
        active = current["active"] if current else {}
        manifest = new["manifestHash"]
        if active.get("manifestHash") == manifest:
            return manifest
        require(active.get("version") == policy.previous, 409, "前序版本不匹配")
        used = [active, *(current or {}).get("archive", [])]
        require(all(v.get("version") != policy.version for v in used), 409, "版本号已使用")
        self.vectors.index(new)
        self.versions.update_one(
            {"_id": manifest}, {"$setOnInsert": {k: v for k, v in new.items() if k != "status"}}, upsert=True
        )
        try:
            if not current:
                self.policies.insert_one(
                    {"_id": key, "department": policy.department, "active": new, "archive": []}
                )
                return manifest
            archived = {k: active[k] for k in ("version", "previous", "manifestHash", "sourceHash")}
            changed = self.policies.update_one(
                {"_id": key, "active.manifestHash": active["manifestHash"]},
                {"$set": {"active": new}, "$push": {"archive": {**archived, "status": "archived"}}},
            )
            if changed.modified_count:
                return manifest
        except DuplicateKeyError:
            pass
        require(
            self.policies.find_one({"_id": key, "active.manifestHash": manifest}, {"_id": 1}),
            409,
            "版本已变更",
        )
        return manifest

    def rows(self, department, ids=None):
        if ids is not None and not ids:
            return []
        moment = timestamp(now())
        query = {
            "department": department,
            "active.status": "active",
            "active.effective": {"$lte": moment},
            "$or": [{"active.expires": None}, {"active.expires": {"$gt": moment}}],
        }
        if ids is not None:
            query["active.clauses.id"] = {"$in": list(ids)}
            ids = set(ids)
        rows = []
        for doc in self.policies.find(query, {"active": 1}):
            active = doc["active"]
            meta = {
                k: active[k]
                for k in ("department", "policy", "version", "title", "source", "sourceHash", "effective")
            }
            rows.extend({**c, **meta} for c in active["clauses"] if ids is None or c["id"] in ids)
        return rows
