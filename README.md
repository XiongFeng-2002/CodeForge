# CodeForge｜代码锻造智能体平台

面向代码仓库的编程 Agent 平台：**Supervisor** 负责路由、委派与 Worker 间移交，
**Plan / Build / Verify / Assistant** Worker 协作（Debug 暂挂），统一由
**Agent Harness** 管理；配合**知识系统**（增量索引 + 混合检索）、**三层记忆**、
**评测体系**与 FastAPI / React 前端。

核心闭环：Understand → Retrieve → Plan → Act → Validate → Remember。

## 功能一览

- **Agent 编排**：FastAPI 统一入口 → 意图路由（当前为规则关键词路由）→ LangGraph
  Supervisor → Worker 子图；任务状态机、多轮会话、SSE 事件流、`PostgresSaver`
  断点恢复。Assistant 回复支持 `assistant_token` 级流式输出；
- **Plan → Build → Verify → 交付（Spec-Driven）**：Plan 先把需求转成结构化
  SPEC.md（入口契约/边界/验收标准）→ Build 按规格实现 → Verify 做真实工具链
  烟测（语法/导入，权威）与行为探测（自动生成 pytest，仅作参考报告，不参与
  通过判定）→ 交付（zip 打包 / 复制到指定路径 / 跳过）由用户运行终审——模型
  不自证，"能不能跑"由工具链判定，"做得对不对"由用户运行确认。烟测失败会把
  真实报错交回 Build，最多 3 轮验证；
- **知识库**：注册即自动后台索引；git 拉取式 diff（未提交/未跟踪也覆盖）与
  全目录扫描兜底；文件级增量 + 块级复用；Qdrant 稠密召回 + SQLite BM25（关键词）
  + RRF 融合（Chroma 适配器保留为可选后端）；可选 Rerank（bge-reranker-v2-m3，
  默认关闭）；索引算法版本变化时触发全量重建；
- **Assistant 检索举证**：仓库问答带“文件:行号”证据与历史记忆引用；低置信时
  可触发查询改写重查、RRF 保底与只读工具循环；
- **Memory v1**：任务终态自动沉淀、用户画像版本化覆盖、会话归档摘要、软删审计；
- **Eval Harness**：mock 回归 + 检索企业化（真实代码 query 集、Recall/nDCG/MAP、
  Query Rewriting 消融与 adaptive 触发）+ Agent 端到端（真实 LLM + Docker 沙箱
  烟测与探测，6 任务分层）——详见 [评测报告](docs/EVAL_REPORT.md) 与
  [企业化评测](docs/EVAL_ENTERPRISE.md)；
- **工具层**：ToolRegistry 统一注册 / 权限 / 超时；只读工具通过 MCP Server
  挂在 `/mcp`（默认启用，可用 `MCP_ENABLED` 关闭）；
- **前端（React + Vite + TS）**：对话 / 仓库 / 任务 / 记忆页 + zip 交付下载。

## 目录结构

- `backend/`：FastAPI（`api/`）、Agent（`agents/`）、Harness（`harness/`）、
  知识系统（`knowledge/`）、记忆（`memory/`）、评测（`evaluation/`）、数据库（`db/`）
- `frontend/`：React + Vite + TypeScript 交互页
- `demo_repo/`、`demo_qdrant_repo/`：演示用小仓库（注册后可提问）
- `docs/`：接口约定、沙箱、评测与联调等技术文档（均为特定开发阶段的记录，
  与当前实现不一致之处以代码和本 README 为准）
- `docker-compose.yml`：`postgres` 默认；`--profile qdrant` 启动 Qdrant；
  `--profile queue` 启动 RabbitMQ / Redis；`--profile app` 启动
  backend / 索引 worker / beat / frontend

## 快速开始

### 0. Docker Compose 全栈启动（推荐）

先复制环境变量模板：

```powershell
Copy-Item .env.example .env
```

编辑 `.env`：

