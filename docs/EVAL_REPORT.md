# CodeForge 评测报告（Eval M2）

> 生成方式：`python -m backend.evaluation.run`（mock 回归，确定性、离线）。
> 真实模型标定（M3）规划中，不在本回归报告中。

## 汇总（2026-09 基线）

| 指标 | 数值 |
|---|---|
| 任务总数 | 10 |
| 通过 | 10 |
| 成功率 | 100% |
| 平均耗时 | ~0.8s/任务 |

## 任务构成

- assistant_retrieval × 6：对固定 fixture 仓库跑真实检索链路
  （Chroma + BM25 + Rerank），按期望命中文件判分；
- build × 4：跑真实 Build → Verify 闭环（mock LLM），判产物存在 +
  pytest 验证通过。

## 检索指标样例（每个检索任务）

```
hit@1 = 1, hit@3 = 1, hit@5 = 1, MRR = 1.0
embedded_texts = 6, embed_calls = 1, query_calls = 2
no_rerank_mrr = 1.0, rerank_mrr_gain = 0.0
```

说明：

- hit@k：期望文件是否出现在前 k 名；MRR：第一个正确结果的排位倒数；
- embedded_texts / embed_calls：索引阶段实际嵌入的块数与批量调用次数（成本代理）；
- rerank_mrr_gain：当前为 MockReranker 消融（顺序与关键词一致，增益为 0），
  真实 rerank 收益需在 M3 真实标定模式中测量。

## 判分原则

- 面向可观察结果（产物 / 验证通过 / 命中文件），不绑定实现细节；
- 规则判分优先，保证回归确定性；mock 进 CI，real 仅用于标定；
- 功能演进 = 加任务/加类别并重标基线，不重写框架。

## 真实标定（Eval M3，2026-09）

> 命令：`python -m backend.evaluation.run --real`
> （真实 embedding=BGE-M3 + 真实 rerank=bge-reranker-v2-m3，硅基流动；
> 只跑检索任务；LLM 保持 mock；结果写 `.eval_runs/latest_real.json`）

| 指标 | 数值 |
|---|---|
| 任务数 | 6（检索） |
| 通过 | 6（100%） |
| hit@1 / MRR | 1.0 / 1.0 |
| 平均耗时 | ~1.8s/任务（mock 为 ~0.6s，真实 API 调用） |
| rerank_mrr_gain | 0.0（任务集原因，见下） |

### 语义难例与 rerank 真实结论（2026-09 二期）

新增 3 个语义难例任务（real_only，mock 回归跳过）：fixture 为同主题成对
文件，query 用中文自然语言、代码为英文，词面不重叠，逼出真实
embedding/rerank 的语义判别力。真实标定 9/9 全过，hit@1/MRR 仍为 1.0。

结论：

- 真实 BGE-M3 + 混合检索在 marker 型与语义难例上均把目标置顶
  （hit@1=1.0），前置检索质量高；
- rerank_mrr_gain=0 是**天花板效应**：目标已被检索放到第 1 时 rerank
  无可提升，非 mock 假象；rerank 的价值定位为防御性（候选池扩大 /
  查询退化时维持排序质量），要测其增量需要"检索失败"对抗性用例，
  留作后续（M3 三期）；
- 顺带修正：检索指标按**文件级去重**后统计（同文件多 chunk 只保留最高
  排位），避免 chunk 数量影响文件排名。

### 多次运行方差聚合（2026-09 三期）

命令：`python -m backend.evaluation.run --real --runs 3`，输出每任务
数值指标的 mean/std 与通过率（`.eval_runs/latest_real.json`），并保留
每次运行的排序明细（`.eval_runs/latest_real_raw.json`）供诊断。

关键观察（两次 runs=3，共 6 样本/任务）：

- 多数任务零方差（hit@1=1.0、std=0）：真实模型检索稳定；
- `retrieval_semantic_periodic`：无 rerank 时 hit@1 出现 0.67±0.58
  （network.py 偶发挤到目标前），rerank 把目标稳定拉回第 1；
- `retrieval_semantic_normalize`：首次 runs=3 中 rerank 两次把目标
  挤出 top1（增益 -0.33），第二次 runs=3 完全稳定——跨次不一致；
- 结论：rerank 在语义难例上的影响**时正时负、跨次不稳定**，单次运行
  的增益结论不可信；当前样本量（6 次/任务）不足以定论，需 runs≥5
  或扩充任务集做统计性结论。这是"为什么评测要 runs 聚合"的直接证据。

### 遗留

- 更大样本量（runs≥5）下 rerank 增益的统计结论与基线趋势存档；
- 对抗性用例构造"检索失败 → rerank 拉回"（可选）。

## Agent 端到端评测（2026-09，真实 LLM + Docker Verify）

> 命令：`python -m backend.evaluation.run --agent --workers 3`
> （真实 LLM = .env 主模型；Docker 沙箱 codeforge-sandbox 内真实执行
> pytest；结果写 `.eval_runs/latest_agent.json` + raw 明细）

| 指标 | 数值 |
|---|---|
| 任务数 | 6（L1 单函数 / L2 边界 / L3 结构化返回） |
| 通过 | 6（100%） |
| 总耗时 | ~2 分钟（3 并发） |
| verify 重试 | 0（一次写对） |

任务示例：run(text) 单词计数、四则计算器（除零抛错）、摄氏→华氏、
满减边界、去重排序、日志 ERROR 统计。每条需求钉死 run() 签名与示例断言，
fallback hello 项目无法通过；链路证据：build_generated → handoff →
verify_tests_designed → verify_executed（pytest returncode=0）→ verify_passed。

诚实局限（交付基线声明，已定取舍）：

- **自证偏松风险**：Verify 设计测试时会读 Build 产物（白盒），且与 Build
  同模型家族，存在"测试复读实现 / 一致地错"的可能；6/6 含金量需人工
  抽检确认，评测未保留产物快照（本轮收尾不做）；
- 未实施（记为取舍）：Verify 黑盒化（只看规格）、金标 pytest（人工断言）、
  runs 多轮聚合、任务加难（多文件/类级）、plan worker + spec 化评测；
- 路由修复：评测任务显式 task_type_hint=build，规避消息措辞命中
  Assistant 关键词被错误路由（顺带暴露产品规则路由的脆弱性）。

企业化评测（真实 query 集 / Recall·nDCG·MAP / Query Rewriting 四档 /
adaptive 低置信触发）详见 EVAL_ENTERPRISE.md。
