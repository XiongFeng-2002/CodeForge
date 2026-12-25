# CodeForge：Agent Harness 差距清单与上线评估

> 更新：2026-09。目的：对照企业 Agent 平台的横向能力层，盘点 CodeForge
> 与"可上线产品"之间的差距，并给出产品经理视角的上线边界判断。

## 1. Agent Harness 参考全景

企业 Agent 平台的横向能力层（harness = 把 agent 接入生产所需的基础设施，
区别于 LangGraph 这类编排框架）：

| 组件 | 职责 |
|---|---|
| 执行编排 | 图/循环/路由/中断/断点恢复/取消/排队 |
| 上下文工程 | 窗口管理、超窗摘要、证据注入 |
| 记忆 | 短/长期、任务摘要、画像、生命周期治理 |
| 工具层 | function calling、注册、schema、权限、沙箱执行、超时、审计 |
| 治理与安全 | 租户隔离、权限策略、输入/输出治理、prompt 注入防护 |
| 可观测性 | trace / 指标 / 结构化日志 / 成本 |
| 验证与评测 | 权威信号、金标/回归、失败归因 |
| 模型与路由 | 多模型分层、按任务选型、模式（thinking）控制 |

## 2. 差距清单

优先级：P0=上线前置 / P1=短期增强 / P2=后续。量级按实现估算。

### A. 执行架构

| # | 现状 | 目标（企业做法） | 依赖 | 量级 | 优先级 |
|---|---|---|---|---|---|
| A1 | 所有 worker 强制 LangGraph 子图（assistant/plan/build 单节点也套图） | 图只用于编排与状态机（supervisor/verify）；线性 worker 为普通函数 | base.py/supervisor/worker 改造 | M | P1 |
| A2 | 任务执行 = 每任务一个 daemon 线程（无界，无排队/背压/进程级恢复） | agent 任务接入有界 worker 池/队列（复用索引已走的 Celery），排队+背压+恢复 | celery_app/jobs/tasks 扩展、runner 改造 | M/L | P0 |
| A3 | TaskEventBus 进程内内存队列（单实例可用） | 多实例事件跨进程（Redis pub/sub），SSE 订阅跨进程可靠 | 事件总线实现/替换 | M | P0 |
| A4 | 意图/会话路由为关键词规则（多次咬人：readme/说明/异常词劫持） | 规则保底 + LLM/分类做会话级意图 | 小模型分类接入 | S/M | P2 |

### B. 会话与记忆

| # | 现状 | 目标 | 依赖 | 量级 | 优先级 |
|---|---|---|---|---|---|
| B1 | ✅ 记忆召回带词元命中门限 + scope 语义修正；真实配置（qdrant+siliconflow）下写入同步记忆向量索引、查询混合语义召回（PG 仍为真相源，可重建索引） | 词元命中门限 + scope 语义修正（仓库检索只含该仓任务记忆与 owner 级画像/摘要） | memory/service.py | S | P0 |
| B2 | ✅ 沉淀时 LLM 分类+提炼（user_preference/decision/fact/skip）：偏好自动路由 PROFILE（topic 版本化）、decision/fact 落 TASK、闲聊 skip 不进记忆与摘要；滚动/会话摘要只压缩有价值轮次 | 沉淀时 LLM 提炼结构化摘要（topic/content/payload，仍存 memory_entries 表） | 提炼器注入（规则兜底+LLM） | S/M | P0 |
| B3 | ✅ 记忆生命周期：TASK 7d / SESSION_DIGEST 14d / PROFILE 30d 默认保留期（expires_at + EXPIRED）；后端周期 sweep（含向量索引移除）；仓库删除/归档级联过期任务记忆；idle 24h 后端自动 digest（memory_maintenance beat 1h） | 保留期/归档/过期清理/可见性规则 | service/store | S | P2 |
| B4 | ✅ 会话模型为"会话一等公民"；短期记忆分层（最近 6 轮原文 + 滚动 digest + owner 画像）+ 全局 token 滚动预算（memory/window/evidence 20/30/45 分层裁剪，assistant_context 事件记录 dropped）已落地；超窗 LLM 增量叙事摘要（compact_conversation narrative）完成 | 窗口内最近消息注入 + 超窗 LLM 摘要（企业两级上下文） | assistant/conversation/摘要器 | M | P0 |

