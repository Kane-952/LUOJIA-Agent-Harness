import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient

from luojia.api import create_app
from luojia.contracts import BASE, Actor, Ask, Policy, Problem, digest
from luojia.evolution import metrics, verdict
from luojia.facts import prepare
from luojia.harness import assignment, execute
from luojia.memory import Memory
from luojia.retrieval import BM25, rrf

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
ACTOR = Actor(user="student", departments=["academic"])
ITEM = {
    "department": "academic",
    "id": digest("official"),
    "number": "第三条",
    "title": "课程登记",
    "text": "课程登记咨询分机为 3208。",
}
ACTION = {
    "kind": "Skill",
    "intent": "procedure",
    "terms": ["材料清单"],
    "topK": 7,
    "template": "steps",
    "calendar": False,
    "minEvidence": 1,
}


def request(question="课程登记的咨询分机？"):
    return Ask(department="academic", session="demo", question=question)


def fixture():
    svc = SimpleNamespace(
        **{k: Mock() for k in ("facts", "vectors", "models", "memory", "runtime", "releases", "traces")}
    )
    svc.facts.rows.side_effect = lambda department, ids=None: (
        [ITEM] if ids is None or ITEM["id"] in ids else []
    )
    svc.vectors.search.return_value = [[digest("archived"), ITEM["id"]]]
    svc.releases.find_one.return_value = None
    svc.memory.build.return_value = []
    responses = {
        "Intent": {"intent": "contact"},
        "Rewrite": {"queries": ["分机"], "entities": ["课程"]},
        "Answer": {"citations": [ITEM["id"]]},
        "Verify": {"supported": True, "relevant": True},
    }
    svc.runtime.run.side_effect = lambda role, payload: responses[role]
    return svc, responses


class HarnessTests(unittest.TestCase):
    def setUp(self):
        self.svc, self.roles = fixture()

    def run_turn(self):
        return execute(self.svc, ACTOR, request())

    def test_dag_and_citations(self):
        t, out = self.run_turn()
        self.assertEqual(
            [s["name"] for s in t["stages"]], ["Intent", "Rewrite", "Retrieval", "Answer", "Verify"]
        )
        self.assertEqual(t["evidenceIds"], [ITEM["id"]])
        self.assertEqual(out["citations"], [ITEM])
        self.assertTrue(t["success"])
        self.svc.traces.insert_one.assert_called_once()

    def test_scope_checked_before_retrieval(self):
        with self.assertRaises(Problem) as error:
            execute(self.svc, ACTOR, Ask(department="finance", session="a", question="分机？"))
        self.assertEqual(error.exception.status, 403)
        self.svc.memory.build.assert_not_called()

    def test_version_changes_between_selection_and_verification(self):
        self.svc.facts.rows.side_effect = [[ITEM], [ITEM], []]
        self.assertFalse(self.run_turn()[1]["citations"])

    def test_foreign_citation(self):
        self.roles["Answer"]["citations"] = [digest("faq")]
        self.assertEqual(self.run_turn()[1]["status"], "insufficient_evidence")

    def test_verifier_rejects(self):
        self.roles["Verify"]["supported"] = False
        self.assertFalse(self.run_turn()[1]["citations"])

    def test_model_timeouts_fail_closed(self):
        for stage in ("Answer", "Verify"):
            with self.subTest(stage=stage):

                def fail(role, payload):
                    if role == stage:
                        raise TimeoutError
                    return self.roles[role]

                self.svc.runtime.run.side_effect = fail
                out = self.run_turn()[1]
                self.assertEqual(out["citations"], [])
                self.assertIn(stage + "_unavailable", out["degraded"])

    def test_exact_recall_and_rrf(self):
        index = BM25([ITEM, {**ITEM, "number": "第二条", "text": "电话 010-12345678", "id": "other"}])
        self.assertEqual(index.search("010-12345678", 1), ["other"])
        self.assertEqual(index.search("第三条 3208", 1), [ITEM["id"]])
        self.assertEqual(rrf([["a", "b"], ["b", "c"]])[0], "b")

    def test_vector_outage(self):
        self.svc.vectors.search.side_effect = ConnectionError
        _, reply = self.run_turn()
        self.assertTrue(reply["citations"])
        self.assertEqual(reply["degraded"], ["vector_unavailable"])

    def test_skill_and_side_effect_free_replay(self):
        action = {**ACTION, "intent": "contact", "calendar": True}
        context = [{"layer": "organization", "type": "calendar", "text": "秋季"}]
        self.svc.memory.build.return_value = context
        self.svc.memory.with_strategy.side_effect = Memory(None, None, None).with_strategy
        self.svc.releases.find_one.return_value = {"stable": {"version": "s2", "action": action}}
        t, out = self.run_turn()
        self.assertEqual((t["calendar"], t["topK"], t["triggered"]), (["秋季"], 7, True))
        self.assertTrue(any("材料清单" in q for q in t["queries"]))
        self.assertTrue(out["answer"].startswith("1. "))
        execute(self.svc, ACTOR, request(), {"context": t["context"], "strategy": BASE})
        self.svc.traces.insert_one.assert_called_once()
        self.svc.memory.remember.assert_called_once()

    def test_stable_hash_bucket_and_verdict(self):
        state = {
            "stable": BASE,
            "trial": {"strategy": {"version": "s2", "action": ACTION}, "percent": 20, "id": "trial"},
        }
        groups = [assignment(state, str(i), "procedure")[0] for i in range(100)]
        self.assertEqual(set(groups), {"control", "canary"})
        self.assertEqual(groups[7], assignment(state, "7", "procedure")[0])
        good = {"triggered": True, "success": True, "observations": [], "version": "s2"}
        control = metrics([good])
        bad = metrics([{**good, "observations": [{"type": "correction"}]}])
        self.assertEqual(verdict(bad, control, 2), "wait")
        self.assertEqual(verdict(bad, control, 1), "rollback")
        self.assertEqual(verdict(control, control, 1), "promote")

    def test_legacy_manifest_hashes(self):
        expected = {
            "v1": "0a052b615b75428a89c4c7a111b14c089b3c5b8c7a436ef40e32cc14aeae16c3",
            "v2": "88880cd35774cbbacc300961b6fe1ccd8e2977314b78da90d860fbb38160dcf3",
        }
        for version, manifest in expected.items():
            policy = Policy.model_validate_json((EXAMPLES / f"policy-{version}.json").read_bytes())
            row = prepare(policy)
            self.assertEqual(row["manifestHash"], manifest)
            self.assertEqual(row["clauses"][0]["id"], digest(manifest + "\0第一条"))

    def test_http_contract_and_authentication(self):
        app = create_app(self.svc, {digest("student-key"): ACTOR}, worker=False)
        with TestClient(app) as client:
            self.assertEqual(client.post("/ask", content="{").status_code, 401)
            client.headers["Authorization"] = "Bearer student-key"
            self.assertEqual(client.post("/ask", json={}).status_code, 400)
            self.assertEqual(client.get("/admin/strategy?department=academic").status_code, 403)
            self.assertEqual(client.post("/ask", content=b"x" * 2_000_001).status_code, 413)
            response = client.post("/ask", json=request().model_dump())
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["status"], "verified")
            plain = client.post(
                "/ask", content=request().model_dump_json(), headers={"content-type": "text/plain"}
            )
            self.assertEqual(plain.status_code, 200)