- LLM：`LLM_PROVIDER=openai-compatible` 时填好 `LLM_BASE_URL`、`LLM_API_KEY`、
  `LLM_MODEL_ID`；不接真实模型时可显式设为 `LLM_PROVIDER=mock`；
- RAG：要使用真实 embedding / rerank 时设 `RAG_PROVIDER=siliconflow` 并填
  `RAG_BASE_URL`、`RAG_API_KEY`；需要重排时设 `RAG_RERANKER_ENABLED=true`；
- 异步索引：设 `KNOWLEDGE_BROKER_ENABLED=true` 后，索引任务交给 RabbitMQ + Celery
  并由 worker / beat 消费与巡检；`.env.example` 默认是 `false`，此时由 API 进程内
  线程池处理，worker / beat 容器不参与索引；
- 向量库：`.env.example` 已默认 `RAG_VECTOR_STORE=qdrant`；Docker Compose 会把
  `RAG_QDRANT_URL` 指向 `http://qdrant:6333`，无需再改。想改用嵌入式 Chroma 时，
  设 `RAG_VECTOR_STORE=chroma` 并安装 `knowledge` extra（见下文）。

一条命令构建并启动全套（Postgres/Qdrant/RabbitMQ/Redis + 后端 + 索引 worker +
beat + 前端）：

```powershell
docker compose --profile qdrant --profile queue --profile app up -d --build
```

打开 http://localhost:5173 即前端。首次运行：

1. 在“仓库”页注册种子仓库，路径填 **`/app/demo_repo`**（镜像内已内置
   demo_repo，即仓库中的 `demo_repo/`）；
2. 等状态 READY 后到“对话”页绑定该仓库提问即可。

注意事项：

- 起容器前先停掉本机手动跑的 backend/frontend/celery，避免 8000/5173 端口冲突；
- **隔离边界**：Docker Compose 形态下 `SANDBOX_MODE=local`，Verify 在 backend
  容器内以子进程执行，隔离边界是 backend 容器本身，并非每个任务一个独立容器；
  需要每任务独立 Docker 沙箱时，请使用下面的宿主机运行方式（默认
  `SANDBOX_MODE=docker`，并先构建沙箱镜像）。

停止并清掉应用容器：

```powershell
docker compose --profile qdrant --profile queue --profile app down
```

### 1. 本机运行后端

以下命令在仓库根目录执行（宿主机默认：Docker 沙箱 + Qdrant + 本地 SQLite BM25）：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[api,dev,knowledge,qdrant,cache]"
docker compose --profile qdrant up -d postgres qdrant
Copy-Item .env.example .env   # 按需填写 LLM_* / RAG_*；不接真实模型可显式改 mock
python -m backend.main        # 启动 API：http://127.0.0.1:8000
```

依赖说明：

- 默认向量库是 Qdrant（`qdrant` extra，`.env.example` 与 `config.py` 默认均为
  `qdrant`）；`cache` 是真实 RAG 下 Redis 证据缓存所需的客户端；`knowledge`
  保留给可选 Chroma 适配器及需要它的测试；
- 改用 Chroma 时设 `RAG_VECTOR_STORE=chroma`，安装 `knowledge` extra，不需要启动
  Qdrant；
- 使用 Celery/RabbitMQ 异步索引时另装 `queue` extra、设
  `KNOWLEDGE_BROKER_ENABLED=true`，并启动 `--profile queue` 的 RabbitMQ；
- 默认 `SANDBOX_MODE=docker`。首次使用验证前需构建沙箱镜像：
  `docker build -t codeforge-sandbox:latest infra/sandbox`；Docker 不可用会直接
  报错，不会静默回退。

真实模型链路配置示例（不创建 `.env` 时代码默认 mock；复制 `.env.example` 后
`LLM_PROVIDER` 已是 `openai-compatible`，缺任一连接项会明确报配置不完整，想离线
运行请显式设回 `mock`）：

```ini
LLM_PROVIDER=openai-compatible
LLM_BASE_URL=https://api-inference.modelscope.cn/v1
LLM_API_KEY=...
LLM_MODEL_ID=Qwen/Qwen3.5-35B-A3B

