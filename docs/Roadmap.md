# CodeForge 路线图与待做优先级

> 更新日期：2026-09
> 口径：交付目标 = “有交互页面的可演示产品”，因此**前端优先级上调**；
> 企业化上线主线继续按依赖推进。全量测试约 300 项，lint 干净。

## 1. 已完成（当前能力基线）

- 平台编排：FastAPI → 意图路由 → Supervisor(LangGraph) → Build/Verify/Assistant；
  任务状态机、多轮会话、SSE、PostgresSaver 断点恢复；
- Build → Verify 独立验证 → 失败带证据重试 → HITL 交付（路径/复制/zip）；
- Plan Worker（Spec-Driven，2026-09）：BUILD 需求自动先进 Plan 产出结构化
  SPEC.md（目标/非目标/入口契约/边界/文件结构/验收标准）→ Build 按规格实现
  → Verify 验证；评测/显式 hint=build 直实现不受影响；真实冒烟全链通过
  （Docker pytest 5 passed）；配套修复规则路由 readme/说明 宽词劫持；
- Verify 对齐 Codex/Claude Code 验证哲学（2026-09，瘦身重构）：权威信号 =
  真实可执行（L0 烟测：py_compile 语法 + 入口导入）；L0 失败驱动 Build 有限
  修复（≤3 轮），耗尽转 DEGRADED 带报告交付（无交付配置保持 FAILED）；
  LLM 生成的测试降级为"探测报告"（执行但不当通过条件、不触发修复，避免
  模型出题考模型的自证陷阱）；删除参考实现交叉验证 / 失败归因 / spec 修订
  循环等自证机制；独立 VERIFY 任务保持 FAILED 语义；前端区分展示
  "自动验证未通过（已尽力交付）"与"基础通过但行为探测未通过（仅供参考）"；
- 知识库：注册即自动后台索引、git 拉取式 diff / 全扫兜底、文件级增量 + 块级复用、
  Chroma + BM25 + Rerank 混合检索、算法版本化迁移；
- Assistant 检索举证 + Memory v1（任务记忆/画像/会话归档）；
- Prompt 角色分层（2026-09-14）：`ContextBuilder` 新增 `history=`，system 唯一且永不裁剪、
  对话历史按真实 user / assistant 角色交替重建（不再拍平成"工具观察"）、证据与观察留在带
  标签的 untrusted 块；`PROMPT_ROLE_LAYOUT=flat` 可回退；顺带修正 usage 缺失时的 token
  兜底估算（原先只统计最后一条消息）；
- 符号索引（2026-09-14，BM-2 ① 的前置）：`backend/knowledge/indexing/symbols.py` ——
  AST 抽 def/类/方法/嵌套函数（qualname + 行范围 + 签名）落 SQLite，随增量索引同步
  维护（改文件重写、删文件清理、对账纳入孤儿清理），库缺失时按已索引文件回填；只读
  查询 `KnowledgeService.find_symbols(name)` 支持名字精确 / `Class.method` 精确 / 前缀；
  不改变 chunk 布局故不升 `store_version`（避免为符号表触发整仓重嵌）；
- 沙箱强制隔离（2026-09-15）：默认模式改 docker（config / .env.example / 工厂三处），
  `mode=docker` 时不再静默回退——daemon 不可用或镜像缺失即抛 `SandboxUnavailableError`
  并给出可操作提示；`local` 必须显式选择且打 warning（结果不作为隔离证据）；
  `/healthz` 暴露 sandbox 状态、`/metrics` 暴露 `codeforge_sandbox_isolated`；
  唯一例外是 compose 形态（容器内无 daemon），待独立沙箱执行器解决；
- Eval Harness M1+M2：10 任务回归、hit@k/MRR、rerank 消融、embedding 成本计数、
  answer-points 判分工具；
