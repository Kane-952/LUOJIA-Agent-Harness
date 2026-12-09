from time import monotonic
from uuid import uuid4

from .contracts import BASE, digest, now
from .retrieval import retrieve


def assignment(state, user, intent):
    state = state or {}
    stable = state.get("stable", BASE)
    trial = state.get("trial")
    if not trial or trial["strategy"]["action"]["intent"] != intent:
        return "stable", stable, state.get("epoch")
    bucket = int(digest(trial["id"] + "/" + user)[:8], 16) % 100
    if bucket < trial["percent"]:
        return "canary", trial["strategy"], trial["id"]
    return "control", stable, trial["id"]


def execute(svc, actor, req, replay=None):
    actor.authorize(req.department)
    stages, degraded = [], []

    def stage(name, run, fallback):
        start = monotonic()
        try:
            value, ok = run(), True
        except Exception:
            value, ok = fallback, False
            degraded.append(name + "_unavailable")
        stages.append({"name": name, "ms": round((monotonic() - start) * 1000), "ok": ok})
        return value

    if replay is None:
        state = svc.releases.find_one({"_id": req.department})
        initial = svc.memory.build(actor, req)
    else:
        initial = [m for m in replay["context"] if m["layer"] != "procedural"]
    question = req.question
    intent = stage(
        "Intent",
        lambda: svc.runtime.run("Intent", {"question": question, "context": initial}),
        {"intent": "other"},
    )["intent"]
    group, strategy, release = (
        assignment(state, actor.user, intent) if replay is None else ("replay", replay["strategy"], None)
    )
    action = strategy.get("action") or {}
    if action.get("intent") != intent:
        action = {}
    context = svc.memory.with_strategy(initial, action) if action else initial
    calendar = [
        m["text"]
        for m in context
        if m["layer"] == "organization" and m["type"] == "calendar" and action.get("calendar")
    ]
    glossary = [
        "综测=综合测评",
        "国奖=国家奖学金",
        "保研=推免",
        *(m["text"] for m in context if m["type"] == "glossary"),
    ]
    rewritten = stage(
        "Rewrite",
        lambda: svc.runtime.run(
            "Rewrite",
            {
                "question": question,
                "intent": intent,
                "context": context,
                "glossary": glossary,
                "calendar": calendar,
            },
        ),
        {"queries": [], "entities": []},
    )
    extra = [question + " " + t for t in [*action.get("terms", []), *calendar]]
    queries = list(dict.fromkeys([question, *rewritten["queries"], *extra]))[:12]
    top_k, template, minimum = (
        action.get("topK", 5),
        action.get("template", "clauses"),
        action.get("minEvidence", 1),
    )
    found = stage(
        "Retrieval",
        lambda: retrieve(svc, req.department, question, queries, top_k),
        {"evidence": [], "degraded": [], "lexicalIds": [], "vectorIds": [], "fusedIds": []},
    )
    degraded.extend(found["degraded"])
    evidence = {c["id"]: c for c in found["evidence"]}
    enough = len(evidence) >= minimum and (not action.get("calendar") or calendar)
    empty = {"citations": []}
    draft = stage(
        "Answer",
        lambda: (
            svc.runtime.run(
                "Answer",
                {
                    "question": question,
                    "intent": intent,
                    "evidence": found["evidence"],
                    "template": template,
                    "calendar": calendar,
                },
            )
            if enough
            else empty
        ),
        empty,
    )

    def verify():
        ids = list(dict.fromkeys(draft["citations"]))
        if len(ids) < minimum or not all(i in evidence for i in ids):
            return []
        verdict = svc.runtime.run(
            "Verify", {"question": question, "selected": [evidence[i] for i in ids], "calendar": calendar}
        )
        if not (verdict["supported"] and verdict["relevant"]):
            return []
        fresh = {c["id"]: c for c in svc.facts.rows(req.department, ids)}
        return [fresh[i] for i in ids] if all(i in fresh for i in ids) else []

    verified = stage("Verify", verify, [])
    success = bool(verified)
    trace = {
        "_id": str(uuid4()),
        "at": now(),
        "user": actor.user,
        **req.model_dump(),
        "intent": intent,
        "entities": rewritten["entities"],
        "context": context,
        "stages": stages,
        "queries": queries,
        "topK": top_k,
        "template": template,
        "calendar": calendar,
        "minEvidence": minimum,
        **{k: found[k] for k in ("lexicalIds", "vectorIds", "fusedIds")},
        "evidenceIds": list(evidence),
        "citationIds": [c["id"] for c in verified],
        "success": success,
        "degraded": degraded,
        "group": group,
        "release": release,
        "version": strategy["version"],
        "triggered": bool(action),
        "observations": [],
        "reflection": "idle" if success else "pending",
    }
    if replay is None:
        svc.traces.insert_one(trace)
        svc.memory.remember(actor, req, rewritten["entities"])
    lines = [
        (f"{n}. " if template == "steps" else "") + f"{c['text']}〔{c['title']} {c['number']}〕"
        for n, c in enumerate(verified, 1)
    ]
    return trace, {
        "traceId": trace["_id"],
        "status": "verified" if success else "insufficient_evidence",
        "answer": "\n".join(lines) if success else "当前有效条款不足以回答这个问题。",
        "citations": verified,
        "degraded": degraded,
    }
