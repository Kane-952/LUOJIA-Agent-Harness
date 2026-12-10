# LUOJIA Agent Harness

[English](README.md) · **简体中文**

LUOJIA 是面向校内制度的问答服务。学生可以按部门查询办理条件、材料、期限和联系方式，答案附有现行制度的原文、条款号和版本。部门管理员可以沿一次问答的执行记录查看命中了哪些条款，并用已标注的问题检验新的检索策略。

> **问**　课程登记的咨询分机是多少？
>
> **答**　课程登记的咨询分机为 3208。〔示例学院课程登记办法（虚构） 第一条〕

仓库中的两份示例制度把咨询分机从 `3101` 调整为 `3208`。发布 v2 后，即使向量检索仍命中 v1，服务也会从 MongoDB 读取当前有效条款，并在返回答案前再次核对版本。[示例制度 v1](examples/policy-v1.json) · [示例制度 v2](examples/policy-v2.json)

## 快速开始

问答 API、检索、制度版本管理和反馈发布由 Python/FastAPI 实现。调用模型时，Python 通过标准输入输出连接 pi SDK，各节点的提示词、输出校验和超时控制由 Python 管理。[问答入口](luojia/api.py) · [pi 适配器](runtime/pi.mjs)

在仓库根目录运行以下命令。需要 Python 3.10+、Node.js 22.19+ 和支持 Chat Completions 的模型 API。

### 1. 配置服务与身份

创建 Python 虚拟环境。

```sh
python -m venv .venv
```

在 Windows PowerShell 中运行 `.\.venv\Scripts\Activate.ps1`，在 Linux 的 Bash 中运行 `source .venv/bin/activate`。安装主服务依赖与 pi SDK，然后生成访问身份。

```sh
python -m pip install -r requirements.txt
npm ci
cp .env.example .env
python examples/identity.py
```

脚本生成一个可访问 `academic` 部门的演示管理员身份。用输出的 `PRINCIPALS_JSON=...` 替换 `.env` 中的同名配置，保留 Bearer token 用于调用接口。按模型服务商提供的值填写 `PI_BASE_URL`、`PI_MODEL` 和 `PI_API_KEY`。[配置模板](.env.example)

### 2. 启动数据库与检索模型

```sh
docker compose up -d --build
```

Compose 启动 MongoDB、Redis 和 Milvus Lite。使用已有数据库时，可直接在 `.env` 中设置 `MONGO_URL`、`REDIS_URL` 和 `MILVUS_ADDRESS`，跳过 Compose。

在已激活的虚拟环境中启动检索模型服务。首次运行会下载 BGE 编码器和 CrossEncoder 重排模型。

```sh
python -m pip install -r models/requirements.txt
python -m uvicorn models.service:app --host 127.0.0.1 --port 8763
```

在另一个终端激活同一虚拟环境，执行 `python -m luojia`，问答 API 默认监听 `http://127.0.0.1:8787`。

### 3. 发布制度并提问

以下 PowerShell 示例在空的演示库中依次发布 v1 和 v2，再查询当前咨询分机。

```powershell
$api = 'http://127.0.0.1:8787'
$headers = @{ Authorization = 'Bearer ' + (Read-Host 'Bearer token') }

foreach ($file in 'examples/policy-v1.json', 'examples/policy-v2.json') {
    Invoke-RestMethod "$api/admin/policies" -Method Post -Headers $headers -ContentType 'application/json; charset=utf-8' -InFile $file
}

$question = '{"department":"academic","session":"demo","question":"课程登记的咨询分机是多少？"}'
$reply = Invoke-RestMethod "$api/ask" -Method Post -Headers $headers -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($question))
$reply.answer
$reply.citations | Select-Object version, number, source
```

预期引用为 `v2` 的第一条，来源为 `示例制度汇编/课程登记/v2`。响应中的 `traceId` 可用于查询实际检索词、候选条款和复核结果。

## 问答架构

