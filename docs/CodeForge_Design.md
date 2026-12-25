# CodeForge｜代码锻造智能体平台（设计文档）

> 基于原设计稿调整：补充评测体系、最小沙箱、MCP 对齐、多 Agent 协作与 Memory 策略，
> 并重排开发优先级（评测 / 沙箱 / MCP 提前到 P0），用于 2027 届秋招。

## 1. 项目定位

**设计动机**：日常开发中，"理解陌生代码仓库、定位 bug、按需求改动代码并确保不破坏已有功能"
是高频且耗时的工作。单独调用 LLM 能生成代码片段或回答问题，但缺乏工程闭环——生成的结果
没人验证、错误的修改难以回退、历史决策没有沉淀。我们希望构建一个像成熟工程师一样工作的平台：
先理解仓库，再规划改动，执行真实验证，失败可回退，教训被记住。
这是 CodeForge 的出发点：**让 AI 承担完整的工程闭环，而不是做零散的代码助手**。

**CodeForge（代码锻造智能体平台）**：面向代码仓库全生命周期的智能软件工程 Agent 平台，
"锻造"寓意每一步都有真实验证、不合格即回炉重造——对应平台的 Validate 与 Rollback 设计。统一支持：

- **Build Agent**：需求分析、方案设计、代码生成与修改。
- **Verify Agent**：测试设计与执行（做深的主线）——设计测试用例（刻意覆盖边界情况）、
  给出预期结果、沙箱执行、比对并记录证据报告。
- **Assistant Agent**：代码仓库问答，结合长期记忆回答历史任务与设计决策（承接现有 Codebase RAG）。

核心是统一的 **Agent Harness**：任务管理、上下文管理、工具调用、权限控制、工作区隔离与验证反馈。
三个 Worker 并非并联的独立服务，而是由 **Supervisor** 理解、拆分、委派并通过 **任务移交协议**
协作（见 §5.4）。**Debug（根因分析与修复）暂挂**，仅在验证失败且用户明确需要时按需启用。

## 2. 主要技术栈（按优先级标注）

**P0（闭环核心）**
- AI / Agent：Python、LangGraph、LLM API / Function Calling、Agent Harness、Context Engineering、Memory
- 知识库：BGE-M3、Chroma、BM25、Hybrid Retrieval、Reranker、AST、多格式解析（复用现有 Codebase RAG）
- 后端：FastAPI、Pydantic、PostgreSQL、SQLite（知识库侧沿用）、SSE
- 执行验证：Docker（最小沙箱，跑测试 / Lint / Build）
- 评测：Eval Harness（任务集 + 自动判分 + 回归）

**P1（工程化增强）**
- Redis（缓存 / 分布式锁 / 临时状态）、RabbitMQ + Celery（索引任务投递；
  任务真相源在 PostgreSQL `index_jobs`，见 §8）
- React + TypeScript（可选，时间不够可砍）
- Structured Logging（Agent Run 全链路可追溯）

**P2（后期）**
- MCP Server 暴露、Ollama / vLLM、Prometheus + Grafana、更复杂的 Multi-Agent 调度

> 原则：**先形成完整闭环（Understand → Retrieve → Plan → Act → Validate → Remember），
> 再堆基础设施**。技术栈数量不是目标，闭环可验证才是。

## 3. 总体架构

```text
User
 │
 ▼
FastAPI API Layer
 │
 ▼
Task Router（意图 / 任务类型分发）
 │
 ├───────────────┬────────────────┐
 ▼               ▼                ▼
Build Agent    Verify Agent   Assistant Agent
 │               │                │
 └───────────────┼────────────────┘
                 ▼
            Agent Harness
                 │
 ┌───────────────┼─────────────────────────┐
 ▼               ▼                         ▼
Task Runtime  Context Manager          Tool Registry（MCP 对齐）
                 │
       ┌─────────┴──────────┐
       ▼                    ▼
 Knowledge / Memory      Workspace + Sandbox
       │                    │
       ▼                    ▼
 PostgreSQL / SQLite    Docker 容器执行
```

## 4. Agent Harness（与 LangGraph 的边界）

