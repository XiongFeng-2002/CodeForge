# Eval 企业化规划（评测集与指标）

> 更新：2026-09。背景：M3 真实标定暴露当前评测集"玩具化"——query 边界清晰、
> 干扰少，检索无区分度，rerank 增益测不出/不稳定。本文件记录企业真实做法
> 调研结论与本项目落地路线，供面试与后续排期使用。

## 1. 现状自评（诚实口径）

- marker 组 query=文件内唯一标记：测"机制通不通"，不是测"检索好不好"；
- 语义难例组（3 个）：每主题仅 1-2 个干扰文件、query 直白，真实 BGE-M3
  多数直接置顶 → rerank 无提升空间，且样本太小结论跨次翻转；
- 结论：现有任务集可作回归基线，但**不能回答"检索/重排/问答效果有多好"**。

## 2. 企业评测集怎么来（三层来源）

1. **真实用户 query（金标，最重要）**：从线上日志采样，人工标注
   gold evidence（相关文档/chunk/期望回答）；覆盖真实分布的模糊、
   口语化、同义改写、跨文件、不可答问题；
2. **风险切片人工构造**：围绕"容易失败的场景"设计用例（检索易混淆对、
   多跳推理、条件式问题、知识库中没有答案的不可答问题）；
3. **LLM 合成扩充**：RAGAS TestsetGenerator 等从语料生成多样化 query
   （简单/多跳/条件/比较 + persona），合成样本需人工抽检后入集。

治理要求：测试集**版本化 + 分域分层**（每层单独报指标），发布门禁用
基线对比（Recall/MRR/成功率下降即拦截）。

## 3. 指标怎么选（分层三角）

| 层 | 回答的问题 | 指标 |
|---|---|---|
| 检索层 | 有没有把必要证据找回来并排好？ | Recall@k、Precision@k、MRR、nDCG@k、MAP |
| 精排层 | rerank 是否优于召回序？ | 上述指标的 rerank 开/关 delta |
| 生成/端到端 | 答案准不准、忠不忠实、有没有引用依据？ | Answer Correctness/EM、Faithfulness、Answer Relevancy、Context Precision/Recall |
| 系统层 | 快不快、贵不贵？ | 延迟、token/成本、可用性 |

北极星指标（业务可采纳率/成功率）由用户侧定义，再向下拆解到各层。

## 4. RAGAS 是什么（开源 RAG 评估框架）

两大能力：

- **LLM-as-judge 指标**：输入 question + retrieved contexts + answer，
  用 LLM 打分——Faithfulness（答案是否忠于检索上下文，防幻觉）、
  Answer Relevancy（答没答到点上）、Context Precision/Recall
  （检索上下文是否精准/完整）。无需人工标注标准答案。
- **TestsetGenerator**：从知识库文档自动生成合成评测集（多跳/条件/
  persona 多样化），缓解"没有真实 query"的冷启动问题。

接入注意：RAGAS 判分本身调 LLM（有成本与方差，需多次取均值），
需要问答链路产出 answer——离线检索评测（我们当前形态）不直接适用。

## 5. 本项目落地路线（渐进，不做重写）

- P0（已完成 2026-09）：真实代码语料快照 + 26 条分层人工金标 query，
  落地见下节；保留 marker 组作回归；
- P1：指标补齐检索层 Recall@k / nDCG@k / MAP（当前只有 hit@k/MRR）；
- P2（可选）：接 RAGAS——用真实 LLM（ModelScope Qwen 已接）做
  问答链路评测（faithfulness/answer relevancy），并用其测试集生成器
  从代码文档扩充 query；
- 治理：`.eval_runs` 基线版本化，发布门禁对比。

## 6. P0 落地与首跑（2026-09）

- 语料：`backend_knowledge` = backend/config.py + knowledge/ 全量真实源码快照
  （31 文件 ≈ 2350 行，运行时复制，保留 backend/ 相对路径，不污染源码树）；
- Query 集：26 条，分五层——L1 功能定位(5) / L2 行为机制(6) / L3 配置切换(5) /
  L4 链路任务(5) / L5 模糊口语(5)，每条标注 1-2 个 gold rel_path；
  定义见 backend/evaluation/enterprise_tasks.py；
- 运行形态：同一语料每个 run 只索引一次（265 chunks / 一次 embedding 调用），
  26 条 query 共享索引批量检索（runner 支持共享语料），符合企业
  "固定语料快照 + query-gold 对"评测形态；
