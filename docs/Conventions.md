# CodeForge 入口与接口约定

本文档固化 CodeForge 入口层的实现约定，是后续子 Agent 适配（从
`debugging-agent` / `Codebase_RAG` 移植）必须遵守的接口契约。

## 1. 分层与目录

```text
backend/
├── __init__.py
├── main.py             # uvicorn 入口（python -m backend.main / codeforge-api）
├── config.py           # 统一配置（LLM_ / API_ / TASK_ 前缀，从 .env 加载）
├── llm/                # LLM 抽象：LLMProvider Protocol / Mock / 工厂
├── api/                # FastAPI 路由 / SSE / 事件总线 / 任务执行器（create_app）
├── agents/             # supervisor（编排层）+ build / verify / assistant（worker）
│   ├── base.py         # AgentSpec 契约
│   ├── intent.py       # 意图路由（RuleIntentRouter）
│   ├── stubs.py        # default_agents 存根
│   ├── supervisor.py   # SupervisorState / build_supervisor / Handoff 协议
│   ├── build/          #   实现 worker（骨架待实现）
│   ├── verify/         #   测试设计与验证 worker（骨架）
│   ├── assistant/      #   检索举证 worker（骨架待实现）
│   └── debug/          #   按需能力（暂挂，未注册）
├── harness/            # task.py（状态机）+ context / runtime / validation / permissions
├── tools/              # 工具注册表（ToolSpec / ToolRegistry / builtin_tools），MCP 对齐
├── knowledge/          # ingestion / parsers / chunking / indexing / retrieval
├── memory/             # short / long / task memory（后续实现）
├── workspace/          # Working Copy / 沙箱 / git checkpoint 回退
├── evaluation/         # eval_harness + 任务集（后续实现）
└── db/                 # TaskStore 接口与内存实现（后续 PostgreSQL）
```

导入约定：包根为 `backend`，所有跨包导入使用 `backend.` 前缀
（如 `backend.harness.task` / `backend.api.app`）。

## 2. 角色模型与协作

```text
用户设计任务
  → Supervisor：理解、拆分、委派、决策（重试 / 换 worker / 交付）、与用户交互
  → Build：实现（可选 LLM 自审门）
  → Verify：测试设计（覆盖边界）→ 写测试 → 执行 → 比对预期/实际 → 记录证据报告
  → Assistant：知识库建设 + 检索举证（供用户问答与其它 worker 复用）
  → Debug：按需（暂挂）——验证反复失败且用户需要根因修复时启用
```

- **Worker 只负责完成任务，不直接与用户交互**；交付、确认、进一步询问都由 Supervisor 收口。
- 验证失败的重试闭环：Verify 把失败证据回传 Supervisor → Supervisor 委派 Build 带证据重试
  （≤3 轮）→ 仍失败则交付失败报告，提示用户可按需启用 Debug。
- Worker 接口统一、实现分级：`AgentSpec.build()` 返回"可被 supervisor 调度的节点"——
  build / verify / debug 为编译子图（内部需要 checkpoint / 审批中断 / 并行分支），
  assistant 为普通函数节点（线性检索）；评审标准：内部是否需要 checkpoint / 审批中断 / 并行分支。

## 3. Task 状态机

```text
PENDING -> RUNNING -> (WAITING_HUMAN <-> RUNNING) -> SUCCESS | FAILED
```

- `WAITING_HUMAN` 对应 HITL（LangGraph interrupt），恢复时回到 RUNNING；当前入口
  已定义该状态，恢复端点随交付交互（resume）实现接入。
- 状态迁移由 `Task.transition()` 校验，非法迁移抛 `ValueError`。
- 事件（`TaskEvent`）挂在 Task 上，`seq` 是事件在 `task.events` 中的下标，
  SSE 客户端按 `seq` 去重（断线重连安全）。
- 事件类型约定：`task_created / task_started / routed / handoff /
  agent_started / agent_completed / task_completed / task_failed`。
- 执行审计：`Task.audit` 记录每步 `{step, agent, duration_ms, new_events}`，随每步落库
  （§4.1 执行记录；图外策略钩子，不写进图节点）。
- Context Manager（§4.2）：`backend/harness/context` 的 `ContextBuilder` 统一组装 messages
  ——Token 预算（字符/4 估算）、检索证据与工具观察分区（观察低信号，超预算先丢）；
  Build / Verify 的 LLM 调用都经它组装。
