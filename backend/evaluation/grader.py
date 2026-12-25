"""判分器：纯规则判分（M1），不引入 LLM judge。

检索指标（P1 企业化）：在 hit@k / MRR 之上补 Recall@k、nDCG@k 与 MAP，
用于量化"证据找回多少"与"排序质量损失多少"——金标为文件级二值相关
（gold 文件=1，其余=0）。
"""

from __future__ import annotations

import math


def retrieval_metrics(ranked_rel_paths: list[str], expected: set[str]) -> dict:
    """按 rel_path 排名计算 hit@k / MRR / Recall@k / nDCG@k / MAP。

    - hit@k：top-k 内是否命中任一 gold（0/1）；
    - recall@k：top-k 内找回的 gold 占比（多金标时能反映"找回几个"）；
    - ndcg@k：二值相关下的归一化折损累计收益，惩罚"命中但排得靠后"；
    - map：在返回列表上的平均精度均值（多金标时综合每个 gold 的排位）。
    """
    metrics: dict = {}
    gold_count = len(expected)
    for k in (1, 3, 5):
        metrics[f"hit@{k}"] = int(
            any(rel in expected for rel in ranked_rel_paths[:k])
        )
        topk = ranked_rel_paths[:k]
        hits = sum(1 for rel in topk if rel in expected)
        metrics[f"recall@{k}"] = round(
            hits / gold_count, 6
        ) if gold_count else 0.0
        metrics[f"ndcg@{k}"] = round(_ndcg(topk, expected), 6)
    mrr = 0.0
    for rank, rel in enumerate(ranked_rel_paths, start=1):
        if rel in expected:
            mrr = 1.0 / rank
            break
    metrics["mrr"] = round(mrr, 6)
    metrics["map"] = round(_map(ranked_rel_paths, expected), 6)
    return metrics


def graded_ndcg(
    ranked_rel_paths: list[str],
    strong: set[str],
    weak: set[str] | frozenset[str] = frozenset(),
    weak_gain: float = 0.25,
    k: int = 5,
) -> float:
    """分级相关 nDCG：强相关文件 gain=1，弱相关文档（如 README）gain=weak_gain。

    用于检验"排第 1 的是可用入口文档而不是实现文件"算不算真正的排序损失：
    - README gain=0    ：入口文档不算相关（原口径）；
    - README gain=0.25 ：弱相关导览，能指路但给不出代码；
    - README gain=1    ：入口文档与实现文件同等相关（最宽松口径）。
    """
    if not strong and not weak:
        return 0.0
    topk = ranked_rel_paths[:k]
    gains = [
        1.0 if rel in strong else (weak_gain if rel in weak else 0.0)
        for rel in topk
    ]
    dcg = sum(
        gain / math.log2(rank + 1)
        for rank, gain in enumerate(gains, start=1)
    )
    ideal = [1.0] * len(strong) + [weak_gain] * len(weak)
    idcg = sum(
        gain / math.log2(rank + 1)
        for rank, gain in enumerate(ideal[:k], start=1)
    )
    return dcg / idcg if idcg > 0 else 0.0


def _ndcg(ranked: list[str], expected: set[str]) -> float:
    """二值相关 nDCG：gold 文件 rel=1，非 gold rel=0。"""
    if not expected:
        return 0.0
    dcg = sum(
        1.0 / math.log2(rank + 1)
        for rank, rel in enumerate(ranked, start=1)
        if rel in expected
    )
    ideal = sum(
        1.0 / math.log2(rank + 1)
        for rank in range(1, min(len(ranked), len(expected)) + 1)
    )
    return dcg / ideal if ideal else 0.0


def _map(ranked: list[str], expected: set[str]) -> float:
    """MAP（平均精度）：每个 gold 命中位置的 precision 之和 / gold 数。"""
    if not expected:
        return 0.0
    hits = 0
    precision_sum = 0.0
    for rank, rel in enumerate(ranked, start=1):
        if rel in expected:
            hits += 1
            precision_sum += hits / rank
    return precision_sum / len(expected)


def grade_build(files_found: list[str], verify_passed: bool, expected: dict) -> dict:
    expected_files = expected.get("files", [])
    missing = [name for name in expected_files if name not in files_found]
    passed = verify_passed and not missing
    return {
        "passed": passed,
        "missing_files": missing,
        "verify_passed": verify_passed,
    }


def grade_retrieval(ranked_rel_paths: list[str], expected: dict) -> dict:
    strong = set(expected.get("rel_paths", []))
    weak = set(expected.get("weak_rel_paths", []))
    weak_gain = float(expected.get("weak_gain", 0.25))
    metrics = retrieval_metrics(ranked_rel_paths, strong)
    for k in (1, 3, 5):
        metrics[f"ndcg_graded@{k}"] = round(
            graded_ndcg(ranked_rel_paths, strong, weak, weak_gain, k=k), 6
        )
    return {**metrics, "passed": metrics["hit@5"] > 0}


def _normalize(text: str) -> str:
    """要点判分用规范化：去空白/标点，仅保留字与词。"""
    return "".join(ch for ch in text if ch.isalnum())


def grade_answer_points(answer: str, points: list[str]) -> dict:
    """答案要点命中（mock 下确定性；真实模型标定也可用）。"""
    normalized_answer = _normalize(answer)
    hits = [
        point
        for point in points
        if _normalize(point) and _normalize(point) in normalized_answer
    ]
    return {
        "points_hit": len(hits),
        "points_total": len(points),
        "hit_points": hits,
        "passed": bool(points) and len(hits) == len(points),
    }


__all__ = ["grade_answer_points", "grade_build", "grade_retrieval", "retrieval_metrics"]