### C. 工具层激活（function calling）

| # | 现状 | 目标 | 依赖 | 量级 | 优先级 |
|---|---|---|---|---|---|
| C1 | ✅ provider 已支持 function calling；assistant 已接第一把只读工具 repository_summary（概览问答） | provider 支持 function calling/tool 响应回填，并扩散到其余 worker | llm/base、openai_compatible、mock、assistant/graph | S | P0 |
| C2 | ✅ 工具注册表全量激活：read_file / repository_summary / search_code / write_file / run_command / search_web（可选）已注册；plan/build/probe 落盘与 verify 烟测/探测执行全部经 registry.invoke（write/execute 权限门 + 路径越界校验 + run_command 命令白名单 + 绑定沙箱后端 docker/local）。write/execute 不暴露给模型自主调用；read_file/search_code 对模型隐藏 root，执行层按仓库注入 | worker 动作工具化，经注册/schema/权限/沙箱/审计调用 | C1、tool_registry 补全 | L | P0 |
| C3 | ✅ 首刀代码完成 + 单测绿：assistant 在“索引检索 + 改写重查仍低置信”时进入 ≤3 轮只读 tool loop（search_code / read_file 自主精读），命中转证据并记录 assistant_tool / assistant_tool_loop；plan 探测到外部知识依赖时调用 search_web（未配 key 不注册）。真实模型触发与真实 Tavily 调用待真机验收 | 工具结果回填 prompt → 模型继续决策（tool loop）；后续扩展外部 MCP/更多自主工具 | C1/C2 | M | P0（首刀代码完成） |

### D. 治理与安全

| # | 现状 | 目标 | 依赖 | 量级 | 优先级 |
|---|---|---|---|---|---|
| D1 | ✅ harness/permissions 落地 PermissionPolicy：Agent→allowed 映射（assistant=read / plan=read+write（SPEC 落盘 + 联网调研）/ build=write / verify=write+execute）；worker 调用注册表统一走 policy.allowed_for，不再手写权限；registry 越权拒绝 + 策略注入测试 | 权限闭环：策略来源（任务类型/角色）→ allowed 集合 → 工具调用越权拒绝+审计 | C2 | M | P0 |
| D2 | ✅ 已验收：ContextBuilder 不可信资料标记 + 各 worker 反注入提示 + 真实模型对抗样例通过（概览路径与 RAG 检索路径均未执行仓库内注入指令）；结构化回归测试在。敏感操作 HITL 确认、输出侧治理与自动化注入回归集待补 | 输入治理：系统提示与不可信输入隔离、不可信内容标记（非指令）、工具输出不进指令通道、敏感操作 HITL 确认、输出侧限制 | harness 注入层 | M | P0 |
| D3 | 鉴权= X-User-Id 请求头；仓库接受本地路径；沙箱**已改为默认 docker 且不静默降级**（2026-09-15：daemon/镜像不可用即抛 `SandboxUnavailableError`，local 必须显式选择）；compose 形态仍为容器内 local（隔离边界=backend 容器），待独立执行器 | JWT/登录、限流、路径白名单、每任务独立容器执行器、按用户配额 | config/api/沙箱 | L | P0（上线阻塞） |
| D4 | harness/runtime、validation 空壳 | 填实（执行上下文/取消/配额；输出/参数校验）或明确裁剪 | 视 A2/C2 形态 | S | P1 |

### E. 可观测性与工程