- 工具与治理（2026-09）：ToolRegistry 全量激活（read_file / repository_summary /
  write_file / run_command，schema 单一来源）；plan/build/probe 落盘与 verify
  执行全部经注册表 + 命令白名单 + 路径越界校验；D1 PermissionPolicy
  （Agent→allowed 策略）落地；D2 注入防护真实模型对抗验收通过（概览+检索路径）；
  沙箱本机切 Docker（daemon 不可用自动回退 local）；
- 索引与删除可靠性（2026-09）：新增文件自动索引（提问前懒检测 + beat 周期扫描）；
  索引写入失败不再假 SUCCESS（重试→FAILED）；删除一致性企业化——IndexJob 泛化
  kind=cleanup，删除仓库登记 cleanup job 由 worker 幂等清理 + 延迟复活 +
  对账 GC（collection × repos × 命令）；
- 会话与上下文（2026-09）：会话一等公民（新建/列表/恢复/重命名 + 删仓库联动），
  前端左右分栏可折叠；短期记忆分层（最近 6 轮原文 + 滚动 digest + owner 画像）+
  全局 token 预算规划器（assistant_context dropped 审计）；
- 记忆产品化（2026-09）：LLM 分类沉淀（user_preference/decision/fact/skip +
  写前 novelty 判断）；偏好自动路由画像；PG 真相 + Qdrant 语义索引混合召回；
  记忆写审计事件 + 前端“记忆”管理页（可查删）；会话摘要异步 worker 化；
- 检索兜底（2026-09）：代词消歧小模型 + 低置信自适应重搜（rerank top1<0.2 →
  改写重查 → 择优 + assistant_retry_search 审计事件）已接入 assistant 产品路径；
- 只读工具循环 + 代码搜索（2026-09）：注册 search_code（授权仓库内文本搜索，
  read 权限、跳过依赖/构建目录、root 由执行层注入）；assistant 在“索引检索 +
  改写重查仍低置信”时进入 ≤3 轮只读 tool loop（search_code / read_file 自主
  精读），命中转证据条目并记 assistant_tool / assistant_tool_loop 事件；
  read_file 对模型隐藏 root 防止任意路径（代码完成 + 单测绿；
  真实模型触发验收待跑）；
- Plan 联网调研（2026-09）：search_web 只读工具注册进 plan（SEARCH_PROVIDER=
  tavily + SEARCH_API_KEY；未配 key 不注册，fail-closed 不用假搜索）；
  Plan 探测到需求依赖外部知识时联网查证，结果带来源以【工具观察】注入 SPEC，
  搜索失败不阻塞规划（plan_web_search 事件）；沙箱仍保持断网
  （代码完成 + 单测绿；真实 Tavily 调用待跑）；
- Evidence Cache（2026-09，替代 C3 主线）：规范化精确键 + 语义相似双检、绑定
  repo 索引指纹失效；InMemory（默认/测试）+ Redis（运行时共享）双实现，命中
  跳过检索/重排，统计进 /metrics；
- MCP Server 暴露（2026-09）：ToolRegistry 只读工具（repository_summary /
  read_file）经 PermissionPolicy + repo 归属校验后暴露为标准 MCP 工具，挂载
  /mcp（streamable HTTP）；用户身份走 X-User-Id 头（缺省 anonymous）、repo_id
  由调用方显式传入；跨用户访问拒绝、路径越界拒绝、codeforge.mcp 审计日志；
  HTTP 握手 / tools/list / 调用 / 越权单测绿；
- infra（2026-09）：Postgres/Qdrant/RabbitMQ/Redis compose + 应用容器化配置
  （backend/frontend/worker/beat 的 Dockerfile + app profile 一键起全套；
  镜像待本机构建验证）；文档：设计/约定/面试备忘。

## 2. 优先级调整说明

