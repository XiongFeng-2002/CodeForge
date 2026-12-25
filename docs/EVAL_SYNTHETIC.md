# 合成评测集：代码定位能力（CodeForge）

> 更新：2026-09-07。目的：把"评测集构建方法论"做成能扛住面试拷打的完整
> 故事——语料怎么造、gold 怎么保证权威、指标为什么这么选、结果怎么解读、
> 局限是什么。与 [EVAL_ENTERPRISE.md](EVAL_ENTERPRISE.md)（真实语料 26 条）
> 互补：那边解决"真实分布"，这边解决"可控规模与难度分层"。

## 1. 设计口径（防自证是第一位）

- **gold 由构造器注入**：生成合成仓库时，目标函数是"我们埋进去的"，答案
  （rel_path + 函数 + 行号）在写代码的同时确定，任何 LLM 都不参与标注；
- **gold 元数据放语料目录之外（sidecar）**：曾踩过 gold.json 被索引的坑——
  元数据文本泄漏进语料后，L1 查询会直接命中答案文件，评测虚高；已修复并
  加单测防止回归（见 §5 教训）；
- **判分全规则**：hit@k / Recall@k / nDCG@k / MRR / MAP 均为文件级二值比对，
  不用 LLM judge；
- **分层**：L1 精确名 / L2 语义 / L3 口语模糊 / L4 跨文件链路，每档单独报数，
  避免平均分掩盖失败区。

## 2. Pipeline 与命令

```text
corpus.py（合成仓库生成器 + gold 注入，3 域 × 3 目标 + 公共噪声）
  -> queries.py（每目标 L1/L2/L3 + 每域 L4 + 负例；同 seed 可复现）
  -> runner.run_suite（synthetic suite，真实 embedding/rerank，共享索引）
  -> summary.py（三档对照汇总 + adaptive 触发统计）
  -> review_worklist.py（20% 人工抽检工作单：query + gold + 真实源码）
```

跑法（需真实 API key，结果写 `.eval_runs/`）：

```powershell
python -m backend.evaluation.run --real --suite synthetic --runs 3 --query-mode baseline
python -m backend.evaluation.run --real --suite synthetic --runs 3 --query-mode rewrite-recall
python -m backend.evaluation.run --real --suite synthetic --runs 3 --query-mode adaptive
python -m backend.evaluation.synthetic.summary
```

语料规模：3 域（shop / resilience / observability）× 3 目标 × (L1+L2+L3) +
3 条 L4 = 30 条评测 query；每域另有 2 条负例（unanswerable，暂不参与通过率）。

问法稳健性（同一 gold 多问法，可选套件）：

```powershell
python -m backend.evaluation.synthetic.paraphrase --full   # 重新生成 54 条变体（需 QUERY_*）
python -m backend.evaluation.run --real --suite paraphrase --runs 3
python -m backend.evaluation.synthetic.robustness          # 按 gold 聚合 md/json
python -m backend.evaluation.synthetic.export_results      # xlsx（含"问法稳健性"sheet）
```

变体数据集固定于 `backend/evaluation/synthetic/data/paraphrase_variants.json`
（18 组 = 9 gold × L2/L3，每组 3 变体），保证 `--suite paraphrase` 可复现，
不需要每次评测都调 LLM 重新扩写。

## 3. 结果（真实 BGE-M3 + bge-reranker-v2-m3，runs=3）

| mode | MRR | nDCG@5 | Recall@5 | MAP | rerank 负优化任务数 |
|---|---|---|---|---|---|
| baseline | 0.8167 | 0.8709 | 1.0000 | 0.8250 | 6 |
| rewrite-recall | 0.8222 | 0.8750 | 1.0000 | 0.8306 | 7 |
| adaptive（触发 8/30） | 0.8167 | 0.8709 | 1.0000 | 0.8250 | 8 |

rerank 正/零/负优化分布（baseline，按 nDCG gain）：
正优化 13 条（平均 MRR +0.49，典型：gold 从融合序第 2-3 被拉回第 1）、
零变化 11 条、负优化 6 条（平均 MRR -0.50，gold 从第 1 被挤到第 2）。
正负幅度接近对称，平均后净收益 ≈ 0——rerank 是"修正一半、破坏 1/5"的双刃剑。

README 相关口径敏感性（同一 rerank 结果，改变 README 的 relevance gain）：

| README 口径 | 含义 | rerank 负优化任务数 |
|---|---|---|
| gain=0（二值） | README 完全不算相关 | 6 |
| gain=0.25（弱相关导览） | 能指路、给不出代码 | 6（损失收窄：如 evaluate_alert_L2 的 nDCG gain 从 -0.369 收窄到 -0.239） |
| gain=1.0（完全相关） | README 与实现文件同等相关 | 0 |