| # | 现状 | 目标 | 依赖 | 量级 | 优先级 |
|---|---|---|---|---|---|
| E1 | ✅ llm_call 事件（contextvar 遥测、真实 usage）进入任务事件，聚合进 /metrics；任务级 audit 保留 | 结构化日志 + 统一 trace（run_id/task_id 贯穿各 worker/LLM/工具），LLM token/成本计数 | 日志基建 | M | P0 |
| E2 | ✅ /healthz（PG+Qdrant）与 /metrics（Prometheus 文本：任务耗时 avg/p50/p95、LLM token、记忆/索引 job/缓存计数） | 任务成功率/延迟/LLM 调用与成本/队列积压指标 + /healthz 探针 | E1 | S/M | P0 |
| E3 | 无 CI（ruff 有、测试本地跑） | CI：lint+类型+测试+eval mock 门禁 | 流水线 | S/M | P1 |
| E4 | evaluation 实验代码与产品同仓 | 标记/收敛为实验域，避免"缝合感" | 无 | S | P2 |

### F. 外部协议与集成

| # | 现状 | 目标 | 依赖 | 量级 | 优先级 |
|---|---|---|---|---|---|
| F1 | ✅ MCP Server（SDK 2.x MCPServer + streamable HTTP）挂载 /mcp：repository_summary / read_file 经 ToolRegistry + PermissionPolicy 调用（read 权限、repo 归属校验、路径越界拒绝）；X-User-Id 身份缺省 anonymous；调用审计 codeforge.mcp；HTTP 握手 / tools/list / 调用 / 越权单测绿 | 外部 agent/客户端经标准 MCP 协议复用 CodeForge 只读检索；后续补 search_knowledge / 会话工具、OAuth 硬化 | C2/D1 | S | P2 |

## 3. 执行路线（顺序与理由）

1. **止血（P0 快件）**：B1+B2（记忆召回/提炼）→ B4（会话窗口）——不引新存储，直接改善产品核心体验；
   **当前进度**：B1/B2 完成；B4 完成会话-仓库绑定与会话级记忆召回，
   原始消息窗口注入/超窗摘要待做。
2. **骨架（P0 主线）**：C1→C2→C3（function calling 激活工具层）+ D1（权限闭环）+ D2（注入防护）；
   **当前进度**：C1 完成第一刀——provider 工具调用支持 + assistant 概览工具
   （repository_summary 只读工具，按“概览短语规则门 + 模型自主决定”触发，绑定当前
   仓库、不允许模型传任意路径；探测/提取失败自动降级普通检索；事件 assistant_tool
   记录 phase/ok/决策与提取耗时/结构预览，供审计与演示）。C2 第一刀已走通：
   repository_summary 注册化（ToolSpec→OpenAI schema 单一来源），assistant 执行
   改为 registry.invoke + read 权限门；随后 write_file / run_command 收口完成：
   plan/build/probe 写文件与 verify 三处命令执行全部经注册表（命令白名单 +
   路径越界校验 + 沙箱注入），verify 事件带 sandbox 后端标记。
   D1 已落地：PermissionPolicy（Agent→allowed 映射），plan/build/verify/assistant
   调用注册表全部改走策略层，registry 越权拒绝并带注入覆盖测试。
   D2 第一刀已落地：不可信资料分隔标记 + 各 worker 反注入提示约束 +
   结构性回归测试（system 不被污染、资料只在数据区）。
   剩余：search_knowledge 注册、敏感操作 HITL/输出侧治理。

   工具循环首刀（2026-09）代码完成（单测绿）：assistant 在“索引检索 + 改写重查仍低置信”时
   进入 ≤3 轮只读 tool loop（search_code / read_file 自主精读；root 由执行层
   注入，工具结果回填消息并转证据条目）；plan 在需求依赖外部知识时经 search_web
   联网查证（tavily + SEARCH_API_KEY，未配不注册；结果带来源仅作资料
   注入，沙箱保持断网）。真实模型触发与真实 Tavily 调用待真机验收。

   删除一致性（企业式）已落地：IndexJob 泛化 kind（index/cleanup），仓库删除
   时先登记 cleanup job 再解除归属，由现有 worker 幂等清理向量 collection +
   本地索引（404 视为成功、瞬时错误重试、beat 恢复复用）；不再静默吞掉
   Qdrant 删除失败。cleanup 维护已闭环：FAILED cleanup 延迟 5 分钟复活
   （revives 持久计数，上限 3 次）+ 周期对账 GC（60s，collection × repos ×
   活跃 cleanup 命令，清未知孤儿）。

   MCP Server（Roadmap P2/12）已落地首刀：ToolRegistry 只读工具
   （repository_summary / read_file）经 PermissionPolicy + repo 归属校验暴露为
   MCP 工具并挂载 /mcp（MCPServer 2.x + streamable HTTP，父应用 lifespan 常驻
   会话管理器）；X-User-Id 头身份（缺省 anonymous）+ repo_id 显式传参；
   越权/仓库不存在/路径越界均以 ToolError 返回；codeforge.mcp 审计日志。
   待办：search_knowledge / 会话类工具、OAuth 硬化。
