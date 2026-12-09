"""Exercise the feedback worker on a real MongoDB with deterministic model decisions."""

import os
from datetime import timedelta
from unittest.mock import Mock
from uuid import uuid4

from dotenv import load_dotenv
from pymongo import MongoClient

from luojia import evolution
from luojia.contracts import (
    BASE,
    Actor,
    Feedback,
    Label,
    MemoryRecord,
    Problem,
    now,
    timestamp,
)
from luojia.harness import assignment, execute
from luojia.memory import Memory

from .test_harness import ACTION, ACTOR, ITEM, fixture, request


def run():
    load_dotenv(".env")
    name = "luojia_release_test_" + uuid4().hex
    with MongoClient(
        os.environ.get("MONGO_URL", "mongodb://127.0.0.1:27017"), tz_aware=True, serverSelectionTimeoutMS=4000
    ) as mongo:
        db = mongo[name]
        svc, _ = fixture()
        svc.traces, svc.candidates, svc.releases = db.traces, db.candidates, db.releases
        svc.memory = Memory(Mock(get=Mock(return_value=None)), db.memory, db.traces)
        admin = ACTOR.model_copy(update={"admin": True})

        def choose(role, payload):
            if role == "Answer":
                use = payload["template"] == "steps" or payload["question"].startswith("对照")
                return {"citations": [ITEM["id"]] if use else []}
            return {
                "Intent": {"intent": "procedure"},
                "Verify": {"supported": True, "relevant": True},
                "Rewrite": {"queries": [], "entities": []},
                "Reflect": {"cause": "generation", "action": ACTION},
            }[role]

        svc.runtime.run.side_effect = choose
        limits = evolution.Limits(replay_size=4, percent=50, min_samples=2, retry_seconds=0)
        try:
            own = MemoryRecord(
                department="academic",
                key="summary",
                layer="semantic",
                type="preference",
                text="本人偏好",
                expires=timestamp(now() + timedelta(days=1)),
            )
            svc.memory.put(ACTOR, own)
            svc.memory.put(
                Actor(user="other", departments=["academic"]), own.model_copy(update={"text": "他人偏好"})
            )
            calendar = own.model_copy(
                update={"layer": "organization", "type": "calendar", "text": "秋季校历"}
            )
            svc.memory.put(admin, calendar)
            svc.memory.put(admin, calendar.model_copy(update={"department": "finance"}))
            svc.memory.put(ACTOR, own.model_copy(update={"key": "past", "expires": "2020-01-01T00:00:00Z"}))
            assert [m["text"] for m in svc.memory.build(ACTOR, request())] == ["秋季校历", "本人偏好"]
            for question in ("材料是什么", "需要交什么", "如何办理", "申请怎么准备"):
                trace, _ = execute(svc, ACTOR, request(question))
                evolution.label(svc, admin, Label(traceId=trace["_id"], expected=[ITEM["id"]]))
                svc.traces.update_one({"_id": trace["_id"]}, {"$set": {"reflection": "done"}})
            source, _ = execute(svc, ACTOR, request("学生想登记课程"))
            feedback = Feedback(
                traceId=source["_id"], eventId=str(uuid4()), type="correction", text="请列出办理步骤"
            )
            evolution.observe(svc, ACTOR, feedback)
            try:
                evolution.observe(svc, Actor(user="other", departments=["academic"]), feedback)
            except Problem as e:
                assert e.status == 404
            else:
                raise AssertionError("foreign trace accepted")
            evolution.tick(svc, limits)
            state = svc.releases.find_one({"_id": "academic"})
            trial = state["trial"]
            candidate = svc.candidates.find_one({"_id": trial["strategy"]["version"]})
            assert len(candidate["replay"]) == 4 and all(
                p["after"] and not p["before"] and p["triggered"] for p in candidate["replay"]
            )
            cohorts = {"control": [], "canary": []}
            i = 0
            while min(map(len, cohorts.values())) < 2:
                actor = Actor(user=f"sample{i}", departments=["academic"])
                group = assignment(state, actor.user, "procedure")[0]
                if len(cohorts[group]) < 2:
                    cohorts[group].append(actor)
                    t, _ = execute(svc, actor, request("对照问答"))
                    assert t["group"] == group and t["triggered"] == (group == "canary")
                i += 1
            evolution.monitor(svc, 2)
            assert svc.releases.find_one({"_id": "academic"})["stable"]["version"] == candidate["_id"]
            for actor in cohorts["canary"]:
                trace, _ = execute(svc, actor, request("已发布策略请求"))
                evolution.observe(
                    svc, actor, Feedback(traceId=trace["_id"], eventId=str(uuid4()), type="dislike")
                )
            evolution.monitor(svc, 2)
            final = svc.releases.find_one({"_id": "academic"})
            assert [e["event"] for e in final["history"]] == ["canary", "promote", "rollback"]
            assert final["stable"] == BASE and not execute(svc, ACTOR, request("回滚后"))[0]["triggered"]
            print("4 paired replays, canary/control, promotion and rollback passed")
        finally:
            mongo.drop_database(name)


if __name__ == "__main__":
    run()
