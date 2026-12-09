# LUOJIA 校内制度问答 Agent Harness

这个目录是可独立启动的新版 LUOJIA。Windows 或 Linux 运行 Node.js 问答服务和 Python 检索模型，MongoDB、Redis 和 Milvus 可部署在本机、容器或独立服务器。HTTP 接口覆盖问答、制度发布、分层记忆、反馈和策略观测。

## 一条问答如何执行

| 节点 | 执行路径 |
| --- | --- |
| Intent | Harness 先校验 Bearer 身份与部门权限。pi Runtime 根据问题和授权记忆识别意图。 |
| Rewrite | 按意图选择稳定策略或灰度策略。pi 结合术语表、会话实体和部门校历改写查询，Harness 保留原问，执行查询扩展和 top-k 调整。 |
| Retrieval | 中文单字、双字和完整数字串参与 BM25。BGE 为多组查询编码，Milvus 返回本部门条款 ID。RRF 融合各路排名，MongoDB 回填有效原文，CrossEncoder 完成重排。 |
| Answer | pi 从证据中选择足以回答原问的条款和呈现顺序。Harness 用选中的完整原文渲染条款式或步骤式答案。 |
| Verify | pi 独立判断支撑性和相关性。Harness 校验所有 ID 属于本次证据集，再查 MongoDB 生效版本。通过后返回答案、条款号、来源、版本和来源 SHA-256。 |

pi 节点各自使用独立的 Agent 和结构化输出契约。超时或解析异常会记录在 Trace。意图识别失败时走通用意图，改写失败时保留原问，向量服务或重排服务不可用时分别使用 BM25 或融合排名。生成、复核和事实回查失败时返回 `insufficient_evidence`。

### 制度与记忆

制度按部门和制度编号管理。发布接口接收生效时间、前序版本、来源和完整条款，先写不可变向量候选与 MongoDB 版本快照，再以当前版本为条件原子切换 active 指针并登记 archived 记录。并发发布冲突返回 409。过期版本退出检索，未来版本在生效时提交发布。提供 `sourceText` 时按原始 UTF-8 文本计算 SHA-256 并检查条款原文。结构化导入省略该字段时按“条号、换行、正文；条间空行”的规范文本计算哈希。

| 记忆层 | 存储与使用 |
| --- | --- |
| 工作记忆 | Redis 保存部门、用户、会话下的实体，30 分钟过期。 |
| 情景记忆 | MongoDB 读取本用户同部门、同会话近 7 天的最近 3 次问题。 |
| 用户语义记忆 | 用户写入自己的偏好，带到期时间。 |
| 组织知识记忆 | 部门管理员维护术语、FAQ 与校历，带到期时间。 |
| 程序性策略记忆 | MongoDB 保存版本化策略与发布记录，Harness 按当前生效分组执行。 |

MemoryContextBuilder 先校验作用域和时效，再按权威级别和更新时间排序。序列化上下文按 UTF-8 字节上界控制在 3,000 token 预算内。业务事实统一取自 Retrieval 返回的现行制度。组织 FAQ 和会话摘要参与意图与查询处理。

### 反馈如何改变下一轮执行

1. Execute / Observe 保存查询、召回 ID、引用、各节点状态、策略版本、实验分组与触发标记。每个 Trace 可接收点赞、点踩、纠错、追问和复制事件，同一事件 ID 的重试幂等。
2. Reflect 处理未通过复核的问答以及纠错、点踩和追问。pi 将原因归入 retrieval、intent、generation 或 knowledge_gap，并生成 Skill、Hook 或 Rule 候选。策略动作支持查询扩展、top-k、模板、校历注入和最少证据数约束。
3. Adapt 用部门管理员标注的历史 Trace，比对当前稳定版本与候选版本实际生成的引用集合。每版默认比较 4 个不同的同意图问题，排除候选来源及同文问题。回放复用当时的记忆和现行制度，已过时的参考条款跳过。进入灰度要求至少修正一例且已答对用例全部保持正确。
4. Deploy 用“发布 ID + 用户 ID”的 SHA-256 固定分组，默认 20% 灰度。实验组和对照组各积累 20 个样本后比较最近各 100 次请求。成功定义为复核通过且没有点踩或纠错。灰度成功率低于 75% 或落后对照组超过 5 个百分点时回滚，达到 75% 且追平或超过对照组时晋级。晋级后持续监控实际触发请求，跌破 75% 自动恢复上一稳定版本。
5. 后台每 15 秒检查一次。样本、有效标注或改进证据不足时保留候选。`GET /admin/strategy` 返回配对回放、发布记录和最近 500 条部门 Trace 的分版本触发数及成功率。