- 命令行/API 演示看不出真实效果 → **前端交互页提前到 P0**；
- 交付对象按“面试官/评审演示 + 真实试用”双目标准备，先交互页，不做重型后台；
- 评测真实标定（M3）不再阻塞交付，作为 P1 数据佐证项。
- 用户注册/登录与鉴权硬化按当前沟通**延后**：先做功能与企业化主线的可见部分。
- SSE 事件流（任务生命周期）已接入；**token 级文字流按方向决策后置**：项目主打
  Agent 后端能力，不做对话打字机式渲染的优先投入。

## 3. 待做优先级

### P0：让项目“看起来像一个可演示产品”（本阶段）

| # | 事项 | 目标 / 验收 | JD 关键词 | 依赖 | 量级 |
|---|---|---|---|---|---|
| 1 | **前端交互页**（React/Vite/TS 轻量 SPA） | 聊天输入、仓库注册与索引状态、任务结果与证据展示、交付 zip 下载（已联调跑通） | 全栈、前端工程、SSE/流式 | 现有 API 稳定 | L（MVP 完成；SSE 待接） |
| 2 | **一键启动与部署文档** | compose 一键起 + README 快速开始 + 种子 demo 仓库（已落地） | Docker/Compose、工程化交付 | 无 | S（已完成） |
| 3 | **Eval 报告交付物** | 把 M2 报告整理成可展示文档，README 提供回归命令 | 评测/质量意识 | Eval M2 | S（已完成） |

### P1：企业化主线（按依赖推进）

