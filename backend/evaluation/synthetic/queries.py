"""合成 query 生成器：基于 gold 目标构造难度分档问题。

分层口径：
- L1 精确：问题里带函数名/标识符（测"给名字能不能找到"）；
- L2 语义：用功能描述提问，不含标识符（测语义检索）；
- L3 口语：大白话问法（测模糊/口语化场景，词面与代码语言鸿沟最大）；
- L4 链路：一个需求跨两个文件/函数（双 gold，测多证据召回与排序）；
- NEG：仓库外能力的问题（防幻觉用，不参与 Recall 判分）。

gold 关联在生成时确定（gold_ids 指向 GoldTarget.id），与 LLM 无关；
可选人工抽检由 sample_for_review 给出确定性清单（阶段 4）。
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from backend.evaluation.synthetic.corpus import (
    _DOMAIN_SPECS,
    GoldTarget,
    _Function,
)
from backend.evaluation.tasks import EvalTask, TaskCategory


@dataclass(frozen=True)
class SyntheticQuery:
    """一条合成评测问题（含 tier 与 gold 关联）。"""

    id: str
    tier: str  # L1 | L2 | L3 | L4 | NEG
    message: str
    gold_ids: tuple[str, ...] = ()
    unanswerable: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "tier": self.tier,
            "message": self.message,
            "gold_ids": list(self.gold_ids),
            "unanswerable": self.unanswerable,
        }


# L4 链路配置：每个域 1 条跨文件问题（gold = 两个目标函数）
_L4_CONFIG: dict[str, tuple[str, tuple[str, ...]]] = {
    "shop": (
        (
            "从用户下单到支付成功，中间要创建订单并发起支付，"
            "这两段逻辑分别在仓库的哪些文件里？"
        ),
        ("create_order", "pay_order"),
    ),
    "resilience": (
        (
            "请求失败后要自动重试，而且重试间隔要越等越久、不能无限拉长，"
            "涉及重试执行与间隔计算两个环节，分别在哪些文件？"
        ),
        ("run_with_retry", "compute_backoff"),
    ),
    "observability": (
        (
            "同一个监控场景既要把事件次数累加起来，又要在数值超阈值时分级告警，"
            "计数与告警两块逻辑分别在哪些文件？"
        ),
        ("increment_counter", "evaluate_alert"),
    ),
}

# 负例：仓库外能力（unanswerable），每域 2 条
_NEGATIVE_QUERIES: dict[str, tuple[str, ...]] = {
    "shop": (
        "仓库支持汇率转换和跨国结算吗？",
        "有没有优惠券裂变分享功能？",
    ),
    "resilience": (
        "仓库里有没有消息队列的生产消费封装？",
        "有没有服务限流（每秒最多放行 N 个请求）的实现？",
    ),
    "observability": (
        "仓库里有链路追踪、trace_id 透传的实现吗？",
        "有没有慢 SQL 采集与统计功能？",
    ),
}


def _target_function(spec_name: str, gold: GoldTarget) -> _Function:
    """按 gold 反查语料 spec 中的函数素材（description/colloquial）。"""
    for file_spec in _DOMAIN_SPECS[spec_name]:
        for fn in file_spec.functions:
            if fn.target and fn.name == gold.function:
                return fn
    raise KeyError(
        f"语料 {spec_name} 中找不到目标函数 {gold.function}（gold={gold.id}）"
    )


def generate_queries(
    spec_name: str,
    targets: list[GoldTarget],
    *,
    include_l4: bool = True,
    include_negatives: bool = True,
) -> list[SyntheticQuery]:
    """按 gold 目标生成 L1-L3（每目标各一条）+ 可选 L4/NEG。确定性输出。"""
    queries: list[SyntheticQuery] = []
    for gold in targets:
        fn = _target_function(spec_name, gold)
        assert gold.id == f"syn_{spec_name}_{gold.function}"
        queries.extend(
            [
                SyntheticQuery(
                    id=f"syn_{spec_name}_{gold.function}_L1",
                    tier="L1",
                    message=(
                        f"仓库里叫 {gold.function} 的函数是做什么的？"
                        "它定义在哪个文件？"
                    ),
                    gold_ids=(gold.id,),
                ),
                SyntheticQuery(
                    id=f"syn_{spec_name}_{gold.function}_L2",
                    tier="L2",
                    message=f"{fn.l2 or gold.description} 的实现逻辑在哪个文件？",
                    gold_ids=(gold.id,),
                ),
                SyntheticQuery(
                    id=f"syn_{spec_name}_{gold.function}_L3",
                    tier="L3",
                    message=f"{fn.colloquial or fn.doc}，这类逻辑在仓库哪里？",
                    gold_ids=(gold.id,),
                ),
            ]
        )
    if include_l4 and spec_name in _L4_CONFIG:
        message, function_names = _L4_CONFIG[spec_name]
        gold_ids = tuple(
            f"syn_{spec_name}_{name}"
            for name in function_names
            if f"syn_{spec_name}_{name}" in {target.id for target in targets}
        )
        if len(gold_ids) == len(function_names):
            queries.append(
                SyntheticQuery(
                    id=f"syn_{spec_name}_L4_chain",
                    tier="L4",
                    message=message,
                    gold_ids=gold_ids,
                )
            )
    if include_negatives:
        for index, message in enumerate(
            _NEGATIVE_QUERIES.get(spec_name, ()), start=1
        ):
            queries.append(
                SyntheticQuery(
                    id=f"syn_{spec_name}_NEG_{index}",
                    tier="NEG",
                    message=message,
                    unanswerable=True,
                )
            )
    return queries


def sample_for_review(
    queries: list[SyntheticQuery],
    count: int,
    *,
    seed: int = 0,
) -> list[SyntheticQuery]:
    """确定性抽样：供人工抽检 query 可答性/gold 正确性（阶段 4）。"""
    size = max(0, min(count, len(queries)))
    if size == 0:
        return []
    return random.Random(seed).sample(queries, size)


def build_synthetic_eval_tasks(
    spec_name: str,
    targets: list[GoldTarget],
    *,
    seed: int = 0,
    include_negatives: bool = False,
) -> list[EvalTask]:
    """把合成 query 转成 runner 可执行的 EvalTask。

    语料名编码为 synthetic:<spec>:<seed>，同一 seed 共享一次索引；
    默认 real_only=True：语义/口语档在 mock 向量下无意义，不进 CI 回归。
    负例默认不进入通过率统计（防幻觉属回答层，另行报告）。
    """
    corpus = f"synthetic:{spec_name}:{seed}"
    target_by_id = {target.id: target for target in targets}
    tasks: list[EvalTask] = []
    for query in generate_queries(
        spec_name,
        targets,
        include_l4=True,
        include_negatives=include_negatives,
    ):
        if query.unanswerable:
            continue
        golds = [target_by_id[gold_id] for gold_id in query.gold_ids]
        rel_paths = sorted({gold.rel_path for gold in golds})
        # README 是语料内的聚合导览：对"功能/实现在哪"类问题可作弱相关入口
        # （gain 0.25，能指路、给不出代码），用于分级 nDCG 检验排序质量
        expected = {"rel_paths": rel_paths}
        if query.tier != "L1":
            expected["weak_rel_paths"] = ["README.md"]
            expected["weak_gain"] = 0.25
        tasks.append(
            EvalTask(
                id=query.id,
                category=TaskCategory.ASSISTANT_RETRIEVAL,
                description=(
                    f"合成 {query.tier} 代码定位：{query.message[:40]}"
                ),
                message=query.message,
                expected=expected,
                corpus=corpus,
                real_only=True,
            )
        )
    return tasks


__all__ = [
    "SyntheticQuery",
    "build_synthetic_eval_tasks",
    "generate_queries",
    "sample_for_review",
]
