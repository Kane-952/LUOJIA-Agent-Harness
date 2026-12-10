# LUOJIA Agent Harness

**English** · [简体中文](README.zh-CN.md)

LUOJIA helps students find eligibility rules, required documents, deadlines and contact details in university policies. Each verified answer quotes the clause in force for the requested department and gives its number, policy version and source. Department administrators can see which clauses a search returned and test retrieval changes against questions they have labeled.

> **Which extension should I call about course registration?**
>
> “The course registration extension is **3208**.” (Sample College Course Registration Policy, Article 1, translated from Chinese.)

The sample policy lists extension `3101` in v1 and `3208` in v2. Vector search can still surface v1 after the update. LUOJIA filters the search results against the active policy in MongoDB and checks the selected clause again before returning it. [Sample policy v1](examples/policy-v1.json) · [Sample policy v2](examples/policy-v2.json)

[Quick start](#quick-start) · [Feedback and strategy releases](#feedback-and-strategy-releases) · [HTTP API](#http-api) · [Tests](#tests)

## How LUOJIA answers a question

```mermaid
flowchart LR
    I["Classify intent"] --> W["Rewrite query"] --> R["Retrieve clauses"]
    R --> A["Select clauses"] --> V["Verify evidence and version"]
```

Python and FastAPI handle requests, retrieval, policy versions and strategy releases. For each model call, Python sends JSON to the Node.js pi SDK adapter over standard input and reads the response from standard output. Python manages the prompts, validates the responses and enforces a timeout for each stage. [API routes](luojia/api.py) · [Python runtime](luojia/runtime.py) · [pi SDK adapter](runtime/pi.mjs)

**Retrieval.** The harness checks the caller’s department access before searching. The query rewrite uses session context and a glossary to connect student shorthand such as 保研 with the formal term 推免 (graduate admission by recommendation). BM25 finds matches for keywords, numbers and article references. BGE embeddings and Milvus find clauses with similar meanings. Reciprocal rank fusion combines the result lists, MongoDB supplies the active clauses, and a cross-encoder reranks them. If vector search is unavailable, retrieval continues with BM25 and records `vector_unavailable` in the response’s `degraded` field. [Retrieval implementation](luojia/retrieval.py)

**Verification.** One model call selects clause IDs. A separate call checks whether the clauses directly answer the question. The harness validates the IDs and checks that every cited clause is still in force. It then quotes the original text and includes the source’s SHA-256 hash with each citation. If the evidence fails these checks, the API returns `insufficient_evidence`. [Answer pipeline](luojia/harness.py) · [Policy versioning](luojia/facts.py)

**Memory.** Redis keeps entities mentioned in a session for 30 minutes. MongoDB stores recent questions, user preferences, department glossaries and academic calendars, along with released strategies. The harness builds context from the records the caller can access, filters expired entries and prioritizes the rest by authority and recency within a size limit. [Memory implementation](luojia/memory.py)

## Quick start

Use Python 3.10+, Node.js 22.19+ and a model endpoint compatible with the OpenAI Chat Completions API. The local database setup uses Docker Compose.

### 1. Configure the service and create a demo identity

```sh
git clone https://github.com/Kane-952/LUOJIA-Agent-Harness.git
cd LUOJIA-Agent-Harness
python -m venv .venv
```

Activate the environment with `source .venv/bin/activate` in Bash or `.\.venv\Scripts\Activate.ps1` in PowerShell. From the repository root, run the following commands.

```sh
python -m pip install -r requirements.txt
npm ci
cp .env.example .env
python examples/identity.py
```

The script creates a demo administrator for the `academic` department. Replace the `PRINCIPALS_JSON` line in `.env` with the line printed by the script. Keep the bearer token for API requests. Set `PI_BASE_URL`, `PI_MODEL` and `PI_API_KEY` to your provider’s values. [Configuration template](.env.example)

### 2. Start the databases, retrieval models and API

Start MongoDB, Redis and Milvus Lite. If you already run these services, set `MONGO_URL`, `REDIS_URL` and `MILVUS_ADDRESS` in `.env` and skip this command.

```sh
docker compose up -d --build
```

Start the retrieval model service in the active environment. On its first run, it downloads the BGE encoder and the cross-encoder reranker.

```sh
python -m pip install -r models/requirements.txt
python -m uvicorn models.service:app --host 127.0.0.1 --port 8763
```

In a second terminal, activate the same environment and start the API from the repository root. It listens at `http://127.0.0.1:8787` by default.

```sh
python -m luojia
```

### 3. Publish both policy versions and ask a question

Use an empty demo database for this example. In a third terminal, activate the environment at the repository root. Publish v1 followed by v2, then ask the sample question in Chinese (“Which extension should I call about course registration?”).

**Bash**

```bash
api=http://127.0.0.1:8787
read -rsp 'Bearer token: ' token
echo

for file in examples/policy-v1.json examples/policy-v2.json; do
  curl -fsS -H "Authorization: Bearer $token" -H 'Content-Type: application/json' \
    --data-binary "@$file" "$api/admin/policies"
  echo
done

curl -fsS -H "Authorization: Bearer $token" -H 'Content-Type: application/json' \
  --data-binary '{"department":"academic","session":"demo","question":"课程登记的咨询分机是多少？"}' \
  "$api/ask" | python -m json.tool --no-ensure-ascii
```

<details>
<summary>PowerShell</summary>

```powershell
$api = 'http://127.0.0.1:8787'
$post = @{
    Method = 'Post'
    Headers = @{ Authorization = 'Bearer ' + (Read-Host 'Bearer token') }
    ContentType = 'application/json; charset=utf-8'
}

foreach ($file in 'examples/policy-v1.json', 'examples/policy-v2.json') {
    Invoke-RestMethod @post -Uri "$api/admin/policies" -InFile $file
}

$question = '{"department":"academic","session":"demo","question":"课程登记的咨询分机是多少？"}'
$reply = Invoke-RestMethod @post -Uri "$api/ask" -Body ([Text.Encoding]::UTF8.GetBytes($question))
$reply | Format-List status, answer, traceId
$reply.citations | Format-Table version, number, source
```

</details>

A successful response has status `verified` and quotes extension **3208**. Its citation identifies version `v2`, article `第一条` (Article 1) and source `示例制度汇编/课程登记/v2`. Use the returned `traceId` with `GET /admin/trace?id=…` to inspect the search queries, candidate clause IDs and verification result.

## Feedback and strategy releases

Each feedback event links to the original question and verification result through its `traceId`. An administrator can follow a correction through to the proposed change, the replay results and the rollout decision. [Strategy and release logic](luojia/evolution.py)

1. **Propose a change.** After a failed verification, dislike, correction or follow-up, the model attributes the issue to retrieval, intent classification, answer generation or a knowledge gap. It proposes a `Skill`, `Hook` or `Rule` that can add search terms, adjust how many clauses to retrieve, switch answer templates, apply an academic calendar constraint or set a minimum evidence count.
2. **Replay labeled questions.** The stable and candidate strategies each answer the same four administrator-labeled questions with the candidate’s target intent. The harness compares the returned clause IDs with the expected set for each question. To advance, the candidate must fix at least one missed case and preserve every case the stable strategy got right.
3. **Run a canary rollout.** For the target intent, a stable hash of the release and user IDs assigns 20% of users to the candidate by default. Once each group has at least 20 requests, the harness compares success rates. A request counts as successful when it passes verification and receives neither a dislike nor a correction. The harness promotes the candidate if its success rate reaches at least 75% and matches or exceeds the control rate. It rolls back the candidate if its rate falls below 75% or trails the control by more than five percentage points. Otherwise, the trial continues.

## HTTP API

Every request uses `Authorization: Bearer <token>`. Administrative operations also require access to the department in question.

| Endpoint | What it does |
| --- | --- |
| `POST /ask` | Submit `department`, `session` and `question`. The response includes the answer, citations and `traceId`. |
| `POST /feedback` | Record a like, dislike, correction, follow-up or copy event for your own question. The API deduplicates events by `eventId`. |
| `POST /memory` | Save a personal preference. Department administrators can also maintain glossary entries, FAQs and academic calendars. |
| `POST /admin/policies` | Publish a policy version. Set `previous` to `null` for the first version and to the current version ID for an update. |
| `POST /admin/labels` | Label a question by `traceId`. Set `expected` to the correct clause IDs, or to `[]` when the question should go unanswered. |
| `GET /admin/trace?id=…` | Inspect a question’s search queries, evidence IDs, stage timings, rollout group and feedback. |
| `GET /admin/strategy?department=…` | Inspect candidates, paired replay results, release history and success rates by strategy version. |

## Tests

| Command | What it checks |
| --- | --- |
| `python -m unittest discover -s tests` | Checks department access, citation validity during a policy update, retrieval fallback and strategy execution. Runs without external services. |
| `python -m tests.live` | Uses the configured databases, retrieval models and model API to exercise policy updates, citations, feedback deduplication and candidate creation over HTTP. |
| `python -m tests.release_live` | Uses MongoDB and deterministic model outputs to exercise paired replay, canary promotion and automatic rollback. |