结论：rerank"负优化"不是把无关文档排上来，而是**把弱相关入口（README）排在强相关实现文件之上**——在"用户要拿代码实现"的意图下仍是次优排序；只有把入口文档与实现文件完全等价才会被洗白，而那会丢掉"要的是代码"这一任务定义。

分档（MRR / nDCG@5 / Recall@5 / MAP）：

- L1 精确名：baseline 与各档均 1.000 / 1.000 / 1.000 / 1.000；
- L2 语义：0.667 / 0.754 / 1.000 / 0.667（三档相同）；
- L3 口语：baseline 0.889 / 0.918；rewrite-recall 0.907 / 0.932；adaptive 与
  baseline 相同；
- L4 链路（双 gold）：0.500 / 0.693 / 1.000 / 0.583（三档相同）。

注：三档为同一批 runs=3（分级相关口径）连续执行，可直接比较；跨批次复跑
存在 ±0.01~0.02 的 rerank 服务波动，个别任务增益会在批次间翻转
（如 observability L4 出现过 -0.23 与 +0.08），单条任务结论需多批次确认。

## 4. 结论（诚实口径，不夸大）

1. **Recall@5 全部 1.0**：该合成集在 top-5 召回上没有区分度，区分度集中在
   "排序质量"（MRR/nDCG/MAP）——这也再次说明为什么只用 hit@k 会被指标欺骗；
2. **rerank 负优化真实存在，但二值口径放大了它**：baseline 有 6 条（20%）
   在 rerank 后 gold 从第 1 掉到第 2，集中在 5 条 L2 自然问句 + 1 条 L4 链路。
   逐条核验 ranked 明细：6 条负优化里 rerank 后 `README.md`（聚合导览文档，
   覆盖全部文件功能关键词）都被顶到第 1。分级相关验证显示：README 作为
   弱相关入口（gain=0.25）时负优化仍是这 6 条（损失收窄），只有把 README
   与实现文件完全等价（gain=1.0）才归零——所以这不是"判分太严的假象"，
   而是 rerank 把"可指路的入口"排在"能拿代码的实现"之上；对"定位实现"
   类 query，这仍是次优排序，但严重度比二值口径低。改进方向不变：
   总览/导览类文档降权，或对"找实现"类 query 过滤 README 类命中；
3. **Query Rewriting 收益很小（本套件）**：rewrite-recall 相对 baseline
   MRR +0.006 / nDCG@5 +0.004；adaptive 以 27% 触发率复现 baseline，无净
   收益。与真实语料（Recall@5 +3.9pct、adaptive 42% 触发）结论不同——说明
   改写的价值取决于"query 与代码语言鸿沟"有多大，合成 query 相对规范，
   鸿沟小，改写帮不上忙。这是两种评测集互相印证的好例子；
4. **稳定性**：除 rewrite 档少数任务 no_rerank 出现跨 run 波动（改写 LLM
   输出不稳定，std≈0.05~0.35）外，rerank 后指标 std 全为 0。

## 5. 过程教训（面试可讲）

- **元数据泄漏（gold.json 被索引）**：首跑发现 `gold.json` 排在 top1——
  它含 rel_path/函数名，等于把答案写进了语料。修复为 sidecar 后 L1 从
  0.55 左右回到 1.0。这是"评测集构建防作弊"的真实案例；
- **模板 query 需要人工抽检**：L2 最初用 description 拼接，读起来像说明书；
  评审后改为手写自然问句，并加"不含标识符/不含冒号"的规则单测；
- **抽检必须给真实源码**：只给 query+gold 无法判断歧义；工作单附完整源码
  （含同文件干扰函数），抽检 6/30（20%），seed=0 可复现。
- **"负优化"要下钻到 ranked 明细**：只看 gain<0 会误以为 rerank 全部打低分；
  逐条看发现根因是 README 类聚合文档抢占 top1，为改进提供具体证据，
   而不是停留在"模型不稳定"的笼统归因。

## 6. 局限

- 合成仓库由模板生成、规模小（每个语料 3 个文件 + 公共噪声），代码风格与
  真实工程分布不同；结论不能外推到真实仓库；
- query 是模板+手写素材，不是真实用户语言分布（负例也未接入判分）；
- runs=3 的统计能力有限；rerank 跨次波动需更多 runs 确认。

## 7. Answer-level 验证：README-first 是否影响最终答案

检索层发现 rerank 把 README 提到第 1 后，又做了答案层验证（6 条 L2/L4
负优化任务 × 三条件：rerank top5 / RRF top5 / readme-only，真实 LLM 单轮
作答，未开工具循环；完整 18 条答案与人工复核见
`.eval_runs/answer_experiment.md`）：