- **Prompt 角色分层（2026-09-14）**：messages 按四层组织——system（指令层，唯一一条、
  永不裁剪）、对话历史（按真实 user / assistant 交替重建，最多占可用预算 40%、从最旧丢）、
  证据与观察（留在最后一条 user 消息的 `<untrusted_data>` 块里：不进 system、也不伪造
  tool 角色）、当前输入。传 `history=` 才启用；不传时仍是 system + user 两条，旧调用点
  零改动。`PROMPT_ROLE_LAYOUT=flat` 可回退为单条 user 拼装（历史仍单独成节，不再冒充
  "工具观察"）。

## 4. Agent 契约（子 Agent 必须遵守）

每个 Worker 是一个 `AgentSpec(name, description, build)`，`build()` 返回
"可被 supervisor 调度的节点"——编译子图或普通函数节点：

- **子图 Worker**（build / verify / debug）：状态 Schema 与 `SupervisorState` 一致，
  内部可含 checkpoint、审批中断、并行分支；
- **普通节点 Worker**（assistant）：直接是 `(state) -> partial_update` 函数，
  无内部状态需要 checkpoint。

子图输入/输出约定：

```text
输入:  state["task"]                  # Task 快照（含 request）
输出（partial update）:
  status:  "SUCCESS" | "FAILED" | "WAITING_HUMAN"
  result:  dict | None
  error:   str | None
  events:  list[{"type", "payload"}]  # 只返回本轮新增事件（增量）
  handoff: HandoffRequest | None      # 申请移交时设置
```

重要：父图节点通过 `subgraph.invoke(state)` 调用子图，**只回传增量字段**。
直接返回子图完整状态会把带 reducer 的通道（如 events）重复追加。

### 4.1 图内 vs 图外（LangGraph 边界）

| 留在图内（LangGraph） | 拿出图外（Harness / runner） |
|---|---|
| 路由、移交、并行分支、审批中断、checkpoint 恢复 | 权限校验、超时、Token 预算 |
| worker 子图节点（build / verify / debug 内部编排） | 任务状态落库、审计记录、事件发布 |
| 状态通道（执行位置） | 多租户过滤、工作区管理 |

- 图节点只做"调用 + 传递"，不内联业务策略；runner 在每步前后执行策略钩子
  （鉴权 → 执行 → 审计 → 发布事件）。
- 统一入口：所有任务都经 supervisor 图，简单任务也不例外——统一入口是策略强制不遗漏的载体。
- 不进图：后台长任务（索引 / embedding，走队列，完成后以事件 resume 图）、定时任务、
  非 agent 请求。

## 5. Handoff 移交协议

```python
HandoffRequest = {
    "target": str,    # 目标 Worker 名（build / verify / assistant）
    "reason": str,    # 移交原因
    "context": str,   # 上下文快照（关键观察 / 失败现场）
    "attempt": int,   # 由 supervisor 填写
}
```

- 子 Agent 设置 `handoff` 后由 supervisor 统一转发：先校验目标存在，再计数，
  再派发；`handoff_count >= max_handoffs` 时任务 FAILED（防循环）。
- `max_handoffs` 由 `build_supervisor(max_handoffs=...)` 决定，初始状态中的
  `max_handoffs` 仅作审计记录，不是防护依据。

## 6. Tool Registry（MCP 对齐）

每个工具：`name / description / inputSchema(JSON Schema) / permission /
timeout`。`permission` 取值 `read / write / execute`，调用时声明允许集合，
注册表统一校验（越权抛 `ToolPermissionError`，超时抛 `ToolTimeoutError`）。

- 内置只读工具在 `backend.tools.builtin_tools`，文件访问必须限制在授权根目录内。
- 后续从两个 demo 移植的工具（`search_codebase / lookup_symbol / read_context /
  apply_patch / run_command` 等）按同一 ToolSpec 注册。

## 7. LLM 抽象

所有 Agent / Supervisor 只依赖 `LLMProvider` Protocol：

```python
class LLMProvider(Protocol):
    def generate(self, messages: list[ChatMessage]) -> str: ...
    def stream(self, messages: list[ChatMessage]) -> Iterator[str]: ...
```

`LLM_PROVIDER=mock` 时使用确定性 `MockLLMProvider`（无网可测）；
OpenAI-compatible 等真实供应商走 `OpenAICompatibleLLM`（.env 配 `LLM_*`）。