```mermaid
flowchart LR
    I["Intent<br/>识别意图"] --> W["Rewrite<br/>改写查询"] --> R["Retrieval<br/>混合检索"]
    R --> A["Answer<br/>选择条款"] --> V["Verify<br/>复核与版本校验"]
```

**检索与引用。** Harness 先校验用户身份和部门权限。pi Agent Runtime 结合术语表和会话实体改写查询，例如将“保研”扩展为“推免”。BM25 匹配关键词、数字和条款号，BGE 与 Milvus 召回语义相近的条款。RRF 合并各路排名后，服务从 MongoDB 取回本部门的有效原文，再用 CrossEncoder 重排。[检索实现](luojia/retrieval.py)

**答案复核。** pi 从候选证据中选择可以直接回答问题的条款，并独立复核其相关性和支撑性。Harness 校验引用 ID 和生效状态，然后按原文渲染答案，随引用返回来源与 SHA-256。证据不足时返回 `insufficient_evidence`。向量服务不可用时改用 BM25，降级原因记录在响应的 `degraded` 字段中。[问答编排](luojia/harness.py) · [制度版本管理](luojia/facts.py)

**分层记忆。** Redis 保存当前会话的实体，30 分钟后过期。MongoDB 提供同一会话最近的问题、用户偏好、部门术语与校历，以及已发布的执行策略。构建上下文时按权限、时效、权威级别和预算筛选记忆。答案引用来自现行制度条款。[记忆实现](luojia/memory.py)

## 反馈与策略发布

用户反馈与复核结果通过 `traceId` 关联。管理员可以从一次纠错追踪到对应的候选策略、逐题回放结果和灰度表现。[策略与发布逻辑](luojia/evolution.py)

1. **归因。** pi 分析复核失败、点踩、纠错和追问，将原因归为检索、意图、生成或知识缺口，生成 Skill、Hook 或 Rule 候选。可执行动作包括扩展查询词、调整 top-k、切换回答模板、引入校历约束和设置最少证据数。
2. **回放。** 稳定策略与候选策略分别回答 4 个同意图、由管理员标注的历史问题，逐题比较实际引用与预期引用。候选策略须至少纠正一例，并保留原本答对的全部用例，才能进入灰度。
3. **发布与回滚。** 默认按发布 ID 和用户 ID 的稳定哈希向 20% 的用户分配候选策略。两组各积累至少 20 次请求后比较成功率，即复核通过且未收到点踩或纠错的请求占比。灰度组低于 75% 或落后对照组超过 5 个百分点时回滚。达到 75% 且追平或超过对照组时晋级。

## HTTP API

所有请求均使用 `Authorization: Bearer <token>`。管理员操作也受部门权限约束。

| 接口 | 用途 |
| --- | --- |
| `POST /ask` | 提交 `department`、`session`、`question`，获取答案、引用和 `traceId`。 |
| `POST /feedback` | 为本人问答提交点赞、点踩、纠错、追问或复制事件，以 `eventId` 去重。 |
| `POST /memory` | 保存个人偏好，或由管理员维护部门术语、FAQ 和校历。 |
| `POST /admin/policies` | 发布制度。首次发布时 `previous` 为 `null`，后续发布时填写当前版本号。 |
| `POST /admin/labels` | 用 `traceId` 和 `expected` 标注预期条款 ID，应拒答的问题使用空数组。 |
| `GET /admin/trace?id=…` | 查看一次问答的检索词、证据、节点耗时、策略分组与反馈。 |
| `GET /admin/strategy?department=…` | 查看候选策略、配对回放、发布记录和分版本成功率。 |

## 测试

| 命令 | 验证内容 |
| --- | --- |
| `python -m unittest discover -s tests` | 无需外部服务，覆盖部门隔离、换版期间的引用校验、检索降级与策略执行。 |
| `python -m tests.live` | 使用已配置的数据库、检索模型与模型 API，通过 HTTP 验证制度换版、问答引用、反馈去重和候选生成。 |
| `python -m tests.release_live` | 使用 MongoDB 和受控模型输出，验证历史回放、灰度晋级及自动回滚。 |
