# 合成评测集 Pipeline：执行清单

> 目标：为"代码定位/检索能力"构建一套可讲述、可复现、gold 权威的合成评测集，
> 产出 baseline / rewrite / adaptive / tool-loop 的真实对照数据，撑住面试拷打。
> 铁律：gold 由构造器注入（生成语料时确定），判分全规则、无 LLM judge，
> 避免"被测模型自证"。

## 阶段 0：合成语料生成器 + gold 注入

- [x] 0.1 子包骨架 + 单域（shop）生成器：模板化 Python 源码（目标函数 +
     干扰函数 + README），生成时注入 gold（rel_path/function/line/description）
- [x] 0.2 扩展至 2-3 业务域（shop/resilience/observability）+ 公共噪声模块
- [x] 0.3 gold.json 版本化（schema_version）+ 语料 README/清单，人工可核验

验收：pytest——语法可解析、gold 无悬空、行号与 AST 一致、同 seed 幂等；
默认只在临时目录生成，不污染项目树。

## 阶段 1：query 合成器（难度分档）

- [x] 1.1 模板 query：L1 精确 / L2 语义 / L3 口语模糊（规则校验标识符有无）
- [x] 1.2 L4 跨文件链路（双 gold）+ 负例（unanswerable）标记
- [x] 1.3 人工抽检函数（sample_for_review，确定性）；LLM 扩写暂不作主线
- [x] 1.4 合成 EvalTask 列表生成与规模参数（域数/档位，默认 3 域 30 条）

验收：pytest——每档数量与约束正确、gold 关联无悬空、同 seed 可复现。

## 阶段 2：runner / CLI 接入

- [x] 2.1 合成语料共享索引接入现有 runner（corpora synthetic: 桥接）
- [x] 2.2 `--suite synthetic --seed N --query-mode ...` CLI 与输出 JSON
- [x] 2.3 mock 回归隔离：合成任务 real_only + runner/CLI 强制 real

验收：真实 embedding 下 baseline 首跑能产出结构化结果与 ranked 明细。

## 阶段 3：对照实验与结果

- [x] 3.1 baseline / rewrite-recall / adaptive 同 seed 三档 runs≥3
- [x] 3.2 分档指标表（L1-L4）+ 成本（adaptive 触发率 27%）
- [x] 3.3 失败切片归因（rerank 负优化 6 条集中在 L2/L4；L3 为改写收益区）
- [x] 3.4 问法稳健性套件：QUERY 小模型扩写 54 条变体（9 gold × L2/L3 × 3），
      `--suite paraphrase` 真实 runs=3，按 gold 聚合 hit@1/MRR 分布（7/18 稳定）

验收：报告含真实数字与可归因失败切片，数字不靠编。

## 阶段 4：质量与防自证叙事

- [x] 4.1 人工抽检 20% 工作单（query+gold+真实源码）；L2 按评审自然化
- [x] 4.2 docs/EVAL_SYNTHETIC.md：语料/gold/防自证/结果/局限

验收：任何一步都可被面试官追问到实现层。

## 阶段 5：测试与门禁

- [x] 5.1 generator/query/接线单测进默认 pytest
- [x] 5.2 ruff + 全量测试绿

## 阶段 6：文档与简历口径

- [x] 6.1 docs/EVAL_SYNTHETIC.md（设计/术语/命令/真实结果/局限）
- [ ] 6.2 简历 + Interview_QA / Interview_Mock 同步（真实数字已拿到，待落）

## 当前状态

- 进行中：阶段 5 全量测试收尾；阶段 6.2 简历/面试文档口径待同步
  （问法稳健性结论已就绪，含 xlsx "问法稳健性" sheet）