> 边界说明：LLM 抽象为**自研薄封装**（多供应商 / Mock 解耦），不是 LangChain `ChatModel`；
> LangChain 系当前只用了 LangGraph 编排。Knowledge 系统迁移时再评估复用 LangChain
> 检索 / 向量库原语。

## 8. 存储与事件总线

- `TaskStore`（Protocol）：`create/get/update/list`。当前 `InMemoryTaskStore`，
  生产实现为 `SqlAlchemyTaskStore`（`backend/db/sql_store.py`，SQLAlchemy + PostgreSQL，
  原型可用 SQLite 文件）；接口不变，调用方无需感知。
- `TaskEventBus`（内存实现）：SSE 发布/订阅，后续可换 Redis Pub/Sub。
- 任务执行约定：`TaskRunner` 用 `supervisor.stream(..., stream_mode="values")`
  逐节点产出状态，把新增事件实时发布到总线，**每步把状态/事件/断点快照落库**，
  执行结束后把最终状态写回 Store。
- LangGraph checkpointer：`create_checkpointer`（`backend/db/checkpointer.py`）——
  PostgreSQL 用 `PostgresSaver + ConnectionPool`（`thread_id = task_id`），
  非 PostgreSQL URL 回退 InMemorySaver（仅开发兜底，断点不持久化）。
- 执行沙箱（`backend/sandbox/`）：`Sandbox.run(workspace, args)` 在隔离环境执行测试。
  `SANDBOX_MODE=docker` 用 **docker-py 管理容器生命周期**：detach 创建（`codeforge.sandbox`
  标签 + 资源限制）→ 轮询退出 → 超时 `kill` → 用完移除；服务启动时 `cleanup_orphans()`
  按标签回收崩溃残留容器。镜像 `infra/sandbox/Dockerfile`（`docker build -t codeforge-sandbox
  infra/sandbox`）；`local` 为开发兜底（本地 venv）。Verify 通过 Sandbox 跑 pytest，
  成功判定来自真实执行证据。
- 基础设施：`docker compose up -d postgres` 启动 PostgreSQL
  （账号/密码/库名见 docker-compose.yml）；`DATABASE_URL` 见 `.env.example`。

## 9. API 约定

```text
POST   /api/conversations             创建会话（按 X-User-Id 隔离）
POST   /api/conversations/{id}/messages  会话内发消息（多轮；交付挂起时走 resume）
GET    /api/conversations/{id}        会话详情 + 任务列表
POST   /api/tasks                    创建任务（message / repo_path / task_type_hint / metadata）
GET    /api/tasks                    任务列表
GET    /api/tasks/{id}               任务详情（含 events）
GET    /api/tasks/{id}/events        SSE 事件流（先回放后实时，终态后关闭）
POST   /api/tasks/{id}/resume        交付交互恢复（WAITING_HUMAN → 接收用户回复后继续）
GET    /health                       健康检查
```

- `task_type_hint` 显式指定时覆盖意图路由；未指定时由 `IntentRouter`
  （当前为规则实现，后续可换 LLM）决定任务类型，与 supervisor 内部路由保持一致。
- 多轮会话：一个用户消息 = 一个 Task（带 `conversation_id`）；引用上一任务的修改类消息
  带 `referenced_task_id`（原型期为规则判断，后续升级会话级 LLM 分类）。
- 最小鉴权：请求头 `X-User-Id` 标识用户，缺省 anonymous；会话 / 任务 / SSE 全部按
  user_id 过滤，跨用户访问返回 403。
- 启动：`python -m backend.main` 或 `codeforge-api`。

## 10. 与现有 demo 的适配边界

| demo | 适配目标 | 需要改动 |
|---|---|---|
| debugging-agent | Verify Worker（测试设计与执行）+ 未来 Debug 模式 | 复用其隔离工作区 / 沙箱 / AST 工具 / 审计记录；去掉 HITL，改为自动执行 + 可选 LLM 审查门 + 证据报告 |
| Codebase_RAG | Knowledge 系统 + Assistant Agent | indexing/retrieval/storage 平移到 `backend/knowledge`；`get_engine()` 单例改 repo_id 维度；rag_tools 包成 ToolSpec；`RAGEngine.answer` 证据循环作为 Assistant 子图节点 |

两条原则：**不照搬，按本节契约适配**；**先有契约，再填实现**。