**职责边界（面试必答）**：
- **LangGraph = 编排壳（流程怎么走）**：路由、移交、并行分支、审批中断（interrupt）、
  checkpoint 恢复（PostgresSaver）、子图组合。
- **Agent Harness = 平台策略（能不能执行、记不记录、归谁所有）**：任务生命周期与状态机、
  工具权限与超时、上下文 Token 预算、执行记录审计、多租户隔离、工作区管理。

**图内 vs 图外（关键清单）**：

| 留在图内（LangGraph） | 拿出图外（Harness / runner） |
|---|---|
| 路由、移交、并行分支、审批中断、checkpoint 恢复 | 权限校验、超时、Token 预算 |
| worker 子图节点（build / verify / debug 的内部编排） | 任务状态落库、审计记录、事件发布 |
| 状态通道（执行位置） | 多租户过滤、工作区管理 |

图节点只做"调用 + 传递"；权限、审计、生命周期由 runner 在图的每一步前后统一执行
（策略钩子），业务策略不写进图节点。

**Worker 分级（不是所有 Worker 都是子图）**：
- build / verify / debug → 子图：内部需要 checkpoint、审批中断、并行分支；
- assistant → 普通函数节点：线性检索，无内部状态需要 checkpoint，无审批；
- 评审标准：**内部是否需要 checkpoint / 审批中断 / 并行分支**；不满足就用普通节点。

**统一入口**：所有任务都经 supervisor 图编排，但图是薄壳——统一入口是权限、审计、
事件不遗漏的载体，不是"为了用框架而用"。

**不进图的东西**：后台长任务（知识库索引、embedding，走队列，完成后以事件 resume 图）、
定时任务、非 agent 请求（健康检查、数据查询）。

为什么不用 LangGraph 的 State 直接管任务：即使 LangGraph 可以持久化（PostgresSaver），
**业务模型**（谁的任务、什么结果、审计记录、归属）与**执行状态**（节点位置、通道值）
是两回事——业务实体归 Harness 的库，checkpoint 只存执行位置。Harness 是 LangGraph
之上的业务扩展，不是重复造轮子。

#### 对 LangChain 系的如实边界

- **实际使用（已落地）**：LangGraph——StateGraph 编排、PostgresSaver 断点、interrupt
  （审批 / 交付交互）、子图组合，以及经 langgraph 传递的 langchain-core 配置体系；
- **自研薄封装（未用 LangChain 库层原语）**：LLM 抽象（OpenAI-compatible + Mock）与
  Tool Registry（MCP 对齐）为自研，原因是多供应商 / 离线测试解耦、MCP 是工具协议的事实方向；
  因此本项目不宣称"复用 LangChain ChatModel / BaseTool / Retriever 等库层原语"；
- **规划落点（尚未落地）**：Knowledge 系统迁移时，检索 / 向量库 / 切分将评估复用 LangChain
  原语（Retriever / VectorStore / TextSplitter）——那是它们真正省事的地方，落地后再更新本节。

### 4.1 Task Runtime
统一管理 Task ID、BUILD/DEBUG/ASSISTANT 类型、状态机、重试上限（默认 2 次）、
执行记录（每个节点的输入 / 输出 / 工具调用 / 耗时 / Token 消耗）。

### 4.2 Context Manager
- 组织 System Prompt、用户请求、仓库上下文、Memory 与 Tool Observation。
- **Token Budget**：按任务类型设置上下文上限（如 16k），超限时对 Tool Observation
  与历史消息做摘要压缩，保留最高信号片段。
- 区分"检索证据"与"工具观察"两个上下文区，避免执行输出污染证据。

### 4.3 Tool Registry（对齐 MCP Schema）
每个工具定义：`name / description / inputSchema（JSON Schema）/ permission / timeout`，
与 MCP 工具协议对齐，后期可直接暴露为 MCP Server。

```json
{
  "name": "apply_patch",
  "description": "Apply a unified diff to the working copy.",
  "inputSchema": {
    "type": "object",
    "properties": { "patch": { "type": "string" } },
    "required": ["patch"]
  },
  "permission": "write",
  "timeout": 30
}
```

