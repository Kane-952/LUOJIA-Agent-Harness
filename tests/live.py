"""Run a real HTTP, model and storage integration test against isolated collections."""

from uuid import uuid4

from fastapi.testclient import TestClient

from luojia.api import create_app
from luojia.contracts import Actor, Policy, digest
from luojia.evolution import tick
from luojia.service import Service, Settings

from .test_harness import EXAMPLES


def run():
    config = Settings.load()
    suffix = uuid4().hex
    name = "luojia_test_" + suffix
    config = config.model_copy(update={"MONGO_DB": name, "MILVUS_COLLECTION": name})
    actor = Actor(user="reviewer_" + suffix, departments=["academic"], admin=True)
    token = uuid4().hex
    svc = Service(config)
    redis_key = f"luojia:academic:{actor.user}:sample"
    try:
        with TestClient(create_app(svc, {digest(token): actor}, worker=False)) as client:
            client.headers["Authorization"] = "Bearer " + token
            for version in ("v1", "v2"):
                policy = Policy.model_validate_json((EXAMPLES / f"policy-{version}.json").read_bytes())
                r = client.post("/admin/policies", json=policy.model_dump(exclude_unset=True))
                assert r.status_code == 200, r.text
            head = svc.db.policies.find_one({"department": "academic"})
            assert head["archive"][0]["status"] == "archived"
            reply = client.post(
                "/ask",
                json={
                    "department": "academic",
                    "session": "sample",
                    "question": "示例学院课程登记的咨询分机是多少？",
                },
            ).json()
            assert reply["status"] == "verified" and reply["degraded"] == [], reply
            assert "3208" in reply["answer"] and "3101" not in reply["answer"]
            assert all(
                c["version"] == "v2" and c["sourceHash"] == head["active"]["sourceHash"]
                for c in reply["citations"]
            )
            trace = client.get("/admin/trace", params={"id": reply["traceId"]}).json()
            assert len(trace["stages"]) == 5 and all(s["ok"] for s in trace["stages"])
            assert reply["citations"][0]["id"] in trace["lexicalIds"]
            assert set(trace["vectorIds"]) & {c["id"] for c in head["active"]["clauses"]}
            assert svc.redis.get(redis_key)
            feedback = {
                "traceId": reply["traceId"],
                "eventId": str(uuid4()),
                "type": "correction",
                "text": "请优先展示课程登记咨询分机。",
            }
            for _ in range(2):
                assert client.post("/feedback", json=feedback).status_code == 200
            assert (
                client.post(
                    "/admin/labels", json={"traceId": reply["traceId"], "expected": trace["citationIds"]}
                ).status_code
                == 200
            )
            tick(svc)
            result = svc.traces.find_one({"_id": reply["traceId"]})
            assert len(result["observations"]) == 1 and result["reflection"] == "done"
            assert svc.candidates.find_one({"_id": result["candidate"]})
            assert client.get("/admin/strategy", params={"department": "academic"}).status_code == 200
            print(reply["answer"], "—", result["cause"])
    finally:
        try:
            svc.vectors.connection().drop_collection(name, timeout=12)
        finally:
            try:
                svc.mongo.drop_database(name)
                svc.redis.delete(redis_key)
            finally:
                svc.close()


if __name__ == "__main__":
    run()