- 真实首跑（BGE-M3 + bge-reranker-v2-m3，LLM mock）：35 任务（9 基线 + 26 企业）
  整体 91.4%；9 条原基线与 23 条企业 query 全过，3 条失败切片：
  1) e2e_loc_rerank_provider_call：无 rerank 时 gold 排第 2，rerank 后掉出 top5；
  2) e2e_cfg_embedding_switch：gold factory.py 只到第 5，rerank 后掉出；
  3) e2e_vague_ignored_dirs：无 rerank 时 gold 排第 1，rerank 后掉出。
  三条金标人工复核均正确——企业任务集开始出现真实区分度与可深挖的失败切片
  （rerank 在"模块描述型代码检索"上存在误伤，不能无脑全开）。

### 6.1 失败切片技术归因（chunk 级复现，2026-09）

对 26 条企业 query 做 chunk 级 rerank 复现（bge-reranker-v2-m3），结论：

- rerank 分数不是普遍偏低：top1 绝对分跨度 0.01~0.99（均值 0.38），一半以上
  query 打出 0.5~0.99 的清晰高分，排序可信；
- **负优化与低分强相关**：6 条 rerank 负优化任务里，gold 文件的最佳 rerank
  绝对分全部 ≤ 0.11（0.001 / 0.006 / 0.016 / 0.073 / 0.096 / 0.108），其中 3 条
  被挤出 top5 直接失败、3 条从第 1 掉到第 2；
- 对照：无变化/提升任务的 gold 分普遍 0.3~0.99，最低也有 0.126；
- 归因：rerank 的失灵集中在"低分置信区"——口语模糊 query（依赖/缓存目录
  会不会入库）、弱命名装配文件（factory、rerank 具体调用）与代码块词面/
  语义对齐弱，交叉编码器打不出区分度，排序接近噪声；而 BGE-M3 embedding
  靠 docstring 语义仍能命中（scanner 案例 dense=0.571 排第 1）；
- 工程方向：低分置信区跳过 rerank 保底融合序已落地为 1A（见 7.2）；
  仍为候选：rerank 输入带文件路径/docstring 上下文，或 RRF 分与 rerank 分
  加权而非纯替换。三条失败切片可作为调优验收用例。

## 7. P1 指标补全（Recall@k / nDCG@k / MAP，已完成 2026-09）

- grader.retrieval_metrics 在 hit@k / MRR 之上补齐 recall@{1,3,5}、
  ndcg@{1,3,5} 与 map（金标文件级二值相关；nDCG 用 1/log2(rank+1)），
  runner 输出与 no_rerank 对照及 rerank_ndcg_gain；单测覆盖数学正确性。
- 真实重跑（35 任务，一次索引 265 chunks）：整体 success_rate 91.4% 不变，
  但新指标暴露 MRR 掩盖的排序质量损失：
  * 26 条企业任务 rerank_ndcg_gain：负 9 / 正 6 / 零 11——MRR 口径只能看到
    负 6 条，nDCG 对"命中但排位后移/多金标丢一"更敏感；
  * 9 条任务 success=1（hit@5 命中）但 ndcg@5<0.95，其中 6 条 rerank 后
    ndcg 下降。典型：e2e_vague_why_not_ready 的 MRR=1.0（repo.py 排第 1）
    掩盖了 service.py（第二 gold）掉出召回；e2e_vague_deleted_file_cleanup
    ndcg@5 从 1.0 跌到 0.387；e2e_flow_stale_recovery map 0.5→0.25；
  * 结论：双金标/多证据 query 下"通过"≠"排得好"，Recall/MAP/nDCG 才是
    后续调优（低分保底、改写）的可量化验收口径。

### 7.1 Query Rewriting 实验（已完成 2026-09，HyDE 未做）

背景：P1 揭示 rerank 低分置信区（9/26 任务 rerank_ndcg_gain<0），根因是
口语化 query 与代码块语言分布鸿沟（bge-reranker-v2-m3 打不出区分度，而
BGE-M3 靠 docstring 语义仍能命中）。候选解法：便宜模型（硅基流动
Qwen/Qwen3-8B，独立 QUERY_* 配置）把 query 改写为带代码术语/标识符的检索
query。工程形态：QueryRewriter 抽象 + Mock（CI 确定性）；改写失败回退原
query；eval CLI 支持 --query-mode baseline|rewrite-full|rewrite-recall|
adaptive|adaptive-rrf。

实验档位（真实链路、rerank on、26 条企业任务，单次运行）：

速度根因（重要）：Qwen3 是推理模型、默认 thinking 模式——单次改写实测
15~16s；硅基流动支持 API 顶层 enable_thinking=False，关闭后单次 <1s。
已落地：LLMSettings/QuerySettings.disable_thinking（QUERY 默认 True），
OpenAICompatibleLLM 请求自动携带 enable_thinking=False；全量改写档从
~15 分钟降到 ~2 分钟。