| # | 事项 | 目标 | 依赖/说明 | 量级 |
|---|---|---|---|---|
| 4 | Qdrant 适配器 + 向量存储配置开关 | 兑现服务化向量库，多 worker 前置 | 真实容器联调通过（2026-09：全量索引 / 混合检索+rerank / 增量块级复用均验证） | M（完成） |
| 5 | 持久化索引任务 + 后台队列 | M1：IndexJob 表 + 幂等 + 恢复（完成）；M2：RabbitMQ+Celery 投递 + acks_late + DLX（正常链路联调通过；异常演练 6.1/6.2 与 6.3 失败重试均通过）；recover 触发点改为 beat 周期（30s）+ worker 启动兜底（完成，真机验证通过） | 4 之后开 worker | M/L（M1/M2 完成） |
| 5b | 索引任务失败分层（企业化） | L1 PG 终态（完成）；L2 瞬时失败错误分类 + 指数退避（完成）；L3 任务入口兜底（完成）；L4 DLX 保留期 TTL=7 天（完成；方案见 BROKER_INTEGRATION §6.6） | 5 之后 | S/M（L1-L4 全部完成） |
| 5c | 死信消费者（企业形态） | 主 worker 只订阅 codeforge.index；独立 dead_letter 进程对照 PG 处置死信（orphan/redeliver/archive）；orphan/archive 真机验收通过；默认不启用（见 BROKER_INTEGRATION §6.7） | 5b 之后 | S（完成） |
| — | 删除仓库级联取消索引 job | 仓库删除时取消 QUEUED/RUNNING 任务（历史终态保留），消息重投被认领守卫跳过（完成） | 仓库删除流程 | S（已完成） |
| 6 | 鉴权与多租户硬化 | 登录/JWT、接口鉴权、限流、仓库路径白名单 | 上线安全基线（按用户指示延后） | L |
| 7 | 在线仓库源（UPLOAD） | 上传 zip → 隔离解压 → 事件触发索引 | 配合 6 | M |
| 8 | 沙箱安全硬化 + 可观测性 | 强制容器沙箱、配额；结构化日志/指标/健康探测 | 上线信任边界 | L |
| 9 | Eval M3：真实模型标定与趋势 | `--real` + 语义难例 + `--runs N` 聚合全部完成；真实数据：多数任务零方差，rerank 在难例上时正时负（periodic 拉回、normalize 曾降级），单次结论不可信；遗留：runs≥5 统计结论与基线趋势、对抗性用例 | Eval M2 | M（主体闭环；统计结论/对抗用例可选） |
| 9b | Eval 企业化（评测集与指标） | P0 真实语料 + 26 条五层金标 query 落地，真实首跑 91.4%；P1 Recall@k/nDCG@k/MAP 补齐并重跑——rerank_ndcg_gain 负 9/正 6/零 11，9 条 success=1 但 ndcg@5<0.95（MRR 掩盖排序损失），详见 EVAL_ENTERPRISE.md；P2 可选 RAGAS 问答评测 | 9 之后 | L（P0/P1 完成；P2 待排期） |
| 9c | Query Rewriting 实验 | QUERY_* 独立小模型（Qwen3-8B + enable_thinking=False，单次改写 16s→<1s，全量档 15min→2min）；四档对照完成：rewrite-recall 全面优于基线（Recall@5 +3.9pct）、rewrite-full 全面劣于基线、adaptive（低置信 top1<0.2 触发）用 42% 改写量达近全量 rewrite-recall 效果——结论"改写只进召回、精排保持原 query、低置信才改写重试"；检索仍低置信时再走 search_code/read_file 只读 tool loop 兜底；待办：阈值收窄减少白调；HyDE 未做，详见 EVAL_ENTERPRISE.md 7.1 | 9b 之后 | M（四档实验完成；adaptive + 工具兜底已接入，阈值调优与 HyDE 待排期） |
| 9d | ~~生成项目自动注入知识库~~ **作废（2026-09-15）** | 产品决定：`.workspaces` 是临时缓存目录，用户永远不会关联它、也不需要手动销毁。原实现（交付前自动注册 `generated` Repo 并 submit_index）与"交付完成即自动清理"直接冲突，故作废，由 WS-1 的自动清理取代。若将来仍要"交付后能对这个项目问答"，正确做法是把产物落到用户资产目录（用户指定交付路径或对象存储）再对其建索引，索引指向资产而不是缓存 | 由 WS-1 取代 | —（已作废） |
| WS-1 | 工作区自动清理（缓存目录语义） | 目标：`.workspaces/<user>/<task>` 一律视为临时缓存，用户不可见、无需手动销毁。**已完成（2026-09-15）**：①交付完成即清理（打包 / 复制到目标目录后）；②"跳过"统一语义为**不交付 = 清理信号**，交付结果不再回传工作区路径；③"路径交付"不再支持就地保留工作区，未填目标路径即失败并保留现场供排查；④删除幂等 + 路径越界校验（只允许删 workspace_root 内目录）+ `workspace_cleaned` / `workspace_cleanup_failed` / `workspace_expired` 事件审计；⑤移除 9d 的自动注册与交付 payload 的 `generated_repo` 字段；⑥**定时兜底（`backend/workspace/maintenance.py` + beat 每小时 + 服务/worker 启动各扫一次）**：失败任务过 `WORKSPACE_FAILED_TTL_SECONDS`（默认 24h）清理工作区且状态不变，`WAITING_HUMAN` 过 `WORKSPACE_PENDING_TTL_SECONDS`（默认 7d）则终止任务（转 FAILED，解除会话卡住）并清理；单任务失败不影响整轮 | 9d 作废之后 | S（完成） |
| 9e | Agent 端到端评测（真实 LLM + Verify 客观执行） | --agent 模式：真实 LLM（主模型）跑 BUILD 任务集，Docker 沙箱（codeforge-sandbox）真跑 pytest 判通过，--workers 并发；6 条分层任务（L1 单函数/L2 边界/L3 结构化返回），任务显式 task_type_hint=build 规避路由关键词歧义；首跑 6/6 通过（~2min，3 并发）；详情记录 verify 重试/事件序列/pytest returncode。待办：产物快照保留人工抽检（当前临时目录清理后不可复盘）、测试严格度抽检（Verify 自证偏松风险）、runs 多轮聚合、任务加难 | 9c 之后 | M（链路跑通，抽检/聚合待补） |
| 9f | 检索指标显著性检验（配对 CI + 置换检验） | **CLI 已落地（2026-09-14）**：`python -m backend.evaluation.significance --base ... --current ... [--task-prefix e2e_] [--markdown ...] [--json ...]`，支持 runs 聚合 / 单次汇总 / 逐 run 明细三种结果文件，输出每指标「均值差 / 95% CI / p 值 / 逐条升降任务」，15 条单测覆盖；实测 26 条企业集：Recall@5 +7.69pp（CI [−1.92pp, +21.15pp]，p=0.3737）、nDCG@5 +4.41pp（p=0.4845）、MRR +1.28pp（p=0.8775）、hit@1 0.00pp（p=1.0000），全部跨零。**待做**：扩样本（26→100+，重点补 L3/L5 模糊问法）+ runs 3→10 + 语料快照版本化后复跑；把 CI 固化进评测报告 | 9b/9c 之后 | S（命令完成；扩样本待排期） |
| BM-1 | 模块级任务能力（仓库内改动） | 现状：BUILD 链路"仓库盲"——工作区为空、plan/build 拿不到仓库（real_agents 只给 assistant 注入 knowledge/repo）、烟测仅扫根目录 `*.py`、交付只有 zip/目录，因此只能交付独立本地脚本。目标：支持"在已有仓库新增/修改模块"并交 diff。四层改造（工作副本 / 上下文来源 / 验证分层 / diff 交付）与最小化方案见 [BUILD_MATURITY.md](BUILD_MATURITY.md)，全部做成加法分支，默认路径零改动 | 9f 之后（面试后启动） | L（MVP 约 400~500 行含测试，分三波） |
| BM-2 | 模块级 MVP（纯 Python、无外部服务） | 五件套：①plan/build 注入仓库检索证据 + SPEC 增加改动点/回归范围（只改提示词）——**前置的符号索引已完成（2026-09-14，见"已完成"节）**②git worktree 工作副本 + `base_revision` ③diff 交付（worktree 现成 `git diff`）④**✅ 递归烟测 + 入口识别扩展（完成 2026-09-14：递归编译、跳过缓存/依赖目录、pyproject scripts / main·app·cli·run·server·`__main__` / src 布局 / 唯一顶层文件兜底；11 条单测）**⑤仓库自带测试优先 + **基线对比**判定（先记录改动前红测试，只判新增失败）。覆盖"不需要外部服务的纯 Python 模块级任务" | BM-1 | M（④ + 符号索引完成；①②③⑤ 待做） |
| BM-3 | 依赖装配（L2 之一） | 读 requirements / pyproject，构建期把依赖烘进沙箱镜像（tag 带依赖哈希）或挂离线 wheelhouse；解决"产物 import 第三方库即失败"的现状 | BM-2 之后 | M |
| BM-4 | 服务容器 + fixture（L2 之二） | SPEC 声明所需服务 → 临时容器 + 同一 user-defined network（仅内网、不给出网出口）→ 迁移与种子数据钩子；覆盖登录/鉴权这类集成任务 | BM-3 之后 | L |
| SB-1 | 独立沙箱执行器（部署形态的每任务容器隔离） | 背景：compose 形态下 backend 跑在容器里、容器内没有 docker daemon，verify 只能以容器内子进程执行（隔离边界 = backend 容器），这是 2026-09-15 沙箱强制化之后**唯一保留的例外**。目标：把"起沙箱容器 → 执行命令 → 回收结果"独立成一个执行器（宿主机进程或 K8s Pod），后端只投递验证任务、不再自己跑代码；顺带拿到并发闸门、按用户配额与凭据隔离。明确不解决依赖装配与服务容器（属 BM-3 / BM-4） | 沙箱强制化之后（不阻塞秋招演示） | M（200~400 行 + 一个部署单元） |