| 条件 | 人工复核 |
|---|---|
| rerank | 6/6 通过：正确定位实现文件并给出行为细节 |
| rrf | 6/6 通过：同上 |
| readme_only | 6 条均给出正确文件定位；A3 因"需要实现细节才能算完整"标部分；A15 出现一次"超过阈值才告警"的先验推断（非 README 直接支持，与真实实现一致） |

结论：

1. **README-first 不传导为答案层损失**——README 在第 1、实现文件在第 2 时，
   LLM 仍正确定位并解释实现，rerank 与 rrf 端到端无差异；
2. **README 是"弱相关导览"：能定位、不能给实现细节**——readme-only 全部
   指向正确文件，但细节依赖 README 原文，不足时会承认或做先验补全；
3. **检索层排序指标与端到端质量要分开报告**：二值 nDCG 把 README-first
   判为损失，答案层并不损失；分级相关（README=0.25）+ answer-level 双口径
   才能完整描述这个现象；
4. 若产品目标是"答案质量"，README-first 不是当前必须修的问题；若要修，
   目的应是控制"只捞到导览时的先验补全风险"（A15 类），而不是修正排序本身。

## 8. 问法稳健性：同一 gold 用 LLM 扩写问法变体

动机：30 条基线里每个 gold 只有一种问法，回答不了"换种说法是不是就找不
到了"。paraphrase.py 用 QUERY 小模型（Qwen3-8B，disable_thinking）把每个
gold 的 L2/L3 各扩 3 条变体，逐条过滤函数名/文件名/高相似度，产出固定数据
集（18 组 × 3 = 54 条），接入 `--suite paraphrase` 跑真实检索，robustness.py
按 gold/tier 聚合原问法与变体。数据与报告：

- 变体数据集：`backend/evaluation/synthetic/data/paraphrase_variants.json`
- 聚合报告：`.eval_runs/paraphrase_robustness.md` / `.json`
- xlsx：`.eval_runs/EVAL_SYNTHETIC_RESULTS.xlsx`（"问法稳健性"sheet）

结果（runs=3，真实 BGE-M3 + rerank，README=弱相关口径）：

| 口径 | 原问法 hit@1 | 变体 hit@1（均值） | 原 MRR | 变体 MRR | 稳定组（3 变体全中 hit@1） |
|---|---|---|---|---|---|
| L2 | 0.333 | 0.778 | 0.667 | 0.883 | 5/9 |
| L3 | 0.778 | 0.630 | 0.889 | 0.790 | 2/9 |
| 总体 | 0.556 | 0.704 | 0.778 | 0.836 | 7/18 |

逐条明细：54 条变体 recall@5 全部 1.0；rerank 下 hit@1<1 共 16 条，其中
8 条 no_rerank（RRF 融合序）hit@1=1.0——即 rerank 把正确实现文件从第 1
挤到第 2，README 顶到第 1，与基线 6 条负优化同源，只是变体把这类措辞敏感
case 暴露得更多。整体 no_rerank MRR 0.904 > rerank MRR 0.836。

结论（诚实口径）：

1. **问法变体暴露的是排序层问题，不是召回层问题**：换说法永远能召回
   （recall@5=1.0），但"第 1 名是不是 gold"对措辞敏感；
2. **rerank 的措辞敏感性比想象中大**：RRF 融合序在变体里 hit@1 0.815、
   MRR 0.904，rerank 反而略降——交叉编码对"实现代码在哪"这类语义重叠度高
   的 query，容易被总览性文档抢占 top1；
3. **L2 vs L3 方向相反是数据驱动发现**：L2 变体（带"代码位于哪个文件"式
   落点）比原问法更稳；L3 口语化变体更脆（稳定 2/9）。说明 query 表达里
   是否点明"要代码文件"会改变精排行为，可作为后续 query 改写提示的方向；
4. 与 Answer-level 验证一致：hit@1 变差不必然传导为答案质量损失，排序指标
   与端到端必须分开报告；若要优化，优先给"总览/导览类文档"降权或按意图
   过滤 README 类命中。

## 9. 面试口径一句话

> 自建合成评测 pipeline：gold 由构造器注入并隔离在语料外（防止元数据泄漏），
> 30 条 L1-L4 分档用例 + 20% 人工抽检；真实模型 runs=3 显示 top-5 召回全中
> 但 rerank 在 20% 任务上负优化、改写收益 <1pct——用可控语料量化了"检索
> 排序质量"与"改写适用边界"；又用 LLM 扩写 54 条问法变体做问法稳健性，
> 证明召回对换说法不敏感、rerank 排名对措辞敏感（15% 变体被 README 顶下
> top1），与真实语料评测互为印证。
