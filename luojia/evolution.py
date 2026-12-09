"""Feedback ingestion, paired trace replay and optimistic deployment transitions."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from pymongo import ReturnDocument

from .contracts import BASE, Actor, Ask, compact, digest, now, require
from .harness import execute

NEGATIVE = {"correction", "dislike"}


@dataclass(frozen=True)
class Limits:
    replay_size: int = 4
    percent: int = 20
    min_samples: int = 20
    retry_seconds: int = 300


def observe(svc, actor, event):
    owner = {"_id": event.traceId, "user": actor.user, "department": {"$in": actor.departments}}
    observation = {"id": event.eventId, "type": event.type, "text": event.text, "at": now()}
    patch = {"$push": {"observations": observation}}
    if event.type in NEGATIVE or event.type == "followup":
        patch["$set"] = {"reflection": "pending"}
    result = svc.traces.update_one(
        {**owner, "observations.id": {"$ne": event.eventId}, "observations.49": {"$exists": False}}, patch
    )
    if not result.modified_count:
        t = svc.traces.find_one(owner, {"observations": 1})
        require(t, 404, "记录不存在")
        match = any(
            (o["id"], o["type"], o["text"]) == (event.eventId, event.type, event.text)
            for o in t["observations"]
        )
        require(match, 409, "事件冲突或反馈已满")


def label(svc, actor, target):
    require(actor.admin, 403, "需要管理员身份")
    trace = svc.traces.find_one({"_id": target.traceId})
    require(trace, 404, "记录不存在")
    actor.authorize(trace["department"])
    expected = list(dict.fromkeys(target.expected))
    require(
        len(svc.facts.rows(trace["department"], expected)) == len(expected), 400, "目标必须为本部门现行条款"
    )
    svc.traces.update_one(
        {"_id": target.traceId}, {"$set": {"label": {"expected": expected, "by": actor.user, "at": now()}}}
    )


def metrics(traces):
    rows = list(traces)
    passed = sum(t["success"] for t in rows)
    successes = sum(t["success"] and not any(e["type"] in NEGATIVE for e in t["observations"]) for t in rows)
    return {
        "count": len(rows),
        "triggers": sum(t["triggered"] for t in rows),
        "successes": successes,
        "successRate": successes / len(rows) if rows else None,
        "verifierPasses": passed,
        "versions": list(dict.fromkeys(t["version"] for t in rows)),
    }


def verdict(canary, control, minimum):
    if min(canary["count"], control["count"]) < minimum:
        return "wait"
    rate, baseline = canary["successRate"], control["successRate"]
    if rate < 0.75 or rate < baseline - 0.05:
        return "rollback"
    return "promote" if rate >= baseline else "wait"


def change(svc, state, fields, **event):
    return svc.releases.update_one(
        {"_id": state["_id"], "rev": state["rev"]},
        {"$set": fields, "$inc": {"rev": 1}, "$push": {"history": {"at": now(), **event}}},
    ).modified_count


def reflect(svc):
    moment, tag = now(), str(uuid4())
    t = svc.traces.find_one_and_update(
        {
            "reflection": "pending",
            "$or": [{"leaseUntil": {"$exists": False}}, {"leaseUntil": {"$lt": moment}}],
        },
        {"$set": {"leaseUntil": moment + timedelta(minutes=2), "reflectTag": tag}},
        sort=[("at", 1)],
        return_document=ReturnDocument.AFTER,
    )
    if not t:
        return
    payload = {k: t[k] for k in ("question", "intent", "queries", "evidenceIds", "observations", "degraded")}
    result = svc.runtime.run("Reflect", {**payload, "verifier": t["success"]})
    cause, action = result["cause"], result["action"]
    version = digest(compact([t["department"], cause, action]))[:20]
    svc.candidates.update_one(
        {"_id": version},
        {
            "$setOnInsert": {
                "department": t["department"],
                "cause": cause,
                "strategy": {"version": version, "action": action},
                "status": "candidate",
                "checkedAt": datetime.fromtimestamp(0, timezone.utc),
                "createdAt": moment,
            },
            "$addToSet": {"sources": t["_id"]},
        },
        upsert=True,
    )
    svc.traces.update_one(
        {"_id": t["_id"], "reflectTag": tag, "observations": t["observations"]},
        {
            "$set": {"reflection": "done", "cause": cause, "candidate": version},
            "$unset": {"leaseUntil": "", "reflectTag": ""},
        },
    )


def scored(trace, expected):
    return (
        set(trace["citationIds"]) == set(expected)
        and all(s["ok"] for s in trace["stages"])
        and not trace["degraded"]
    )


def replay_candidate(svc, limits):
    moment = now()
    c = svc.candidates.find_one_and_update(
        {"status": "candidate", "checkedAt": {"$lt": moment - timedelta(seconds=limits.retry_seconds)}},
        {"$set": {"checkedAt": moment}},
        sort=[("checkedAt", 1)],
        return_document=ReturnDocument.AFTER,
    )
    if not c:
        return
    department, version = c["department"], c["_id"]
    svc.releases.update_one(
        {"_id": department},
        {
            "$setOnInsert": {
                "rev": 0,
                "stable": BASE,
                "previous": None,
                "trial": None,
                "epoch": None,
                "history": [],
            }
        },
        upsert=True,
    )
    state = svc.releases.find_one({"_id": department})
    if state["trial"]:
        return
    if any(e["version"] == version for e in state["history"]):
        svc.candidates.update_one({"_id": version}, {"$set": {"status": "evaluated"}})
        return
    excluded = svc.traces.distinct("question", {"_id": {"$in": c["sources"]}})
    rows = (
        svc.traces.find(
            {
                "department": department,
                "_id": {"$nin": c["sources"]},
                "label.expected": {"$exists": True},
                "intent": c["strategy"]["action"]["intent"],
                "question": {"$nin": excluded},
            }
        )
        .sort("label.at", -1)
        .limit(80)
    )
    seen, pairs = set(), []
    for t in rows:
        expected = t["label"]["expected"]
        if t["question"] in seen or len(svc.facts.rows(department, expected)) != len(expected):
            continue
        seen.add(t["question"])
        actor = Actor(user=t["user"], departments=[department])
        req = Ask(department=department, session=t["session"], question=t["question"])
        before, after = [
            execute(svc, actor, req, {"context": t["context"], "strategy": s})[0]
            for s in (state["stable"], c["strategy"])
        ]
        if before["degraded"] or after["degraded"]:
            return
        pairs.append(
            {
                "traceId": t["_id"],
                "before": scored(before, expected),
                "after": scored(after, expected),
                "triggered": after["triggered"],
            }
        )
        if len(pairs) == limits.replay_size:
            break
    if len(pairs) < limits.replay_size:
        return
    svc.candidates.update_one(
        {"_id": version}, {"$set": {"replay": pairs, "baseline": state["stable"]["version"]}}
    )
    if any(p["before"] and not p["after"] for p in pairs) or not any(
        not p["before"] and p["after"] and p["triggered"] for p in pairs
    ):
        return
    trial = {"id": str(uuid4()), "strategy": c["strategy"], "percent": limits.percent}
    if change(svc, state, {"trial": trial}, event="canary", version=version, epoch=trial["id"]):
        svc.candidates.update_one({"_id": version}, {"$set": {"status": "evaluated"}})


def monitor(svc, minimum):
    def samples(department, release, group, **extra):
        return metrics(
            svc.traces.find({"department": department, "release": release, "group": group, **extra})
            .sort("at", -1)
            .limit(100)
        )

    for state in svc.releases.find({"$or": [{"trial": {"$ne": None}}, {"previous": {"$ne": None}}]}):
        department, trial = state["_id"], state["trial"]
        if trial:
            canary = samples(department, trial["id"], "canary")
            control = samples(department, trial["id"], "control")
            decision = verdict(canary, control, minimum)
            if decision == "wait":
                continue
            fields = {"trial": None}
            if decision == "promote":
                fields.update(previous=state["stable"], stable=trial["strategy"], epoch=trial["id"])
            change(
                svc,
                state,
                fields,
                event=decision,
                version=trial["strategy"]["version"],
                canary=canary,
                control=control,
            )
        else:
            live = samples(department, state["epoch"], "stable", triggered=True)
            if live["count"] >= minimum and live["successRate"] < 0.75:
                change(
                    svc,
                    state,
                    {"stable": state["previous"], "previous": None, "epoch": None},
                    event="rollback",
                    version=state["stable"]["version"],
                    live=live,
                )


def tick(svc, limits=Limits()):
    monitor(svc, limits.min_samples)
    try:
        reflect(svc)
    finally:
        replay_candidate(svc, limits)
