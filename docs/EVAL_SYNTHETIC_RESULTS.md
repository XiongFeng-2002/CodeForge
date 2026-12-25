# 合成评测结果表（代码定位，runs=3）

> 口径：3 域 × (3 目标 × L1/L2/L3) + 3 条 L4 = 30 条；真实接口
> （BGE-M3 embedding + bge-reranker-v2-m3 rerank + Qwen3-8B 改写），
> 语料 seed=0 可复现。原始数据：
> `.eval_runs/synthetic_{baseline,rewrite-recall,adaptive}.json` 与 `*_raw.json`。

## 1. 三档汇总（MRR / nDCG@5 / Recall@5 / MAP）

| mode | MRR | nDCG@5 | Recall@5 | MAP | 说明 |
|---|---|---|---|---|---|
| baseline | 0.8167 | 0.8709 | 1.0000 | 0.8250 | 原 query，不调改写 |
| rewrite-recall | 0.8222 | 0.8750 | 1.0000 | 0.8306 | 全量改写只进召回 |
| adaptive | 0.8167 | 0.8709 | 1.0000 | 0.8250 | 低置信才改写，触发 8/30（27%） |

## 2. 分档（MRR / nDCG@5 / Recall@5 / MAP）

| 档 | baseline | rewrite-recall | adaptive |
|---|---|---|---|
| L1 精确名 | 1.000 / 1.000 / 1.000 / 1.000 | 同左 | 同左 |
| L2 语义 | 0.667 / 0.754 / 1.000 / 0.667 | 同左 | 同左 |
| L3 口语 | 0.889 / 0.918 / 1.000 / 0.889 | 0.907 / 0.932 / 1.000 / 0.907 | 0.889 / 0.918 / 1.000 / 0.889 |
| L4 链路 | 0.500 / 0.693 / 1.000 / 0.583 | 同左 | 同左 |

## 3. rerank 效应与 README 相关口径敏感性（baseline）

| 统计 | 数值 |
|---|---|
| 正优化任务（rerank 拉回第 1） | 13/30，平均 MRR +0.49 |
| 零变化 | 11/30 |
| 负优化任务（gold 第 1 → 第 2） | 6/30，平均 MRR −0.50 |
| README gain=0（二值）负优化数 | 6 |
| README gain=0.25（弱相关导览）负优化数 | 6（单条损失收窄） |
| README gain=1.0（完全相关）负优化数 | 0 |

结论：rerank 把"可指路的 README 入口"排在"能拿代码的实现文件"之上；
弱相关口径下仍是次优排序，完全等价口径才会消失。

## 4. 负优化任务明细（baseline，gold 实现文件被 README 压到第 2）

| 任务 | gold（强相关） | no_rerank top | rerank top | 二值 nDCG gain | 弱相关 gain |
|---|---|---|---|---|---|
| syn_shop_apply_discount_L2 | shop/pricing.py | pricing.py, README… | README, pricing.py… | −0.3691 | −0.2391 |
| syn_resilience_run_with_retry_L2 | resilience/retry.py | retry.py, README… | README, retry.py… | −0.3691 | −0.2391 |
| syn_resilience_circuit_allows_L2 | resilience/circuit.py | circuit.py, README… | README, circuit.py… | −0.3691 | −0.2391 |
| syn_resilience_compute_backoff_L2 | resilience/backoff.py | backoff.py, README… | README, backoff.py… | −0.3691 | −0.2391 |
| syn_observability_evaluate_alert_L2 | observability/alerts.py | alerts.py, README… | README, alerts.py… | −0.3691 | −0.2391 |
| syn_observability_L4_chain | alerts.py + metrics.py | alerts.py, README, metrics.py | README, alerts.py, metrics.py | −0.2263 | −0.1576 |

## 5. adaptive 触发任务（8/30，触发率 27%）

observability：increment_counter_L2、increment_counter_L3
resilience：circuit_allows_L3、compute_backoff_L3、run_with_retry_L1、run_with_retry_L3
shop：create_order_L3、pay_order_L1

## 6. 复现命令

```powershell
python -m backend.evaluation.run --real --suite synthetic --runs 3 --query-mode baseline
python -m backend.evaluation.run --real --suite synthetic --runs 3 --query-mode rewrite-recall
python -m backend.evaluation.run --real --suite synthetic --runs 3 --query-mode adaptive
python -m backend.evaluation.synthetic.summary
```

说明：本表三档为同一批（分级相关口径）连续 runs=3，可直接横向比较。
跨批次复跑时 rerank 服务存在 ±0.01~0.02 的整体波动，个别任务（如
observability L4）的 rerank 增益在不同批次出现过 -0.23 与 +0.08 翻转——
单条任务的"负优化"结论需要 runs 聚合与多批次确认，表 4 的 6 条负优化以
baseline 本批为准。

## 7. 语料位置说明

合成仓库的"定义"在 `backend/evaluation/synthetic/corpus.py`（模板 spec，3 域
11 个 .py + README，均可执行的真实 Python）；运行时由生成器写入系统临时目录
（runner 的 TemporaryDirectory），索引也在临时目录中完成，评测结束即删除；
落盘持久化的是结果 JSON（`.eval_runs/`）与本表。人工抽检工作单
（含 6 条 query + gold + 完整源码）见 `.eval_runs/synthetic_review_worklist.md`。

## 8. 问法稳健性（54 条 LLM 变体，runs=3）

| 口径 | 原问法 hit@1 | 变体 hit@1 | 原 MRR | 变体 MRR | 稳定组 |
|---|---|---|---|---|---|
| L2 | 0.333 | 0.778 | 0.667 | 0.883 | 5/9 |
| L3 | 0.778 | 0.630 | 0.889 | 0.790 | 2/9 |
| 总体 | 0.556 | 0.704 | 0.778 | 0.836 | 7/18 |

逐条明细：54 条 recall@5 全 1.0；rerank hit@1<1 共 16 条，其中 8 条
no_rerank 命中 top1（RRF 正确、rerank 把 README 顶上来）；no_rerank MRR
0.904 > rerank 0.836。问法变体把 rerank 的措辞敏感暴露得比 30 条基线更多，
排序层问题与答案层分离的结论不变（见 docs/EVAL_SYNTHETIC.md §8）。

```powershell
python -m backend.evaluation.synthetic.paraphrase --full
python -m backend.evaluation.run --real --suite paraphrase --runs 3
python -m backend.evaluation.synthetic.robustness
python -m backend.evaluation.synthetic.export_results
```

变体数据集固定在 `backend/evaluation/synthetic/data/paraphrase_variants.json`；
逐 gold/tier 分布见 `.eval_runs/paraphrase_robustness.md` 与 xlsx 同名 sheet。