工具清单：
- 检索：`search_repository / read_file / retrieve_document`
- 修改：`apply_patch / create_file / get_diff`
- 执行：`run_command / run_tests / inspect_logs`（仅沙箱内）
- 记忆：`search_memory / save_memory`

### 4.4 Workspace Manager 与最小沙箱（P0）
- 保护原始仓库：每个 Task 创建独立 Working Copy（git worktree 或目录复制），
  记录 Diff 与执行结果，任务结束可丢弃。
- **可回退**：Working Copy 内以 git 管理——Task 开始时 commit 基线，
  每次改动（apply_patch / create_file）后可选 commit checkpoint；
  验证失败自动回退到上一 checkpoint，用户不满意可一键回退任务基线；
  原始仓库始终只读，任何情况不受影响。
- **最小沙箱（P0 必须）**：Docker 容器挂载 Working Copy，执行 `pytest / lint / build`，
  返回退出码、stdout/stderr、测试报告。P1 再加强网络隔离与资源限制。
- **验证原则**：Agent 的"成功"判定必须来自真实执行证据（工具链烟测：语法 /
   导入退出码，权威），而不是 LLM 自述；LLM 生成的行为测试仅作参考报告，
   行为正确性由用户运行终审。

## 5. 三条核心任务链

### 5.1 Build Agent
**双模式**：从零生成（功能描述 → 新项目 / 新模块）与增量改进（已有仓库模块改动），
进入执行前先做场景判定。

```text
User Requirement（功能描述）
      ↓
① 需求分析：把功能描述转成结构化 Spec
      （功能点 / 验收标准 / 约束 / 依赖清单）
      ↓
② 场景判定：从零生成  or  已有仓库改进
      ├─ 从零生成：技术选型 → 项目骨架 → 模块实现 → 测试脚手架
      └─ 增量改进：仓库分析 → 影响面评估 → 改动方案（含兼容性）
      ↓
③ 代码修改：apply_patch / create_file，每步记录 git checkpoint
      ↓
④ 验证：沙箱构建 / 测试 / Lint / 类型检查（真实执行）
      ↓
⑤ 交付：改动总结（Diff / 新增文件 / 验证结果）→ 用户确认（HITL）
      ↓
失败 → 回退到 checkpoint → 基于反馈重试（≤2 次）→ 移交 Debug Agent
```

#### 功能模块
- **需求分析（Requirement Analyzer）**：把自然语言功能描述转成结构化 Spec
  （功能点、验收标准、约束、依赖清单），作为后续规划的输入。
- **方案设计（Planner）**：
  - 从零模式：技术选型（按用户指定或默认栈）、目录结构、模块划分、配置文件清单。
  - 改进模式：改动点定位、影响面分析（调用方 / 依赖）、兼容性方案。
- **生成与修改（Generator / Patcher）**：骨架生成（pyproject / requirements / 入口 /
  README）、分模块实现、测试脚手架；增量改动通过 apply_patch 应用。
- **验证（Validator）**：沙箱内构建、测试、Lint、类型检查，产出验证报告。
- **回退（Rollback）**：每个 checkpoint 前记录 git commit；验证失败自动回退到上一
  可工作状态；任务级一键回退基线；原始仓库始终不动（见 §4.4）。
- **交付（Deliverable）**：Diff / 新增文件清单 / 验证结果汇总，用户确认后（HITL）才算完成。

重点：Repository-aware Development，先理解再动手；验证交给真实执行；**所有改动可回退**。

### 5.2 Verify Agent（测试设计与验证，做深的主线）
```text
实现 + 验收标准（来自 Supervisor 委派）
      ↓
Test Design（功能点 → 测试用例，刻意覆盖边界情况）
      ↓
Expected Results（每个用例给出预期结果）
      ↓
Test Execution（隔离工作区 + 沙箱运行）
      ↓
Compare（实际 vs 预期，逐条比对并记录）
      ↓
Report（通过 / 失败 + 证据）→ 回传 Supervisor
      ↓
失败 → Supervisor 委派 Build 带测试证据重试（≤3 轮）
     → 仍失败 → 交付失败报告，提示用户可按需启用 Debug
```
核心：**验证独立于实现**——Build 不能自证"写好了"，权威判定来自工具链烟测
（语法/导入，真实退出码）；失败委派 Build 基于真实报错重试（≤3 轮），仍失败
带报告交付由用户终审。禁止把 LLM 自述或 LLM 生成的测试当作唯一裁判。