关 thinking 后的同条件四档（真实链路、rerank on、26 条企业任务）：

| 指标均值 | baseline | rewrite-full | rewrite-recall | adaptive（低置信触发） |
|---|---|---|---|---|
| MRR | 0.7500 | 0.6667 | 0.7692 | 0.7628 |
| nDCG@5 | 0.7485 | 0.6733 | 0.7820 | 0.7769 |
| MAP | 0.7051 | 0.6442 | 0.7417 | 0.7353 |
| Recall@5 | 0.8269 | 0.7308 | 0.8654 | **0.8654** |

adaptive 实现：先原 query 跑一轮 rerank，top1 绝对分 < 0.2 判定低置信
（依据：失败切片 gold rerank 分全部 <=0.11、成功任务普遍 >=0.3），才触发
改写并以 rewrite-recall 方式重查（改写召回 + 原 query 精排）；未触发 query
直接用第一轮结果，不调 LLM。实测触发 11/26 条（42% 改写调用量），四指标
接近全量 rewrite-recall（差 <0.01）且显著优于 baseline——验证"改写只需按
低置信触发，不必全量"。触发集中观察：3 条真正提升排序（supported_suffixes
0.63→1.0、why_not_ready 0.61→0.85、deleted_file_cleanup 0.39→0.65），
约 8 条触发无改进（含"已排对仍低分"与"改写救不回"两类）——阈值 0.2 偏宽，
后续可收窄到 0.1~0.15 或叠加"首轮未命中"信号减少白调。

关键发现（两轮对照后结论稳定）：
- **rewrite-recall 四指标全面优于基线**（+2.6~+3.9pct），失败集与基线相同
  但排序质量全面改善（e2e_vague_why_not_ready nDCG 0.61→0.85、
  deleted_file_cleanup 0.39→0.65）——改写主要价值在召回端，低风险净正；
- **rewrite-full（改写也用于精排）全面劣于基线**（-8~-10pct）：关 thinking
  的改写输出用于精排时噪声被放大（6 条失败 vs 基线 3 条；thinking 版曾
  救回 e2e_vague_ignored_dirs，关 thinking 版未救回——改写质量跨模式
  不稳定，"改写救精排"不可靠）；
- 结论：不是"精排用原 query 还是改写 query"二选一，而是**改写只进召回、
  精排保持原 query、低置信才改写重试**——adaptive 档实测 42% 改写调用量
  即达近全量 rewrite-recall 效果（两轮 thinking 开/关实验均支持）；
- 局限：单次运行、26 条小样本、rerank 服务有波动；方向已验证但幅度需
   多 runs 确认；HyDE（假设回答多路召回）尚未实验。

### 7.2 1A：改写重查 + RRF 保底（adaptive-rrf，已完成 2026-09）

背景：adaptive（改写重查）救回部分召回，但改写救不回的任务（rerank 低分
且 RRF 已命中）仍会被 rerank 把关切掉。1A 在 adaptive 之后加 RRF 保底：

```
Q1 首轮（召回 Q1 + 精排 Q1）
  -> 低置信（rerank top1 < 0.2）
  -> Q2 改写重查（召回 Q2 + 精排 Q1）   # 改写只进召回
  -> 仍低置信/无改善 -> RRF(Q1) 保底    # 不再采信低分精排
  -> RRF 也为空才走只读工具循环
```

产品 assistant（agents/assistant/graph.py）按此路径实现：第二次重搜必须
传 rerank_query=Q1（曾漏传导致精排误用 Q2=rewrite-full 形态，已修复并由
单测锁定）；新增 assistant_rrf_fallback 事件与 Prometheus 计数。

同批对照（真实链路、rerank on、26 条企业任务，runs=3；语料快照为当前
代码，baseline 与 7.1 批次不同属正常，跨批只比方向不比数值）：

| 档位 | MRR | nDCG@5 | Recall@5 | MAP | hit@1 | rerank 负优化数 |
|---|---|---|---|---|---|---|
| baseline | 0.7821 | 0.7828 | 0.8654 | 0.7404 | 0.6923 | 4 |
| adaptive（改写重查） | 0.8013 | 0.8119 | 0.8846 | 0.7788 | 0.7308 | 3 |
| adaptive-rrf（1A） | 0.7949 | 0.8269 | 0.9423 | 0.7823 | 0.6923 | 0 |

结论：