### P2：差异化与增强

| # | 事项 | 说明 | 量级 |
|---|---|---|---|
| 10 | 索引版本快照切换 | active_version + 回滚，配合 worker 一致性 | L |
| 11 | Memory v1.5 | 记忆主线完成：窗口+滚动 digest（LLM 增量叙事，每 5 滚出轮次）+ idle/end 长期摘要 + 语义 topic 身份 | M |
| 11b | 记忆质量修复（B1/B2/B4 完成，2026-09） | B1/B2/B4 完成；LLM 分类 + 写前 novelty 判断 + 偏好路由画像；PG 真相 + Qdrant 语义索引混合召回；memory_written 审计 + 记忆管理页；B3 生命周期；语义 topic 归一化；超窗 LLM 增量叙事摘要全部完成。待办：无（进入长期维护） | 11 之后 | M（记忆主线完成） |
| 12 | MCP Server 暴露 | ✅ 完成（2026-09）：ToolRegistry 只读工具暴露为 MCP 工具（repository_summary / read_file），挂载 /mcp，权限/归属校验 + 审计 + 单测绿；待办：search_knowledge / 会话工具、OAuth 硬化 | M（完成） |
| 13 | LLM 意图路由 / 多模型分层 | 规则 → 小模型分类；提炼用轻量模型 | M |
| 14 | CI 回归门禁 | mock Eval + 单测接入流水线 | S/M |