#### Debug（按需，暂挂）
验证反复失败且用户明确需要根因分析时启用：复现 → 定位 → 修复 → 重新交回 Verify 验证。
与 Verify 共享隔离工作区、沙箱与 AST 定位基础设施，实现成本低，当前不落地。

### 5.3 Assistant Agent（承接现有 Codebase RAG）
```text
User Query
     ↓
Intent Routing（code / doc / figure）
     ↓
Memory Retrieval + Knowledge Retrieval（Hybrid + Rerank + 阈值 / 强信号放行）
     ↓
Context Builder（Token Budget + 证据引用）
     ↓
Answer（可溯源，Read-only）
```

### 5.4 多 Agent 协作：任务移交协议
三个 Agent 通过统一的任务移交机制协作，而非各自独立：

- **Build → Verify**：实现完成 → 委派 Verify 设计测试并执行验证。
- **Verify → Build**：测试失败且证据明确 → 移交回 Build，带测试证据反馈重试（≤3 轮）。
- **Assistant ↔ Build/Verify**：执行过程中的检索与历史决策查询复用 Assistant 的 Knowledge/Memory。
- **Debug（按需）**：验证反复失败且用户需要根因修复 → 启用 Debug 子任务，移交失败现场与证据。

移交记录包含：原因、上下文快照（关键观察）、移交次数上限（防循环）。
这体现的是 **Multi-Agent 协作**（有通信与状态移交），而非简单的并联路由。

## 6. Knowledge 与 Memory（明确边界）

### 6.1 Knowledge System：仓库里有什么

**归属与隔离**：User 1—N Repo——每个用户可注册多个代码仓库，每 Repo 一套独立索引；
`owner=user_id`，建库 / 检索 / 删除全链路按用户过滤，跨用户不可见（私有代码不泄露）。
仓库注册 / 管理 API：`POST/GET/DELETE /api/repos`（`backend/knowledge/`）。

```text
Repository → Scanner → Parser Router
                 ↓
          Code / MD / TXT / PDF
                 ↓
       Content-aware Chunking（AST / Heading / 图块 + 文档侧标注）
                 ↓
      Embedding + BM25 Index
                 ↓
      Hybrid Retrieval + Rerank + 多信号判定
```
复用现有实现：AST 切块、BGE-M3、Chroma、BM25、Hybrid、Rerank、
文档侧标注（文件名标签 / 图题）与多信号放行策略。

### 6.2 Memory System：过去发生过什么
与 Knowledge 的边界：**Knowledge = 仓库现状（可重算），Memory = 历史决策与偏好（不可重算）**。

- **Short-term**：当前会话上下文（随任务结束归档）。
- **Long-term**：用户偏好、项目级设计决策（何时写入：显式 save_memory 或任务成功后自动沉淀）。
- **Task Memory**：历史任务的需求、计划、修改、结果、失败原因（结构化，便于复盘与检索）。

**检索 / 更新 / 失效策略**：
- 写入时机：任务成功 / 关键决策点 / 用户显式保存；写入前做摘要与去重（相同事实不重复存）。
- 检索：Memory 单独向量集合，与 Knowledge 分开召回，按"相关性 + 时效"排序；
  会话内先查 Short-term，再查 Task/Long-term。
- 更新：同一主题新决策覆盖旧决策（记录 version 与时间戳）。
- 失效：与索引无关的 TTL + 手动清除；不把 Memory 混入 Knowledge 索引。

#### Memory 落地口径（v1，企业向）

**三层分工与归档语义**：

- Short-term = 会话库中的原始消息/任务记录，只做按 ID 回放与审计，**不向量化、
  不进入记忆检索通道**；