## 本地启动

要求 Node.js 22.19 或更新版本、Python 3.10+，以及兼容 Chat Completions 的模型 API。以下命令从本目录运行。

1. 准备 MongoDB、Redis 和 Milvus。使用已有服务时将地址填入 `.env`。有 Docker Compose 时可直接运行以下命令，启动本机开发数据库，其中向量库使用 Milvus Lite 的 gRPC 服务。也可将 `MILVUS_ADDRESS` 指向独立 Milvus 服务。

   ```sh
   docker compose up -d --build
   ```

2. 安装问答服务依赖并生成演示身份。将输出的 `PRINCIPALS_JSON=...` 行放入 `.env`，保存 Bearer token 用于请求。在 `.env` 中填写 `PI_MODEL`、`PI_BASE_URL` 和 `PI_API_KEY`。不同用户使用各自的 token，可配置多个身份和可访问部门。

   ```powershell
   npm ci
   Copy-Item .env.example .env
   node examples/identity.mjs
   ```

3. 在一个终端启动检索模型。首次运行下载 BGE 和 CrossEncoder。已有本地权重时可设置 `EMBEDDING_MODEL`、`RERANKER_MODEL` 为对应快照目录；向量维数由 `VECTOR_DIM` 指定，默认 512。

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python -m pip install -r models/requirements.txt
   .\.venv\Scripts\python -m uvicorn models.service:app --host 127.0.0.1 --port 8763
   ```

   Linux 对应的解释器路径为 `.venv/bin/python`，复制环境模板使用 `cp .env.example .env`。

4. 在另一终端执行 `npm start`。以下 PowerShell 示例依次发布两版虚构制度并查询新版分机，答案应引用 v2 第一条和分机 3208。

   ```powershell
   $headers = @{Authorization = 'Bearer ' + (Read-Host 'Bearer token')}
   $api = 'http://127.0.0.1:8787'
   foreach ($file in 'examples/policy-v1.json','examples/policy-v2.json') {
     Invoke-RestMethod "$api/admin/policies" -Method Post -Headers $headers -ContentType 'application/json; charset=utf-8' -InFile $file
   }
   $body = @{department='academic'; session='demo'; question='课程登记的咨询分机是多少？'} | ConvertTo-Json
   $reply = Invoke-RestMethod "$api/ask" -Method Post -Headers $headers -Body ([Text.Encoding]::UTF8.GetBytes($body)) -ContentType 'application/json'
   $reply | ConvertTo-Json -Depth 5
   ```

## API

所有接口使用 Bearer 身份；监听地址默认为 `127.0.0.1:8787`。下表的字段名与请求 JSON 一致。

| 接口 | 权限与参数 |
| --- | --- |
| POST /ask | department、session、question。返回 traceId、status、answer、citations、degraded。 |
| POST /feedback | 本人 Trace。traceId、eventId（UUID）、type（like / dislike / correction / followup / copy）、可选 text。 |
| POST /memory | department、layer、type、key、text、expires（UTC ISO 时间）。semantic / preference 写个人偏好，管理员使用 organization 和 glossary / faq / calendar 写部门记忆。 |
| POST /admin/policies | 部门管理员。结构见 examples。previous 须对应当前版本，首次发布传 null。 |
| POST /admin/labels | 部门管理员。traceId、expected（正确引用 ID 数组，应拒答时填空数组）。 |
| GET /admin/trace?id=… | 部门管理员。查看五节点状态、实际查询、候选、命中证据、实验分组、反馈与归因。 |
| GET /admin/strategy?department=… | 部门管理员。查看配对回放、灰度状态、发布或回滚原因及分版本指标。 |

## 验证

- `npm test` 执行固定 DAG、权限、引用、并发换版、降级、混合排序、Skill 和分组回归测试。
- `npm run test:live` 使用配置的真实 pi 模型、BGE、CrossEncoder、MongoDB、Redis、Milvus。通过 HTTP 验证版本切换、分机回答、反馈去重和候选生成。
- `node --env-file=.env test/release-live.mjs` 使用真实 MongoDB 和受控模型输出，重放 4 个独立问题，验证灰度分流、晋级、点踩触发回滚，以及下一轮恢复基线。

集成测试为每次运行创建独立测试库，真实检索测试另建独立向量集合，结束后清理。发布门槛位于 `src/evolution.mjs`，策略契约位于 `src/contracts.mjs`。