RAG_PROVIDER=siliconflow
RAG_BASE_URL=https://api.siliconflow.cn/v1
RAG_API_KEY=...
RAG_EMBEDDING_MODEL=BAAI/bge-m3
RAG_RERANKER_ENABLED=true
```

### 2. 前端

```powershell
cd frontend
npm install
npm run dev                  # http://localhost:5173（/api 自动代理到 8000）
```

### 3. 演示路径（3 分钟）

1. 打开 http://localhost:5173，在“仓库”页注册种子仓库，路径填
   `.\demo_repo`（Docker 内填 `/app/demo_repo`；会自动后台建索引，等状态变 READY）；
2. 切到“对话”页，选中该仓库，提问：
   “介绍一下 demo_repo 里 retry 函数做了什么”；
3. 不选仓库，发送“帮我实现一个天气提醒脚本”体验 Plan → Build → Verify →
   等待交付确认 → 打包下载 zip（宿主机运行需已构建沙箱镜像）。

### 4. 评测

```powershell
python -m backend.evaluation.run   # mock 回归，10 个任务
python -m backend.evaluation.run --real   # 检索真实标定（按 .env 的 embedding/rerank 配置）
python -m backend.evaluation.run --agent --workers 3   # Agent 端到端（真实 LLM + Docker）
```

说明：

- `--real` 使用 `.env` 中的真实 embedding；仅当 `RAG_RERANKER_ENABLED=true`
  时才启用 rerank。完整企业化 query 集与指标口径见
  [EVAL_ENTERPRISE.md](docs/EVAL_ENTERPRISE.md)；
- `--agent` 需要真实 LLM 配置，并使用 Docker 沙箱执行生成测试（需已构建
  `codeforge-sandbox:latest` 镜像；Docker 不可用会直接报错）；
- 结果默认写到 `.eval_runs/`（运行时目录，已在 `.gitignore` 中）。

报告与说明见 [docs/EVAL_REPORT.md](docs/EVAL_REPORT.md)。

## 文档索引

- [入口与接口约定](docs/Conventions.md)
- [会话层测试规格](docs/Conversation_Test_Spec.md)
- [Docker 与执行沙箱：链路、依赖与边界](docs/DOCKER_AND_SANDBOX.md)
- [评测报告](docs/EVAL_REPORT.md)
- [企业化评测](docs/EVAL_ENTERPRISE.md)
- [合成评测集方法](docs/EVAL_SYNTHETIC.md)
- [合成评测结果](docs/EVAL_SYNTHETIC_RESULTS.md)
- [RabbitMQ/Celery 真实容器联调清单](docs/BROKER_INTEGRATION.md)

## 已知边界

- 仓库注册当前支持**本地路径**；在线上传源（UPLOAD）规划中；
- 支持文件类型：`.py/.md/.txt/.toml/.yaml/.yml/.json/.rst`；
- 身份暂用 `X-User-Id` 请求头做归属隔离（原型级，不是真正的鉴权；登录/鉴权按
  路线图延后），**不建议直接把服务暴露到公网**；
- 验证沙箱**默认 docker**：Docker 或镜像不可用时验证直接报错，**不静默降级**；
  `SANDBOX_MODE=local` 仅供无 Docker 的开发/测试显式选择（不提供隔离；Docker
  Compose 形态例外，其隔离边界为 backend 容器）；
- 断点持久化依赖 PostgreSQL（`DATABASE_URL` 为 PostgreSQL 时使用
  `PostgresSaver`；其他数据库回退 `InMemorySaver`，断点不持久化）；
- token 级流式输出目前仅覆盖 Assistant 回复；其他 Worker 仍以任务生命周期事件
  为主；
- 评测结果来自小规模自建任务集，具体显著性与边界见相应评测文档。

## 测试

```powershell
python -m pytest -q
python -m ruff check backend tests
```

## 许可证

本项目采用 [MIT License](LICENSE)。