- Task memory = 任务到终态（SUCCESS / FAILED）时由 Harness 收尾钩子确定性写入
  （不调 LLM），存需求 → 结果 / 失败原因 / agent / 关键 payload；
- Profile = 用户画像，显式来源（API 或“记住…”指令），同一 topic 新值覆盖旧值
  （version +1，旧条目标 SUPERSEDED）；
- 会话归档 = 显式 `POST /api/conversations/{id}/archive`：标记 archived_at，并把
  该会话的 Task memory 汇总成一条 `session_digest` 进记忆库；原始消息只留在会话库。
  空闲超时自动归档、LLM 画像提炼、记忆向量化召回放 v1.5。

**存储与隔离**：新增 `memory_entries` 业务表（owner 强制过滤；kind = task /
profile / session_digest；scope_repo_id / scope_conversation_id / task_id 归属；
status 软删保留审计；version / supersedes_id 支持画像覆盖）。记忆检索 v1 走
PostgreSQL 结构化过滤 + 时间/关键词排序，不引新组件；向量化召回作为可替换实现。

**写入位置**：记忆写入是 Harness 策略钩子（TaskRunner 终态后执行），不进
LangGraph 节点；删除仓库保留任务记忆作审计（检索只按活跃 repo 范围召回），
删除用户才级联清理。

### 6.3 检索后端选型与部署形态（决策记录）

**通道职责拆分**：稠密召回（语义）与关键词召回（词项）是两条独立通道，可独立
选型与替换；当前落地：

- 关键词通道：SQLite 倒排（BM25，每仓库一个 `bm25.sqlite`），自研 token 化
  （snake_case 拆分 + 中文单字/二元组）——关系型数据与倒排语义天然匹配；
- 稠密通道：Chroma（嵌入式 PersistentClient，每仓库独立目录 + collection，
  余弦空间 `hnsw:space=cosine`）。

索引布局：`.knowledge/{user_id}/{repo_id}/` 下分 `vector/`（Chroma 数据）与
`bm25.sqlite`，删除仓库 = 关闭 Chroma client 句柄 + 整目录清理，隔离与清理语义
一致。

**为什么本地默认 Chroma**：嵌入式、CPU 可跑、零额外容器；每仓库独立 persist
目录天然实现用户/仓库隔离；召回质量由 bge-m3 embedding（托管 API）与 reranker
决定，向量库只影响召回速度与运维成本，不应神化。

**为什么预留 Qdrant（生产/演示形态）**：Chroma 的索引在本地目录，多个 API 实例
无法共享同一份数据——多实例部署时这是硬瓶颈。Qdrant 是网络服务，支持 collection
+ payload 过滤、单机到集群扩展，是“嵌入式 → 服务化”最直接的迁移路径。落地方式：

```bash
docker compose --profile qdrant up -d   # 默认不启动，需要时一键起
```

代码侧新增 `QdrantVectorStore` 适配器实现与 Chroma 相同的检索接口，检索与 API
层不动（当前仅编排就绪，适配器待做）。

**什么时候评估 pgvector**：需要“仓库元数据过滤 + 向量召回”在同一条 SQL/同一事务
完成，或希望少维护一个组件时——复用现有 PostgreSQL，改造代价中等。

**为什么不选重型分布式向量库（Milvus 等）**：单仓库 chunk 量级为千级，单机/单
服务即可满足。“适配企业分布式需求”不等于本地也堆分布式组件，正确姿势是分层部署：
本地轻量实现跑通逻辑 + 生产服务化拓扑 + 接口抽象隔离实现。

**本地 ↔ 生产部署形态矩阵**：