## 4. 近期执行顺序（建议）

1. 前端交互页（先定技术栈与页面范围，再动手）；
2. 一键启动/种子 demo，让前端与后端联调闭环；
3. Eval 报告整理成交付物；
4. 之后按 P1 顺序推进企业化主线。

## 5. 横切原则（每步都遵守）

- 写入与读取分离：索引/embedding 永不进读链路；
- 面向结果评测：Eval 断言可观察结果，不绑定实现细节；
- 接口与存储抽象：VectorStore/MemoryStore/调度器均可替换，换实现不改上层；
- 文档随代码更新：完成一项，同步 Roadmap 状态。

## 6. 交付基线声明（2026-09 收尾）

收口口径：**交付基线 = 能演示、能讲清架构取舍、能经住基础拷打**；
未达此线的工作才排期，其余一律记为"已规划未实施（取舍）"，不再逐步展开。

当前交付基线（均已跑通）：FastAPI 入口 → 意图路由 → Supervisor(LangGraph)
→ Build/Verify（Docker 沙箱真实 pytest）→ 交付；知识库注册即索引（队列/
增量/混合检索/重排）；前端交互；Eval 检索企业化（P0 真实 query 集、P1
指标、Query Rewriting 四档 + adaptive）与 Agent 端到端 6/6；全量测试绿。

取舍清单（有方案、不阻塞交付，按真实需求再启用）：
- 生成项目自动注入知识库（9d）——当前交付后需手动关联仓库；
- Agent 评测完善：Verify 黑盒化 / 金标 pytest / 产物快照抽检 / runs 聚合 /
  任务加难（9e 尾项）；
- 产品规划升级（部分完成）：Plan Worker + spec 化已落地；剩余分级路由
  （简单直 build、复杂先 plan）与 spec 用户确认交互、Verify 按 spec 黑盒化
  待启用——与金标测试同一条线；
- RAG：P2 RAGAS 问答评测、改写阈值收窄、HyDE；
- 评测统计口径：显著性检验（配对 CI + 置换检验）落地为正式命令 + 扩样本 +
  语料快照版本化（9f）；
- 模块级任务能力（BM-1）：MVP（BM-2）→ 依赖装配（BM-3）→ 服务容器与 fixture（BM-4）；
- 沙箱执行器（SB-1）：compose 形态下的每任务独立容器隔离；当前本机形态已强制容器，
  仅容器化部署形态是例外；
- 工作区自动清理（WS-1）：已全部完成——交付完成即清理 + 失败/挂起超时的定时兜底
  （9d 已作废）；
- 生产硬化：鉴权/沙箱默认 Docker/索引版本快照/在线仓库源/CI nightly。