3. **扩展**：A2/A3（队列与事件总线）→ D3（鉴权/租户/沙箱）→ E1/E2（可观测）；
4. **收口**：A1（worker 协议瘦身）、E3/E4、A4/B3/D4 等。

依赖约束：C2 依赖 C1；D1 依赖 C2；A2 与 A3 可并行；D3 独立但影响上线。

## 4. 产品经理视角：照此实现能否合格上线

### 4.1 评估维度

- 价值主张：面向开发者/团队的"代码生成 + 可提问"闭环，差异点 = Spec-Driven
  + 真实信号验证 + 产物交付（与"黑盒生成代码"的竞品有叙事差异）；
- 用户旅程：发需求 → 看规划 → 产物+验证报告 → 交付 → 顺着产物提问——闭环
  概念完整，但"顺着产物提问"（自动注入 RAG）尚未打通，旅程有断点；
- 核心流程稳定性：任务状态机/断点/交付已具雏形；执行并发与多实例仍是单机
  单进程形态，稳定性边界=单实例；
- 数据安全与多租户：owner 过滤有基础，但无真正鉴权、无路径/文件安全策略、
  无注入防护——**这是当前最大的上线风险**；
- 成本：多模型已分层（对话主模型/查询理解小模型），无配额/限额/成本核算；
- 可运维：无可观测性、无 CI，发布与排障成本高；
- 合规/风险：prompt 注入、越权工具调用、生成代码执行安全均未治理。

### 4.2 结论

- **作为"可演示的 MVP/技术预览"**：现在已合格——能讲清架构、跑通核心闭环；
- **作为"向种子用户开放的 private beta"**：完成 P0（B1/B2/B4、C1-C3、D1-D3、
  A2/A3、E1/E2）后合格，需配白名单邀请、用量限制、日志与回滚；
- **作为"公开 GA/多租户生产上线"**：P0 全部 + P1 大部分完成后仍不建议直接
  GA——还差灰度发布、SLA/容量、成本与合规审计、安全渗透等运营面工程。

真实行业路径也基本如此：AI 产品普遍从 limited preview 起步（白名单+用量
限制+监控+快速回滚），用真实用户补评测集与 badcase，再逐步放大。CodeForge
按本清单推进到 P0 完成即具备 private beta 条件。

## 5. 主要取舍与风险

- 工具层激活（C）会引入"模型自主调工具"的安全面：权限闭环（D1）与注入
  防护（D2）必须先于或同步于 C2 落地，顺序不可颠倒；
- 队列化（A2）会改变任务执行语义，需保留现有 TaskRunner 兼容层/迁移路径；
- 多轮上下文（B4）增加 token 成本，需与成本计量（E1/E2）配套；
- 注入防护没有银弹：纵深防御（隔离+标记+确认+审计）是正确形态。