| 层 | 本地形态 | 生产/分布式形态 |
|---|---|---|
| API / Agent | 单进程 FastAPI + LangGraph | 多实例 + 任务队列（Celery/RabbitMQ 或 K8s Job） |
| 任务/会话状态 | PostgreSQL（compose 已起） | PostgreSQL 集群 / 托管云库 |
| 关键词索引 | SQLite BM25（仓库侧） | 同左，或收敛进 PG FTS / ES |
| 稠密向量 | Chroma 嵌入式（默认） | Qdrant 服务（profile 一键起） |
| 模型推理 | Mock / 托管 API（ModelScope、硅基流动） | vLLM / Ollama GPU 集群 |
| 沙箱执行 | LocalSandbox / Docker（本地） | 独立 Worker 池 + K8s Pod |
| 缓存 / 消息 | 未启用 | 缓存/锁：Redis；任务投递：RabbitMQ+Celery；真相源：PG index_jobs（P1） |

**落地现状（相对本节）**：`POST /api/repos/{id}/search` 已实现 Chroma + BM25 →
RRF 融合 → Rerank 精排；Assistant 问答已接入检索举证；Chroma 删除/重建已打通；
docker-compose 已含 Qdrant profile（适配器未落地）。

## 7. 评测体系（P0 核心，JD 差异化亮点）

### 7.1 Eval Harness 设计
- **任务集**：20 个左右固定任务（10 Debug + 5 Build + 5 Assistant），
  每个任务含输入、期望产物（补丁 / 回答要点 / 测试通过标准）、允许的工具范围。
- **自动判分维度**：
  - 任务成功率（Build/Debug：测试是否通过；Assistant：答案要点命中）
  - 检索效果（hit@k、MRR，与 Knowledge 变更挂钩）
  - 回答准确性（关键事实命中，人工标注一次后固定）
  - 工具调用合理性（是否乱用工具、无效调用次数）
  - 效率成本（回合数、Token 消耗、延迟）
- **回归机制**：每次 Harness / 工具 / Prompt 变更跑全量任务集，输出对比报告，
  防止优化 A 场景破坏 B 场景。

### 7.2 可观测
- Structured Logging：每个 Agent Run 记录节点流转、工具调用、Token、延迟、失败原因，
  落 PostgreSQL，支持按任务 / 按失败模式查询复盘。

## 8. 基础设施职责

### PostgreSQL
User、Repository、Conversation、Task、Agent Run（含执行记录）、Memory Metadata、Evaluation 结果。

### Redis（P1）
高频缓存、Repository Metadata 缓存、临时状态、分布式锁（多 worker 防重）、
后期 Rate Limiting。**不承担任务真相源**——投递可丢，状态以 PG 为准。

### RabbitMQ + Celery（P1，已定选型）
仓库扫描、解析、Embedding、索引等长耗时任务，避免阻塞 API。

### 后台任务持久化与消息队列（决策记录）

**分层**：PostgreSQL `index_jobs` 表是**真相源**（状态机 / 重试 / 心跳 / 审计），
RabbitMQ + Celery 只承担**投递层**（持久化队列 + ack/nack + 死信）。
单机阶段先用 PG 队列（`SELECT ... FOR UPDATE SKIP LOCKED`）即可；开多 worker
时再接 RabbitMQ。

**异常兜底设计（企业向）**：

- 幂等：任务带唯一 `job_id`，PG 唯一约束；重复投递 `ON CONFLICT DO NOTHING`，
  消费端按幂等键跳过或复用已有结果（消息队列本质 at-least-once，幂等靠消费端）；
- 认领：只有 `QUEUED → RUNNING` 的原子更新算认领成功，避免双 worker 同跑；
- 先落库后 ack：索引结果写入 job 行后再 ack 消息，ack 丢失重投会命中已有结果；
- 重试与死信：失败按退避 requeue，超过 `max_attempts` 进 DLX 死信队列；
- 崩溃恢复：RUNNING 任务带 lease + heartbeat，启动/看门狗把心跳过期的任务
  重新入队；索引本身幂等（manifest + 指纹），重跑安全；
- 仓库级串行：同一仓库同时只允许一个索引任务（PG advisory lock /
  Redis 分布式锁），防止并发写同一仓库索引。

**为什么不选 Redis 作消息 broker**：Redis 缓存/锁职责保留；作为 broker 的
持久化与死信语义弱于 RabbitMQ，企业异常叙事（ack/DLX/持久化队列）不完整。
**为什么不用 Kafka**：索引任务是低频可靠投递而非高吞吐事件流，Kafka 过度设计。