1. **1A 相对 baseline**：Recall@5 +7.7pp（0.8654→0.9423）、nDCG@5 +4.4pp、
   MAP +4.2pp、MRR +1.3pp，rerank 负优化归零；本批 4 条负优化任务
   （hybrid_fusion / rerank_provider_call / ignored_dirs /
   deleted_file_cleanup）全部修复，Recall 回到 1.0；
2. **1A 相对 adaptive**：Recall@5 +5.8pp、nDCG@5 +1.5pp、MAP +0.3pp，
   但 MRR -0.6pp、hit@1 -3.9pp——RRF 保底是用 top1 精度换召回，因为低分
   任务最终采纳 RRF 融合序；若产品更看重首答命中，可只在 RRF 保底前保留
   adaptive 的改写采纳；
3. **归因**：负优化修复的主要贡献是 RRF 保底（最终证据由 RRF 提供），
   改写单独的价值体现在 adaptive 档的 MRR/hit@1 提升上；两者分工为
   "改写修排序、RRF 保召回"。

复现：

```powershell
python -m backend.evaluation.run --real --query-mode baseline --runs 3
python -m backend.evaluation.run --real --query-mode adaptive --runs 3
python -m backend.evaluation.run --real --query-mode adaptive-rrf --runs 3
```

结果 JSON 在 .eval_runs/latest_real.json、exp_adaptive.json、
exp_adaptive-rrf.json（raw 同前缀）；明细对照见
.eval_runs/compare_1a.md（旧批次备份在 .eval_runs/legacy_20260907/）。

局限：26 条小样本、rerank 服务跨批波动（±1~2pp）、语料快照随代码演进；
方向结论（RRF 保底消除低分把关损失）稳定，精确幅度需更大样本与版本化
语料确认。

## 8. 面试口径

- 不编"提升 X%"：讲清评测集来源分层、指标分层、失败切片设计、基线
  版本化，比单个百分比更能扛拷打；
- 对 rerank：真实数据（M3）显示强 embedding 检索下 rerank 增益有限且
  波动，价值在更大候选池/长尾查询——评测设计的边界诚实说明。
- 落地组合（1A）：低置信改写重查（改写只进召回、精排锚 Q1）+ 仍低置信
  退 RRF 保底；真实 26 条 runs=3 显示 Recall@5 +7.7pp、nDCG@5 +4.4pp、
  负优化归零，代价是 hit@1 略降——"RRF 保召回、改写修排序"。
- **显著性边界（2026-09-14 补，务必先说）**：上面的 +7.7pp 是测量值，
  不是显著结论。对 `latest_real` 与 `exp_adaptive-rrf` 做任务级配对检验
  （bootstrap 2 万次 + 符号翻转置换 2 万次）：Recall@5 +7.7pp，95% CI
  [−1.9pp, +21.2pp]，p=0.37（3 条升 / 1 条降）；nDCG@5 +4.4pp，CI
  [−5.7pp, +16.2pp]，p=0.48；MRR +1.3pp，CI [−9.6pp, +13.5pp]，p=0.88；
  hit@1 0.0pp，p=1.00——全部跨零，26 条样本不足以宣称显著。
  被问"怎么证明不是偶然"时的答法：先承认不显著并给出区间，再用
  「可点名到具体任务 + 事先有机制假设 + 同批单变量对照 + 反向证据（4 条
  任务变差）」论证方向性，最后给扩样本与版本化语料的计划（详见
  Roadmap 9f）。
- **复现命令（2026-09-14 落地为正式命令）**：

  ```powershell
  python -m backend.evaluation.significance `
    --base .eval_runs/latest_real.json `
    --current .eval_runs/exp_adaptive-rrf.json `
    --task-prefix e2e_ --markdown .eval_runs/significance_1a.md
  ```

  输出每指标的均值差 / 95% CI / p 值 / 逐条升降任务；`--json` 另存结构化结果。
  当前 26 条企业集的完整结果：hit@1 +0.00pp（p=1.0000）、hit@5 +7.69pp
  （CI [+0.00pp, +19.23pp]，p=0.5041）、recall@5 +7.69pp（CI [−1.92pp,
  +21.15pp]，p=0.3737）、ndcg@5 +4.41pp（p=0.4845）、mrr +1.28pp
  （p=0.8775）、map +4.19pp（p=0.4877）——全部跨零。
  **顺带一个可用于面试的点**：hit@5 是"2 条提升、0 条下降"，看起来一边倒，
  但 p 仍是 0.50——因为不一致的对数只有 2 对，配对符号检验的 p 值下限就是
  `2×(1/2)^2 = 0.5`。这说明**样本量不够时，方向再一致也到不了显著**，
  不是方法有偏。