### Docker / Docker Compose
服务一致化部署 + Agent 执行环境隔离（最小沙箱进 P0）。

## 9. 开发优先级（重排后）

### P0：最小可验证闭环
1. Agent Harness（Task / Context / Tool Registry / Workspace）
2. 最小沙箱（Docker 跑测试）——**验证闭环的地基，不允许推迟**
3. Build / Debug / Assistant 三条任务链（Debug 做深）
4. Knowledge System（复用现有 RAG）+ Memory 三层
5. Eval Harness（20 任务集 + 自动判分）——**从第一天就有，随开发回归**
6. FastAPI + PostgreSQL + SSE（基础接口）
7. 任务移交协议（Build ↔ Debug）

### P1：工程化
- Tool Registry 对齐 MCP Schema（或直接暴露 MCP Server）
- Redis、RabbitMQ + Celery
- React + TypeScript（时间不够可砍）
- Structured Logging 完整化

### P2：增强
- Ollama / vLLM、Prometheus + Grafana、更复杂的 Multi-Agent 调度、MCP 生态接入

## 10. 目标简历项目描述

### CodeForge｜代码锻造智能体平台

**英文名：** CodeForge — An Intelligent Software Engineering Agent Platform

**主要技术：** Python、LangGraph、FastAPI、PostgreSQL、SQLite、Redis、RabbitMQ、Celery、
Docker、BGE-M3、Chroma、BM25、Reranker、SSE

**项目描述：** CodeForge 面向代码仓库开发、调试与知识问答场景，设计并实现具备任务理解、仓库检索、
工具调用、代码执行验证与长期记忆能力的智能工程 Agent 平台。统一 Agent Harness 管理任务状态、
上下文预算、工具权限与工作区隔离，支持 Build、Debug、Assistant 三类 Agent 通过任务移交协议协作。

- **Agent Harness：** 基于 LangGraph 编排 + 自研业务层 Harness（任务持久化 / 上下文 Token 预算 /
  工具权限 / 执行审计），实现任务隔离与可恢复；Tool Registry 对齐 MCP 协议。
- **Build 双模式闭环：** 支持从零生成（技术选型 → 骨架 → 模块实现 → 测试脚手架）与
  增量改进（仓库分析 → 影响面评估 → 改动方案）双模式；所有改动基于 git checkpoint
  可回退，修改后经 Verify 独立验证，失败自动回退或由 Supervisor 委派重试。
- **验证闭环：** Verify 先做工具链烟测（语法/导入，权威），再运行自动生成的
   行为探测测试（仅参考报告）；Build 不能自证成功，权威判定来自真实可执行
   信号；烟测失败委派 Build 基于真实报错重试（≤3 轮），仍失败带报告交付由
   用户运行终审；行为探测失败不判死（可能测试自身误报）。
- **Hybrid RAG：** 多格式 Ingestion Pipeline（AST / 文档结构 / 多模态图块），BGE-M3 + BM25 混合召回、
  Rerank 精排、文档侧标注与多信号放行；Assistant 区分仓库知识与历史记忆。
- **Memory 与 Context Engineering：** 短期 / 长期 / 任务三层记忆，写入摘要去重、
  按相关性与时效检索、新决策覆盖旧决策；基于 Token Budget 组织检索结果与工具观察。
- **评测体系：** 自建 Eval Harness（20 个固定任务 + 自动判分：成功率、测试通过率、hit@k、
  工具调用合理性、Token 与延迟），每次变更跑全量回归，驱动迭代优化。
- **工程化：** FastAPI + SSE 流式反馈，PostgreSQL 持久化任务与执行记录，Docker 沙箱隔离执行，
  RabbitMQ + Celery 异步处理索引等长耗时任务。

## 最终原则

项目核心不是技术栈数量，而是形成完整且**可验证**的闭环：

**Understand → Retrieve → Plan → Act → Validate → Remember**

每一步都有真实证据支撑（检索命中、测试通过、执行日志、评测分数），
而不是 LLM 的自述成功。后续所有技术都服务于这个闭环。
