"""混合召回融合：稠密 + 关键词按 RRF 合并，保留各通道得分供证据展示。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class HybridHit:
    chunk_id: str
    rel_path: str
    start_line: int
    end_line: int
    text: str
    score: float
    dense_score: float | None = None
    keyword_score: float | None = None


def merge_hybrid(
    dense: list[tuple[str, float]],
    keyword: list[tuple[str, float]],
    records: dict[str, dict],
    k: int = 60,
) -> list[HybridHit]:
    """RRF 融合：dense 与 keyword 各自按召回序取分，再按 chunk 汇总排序。"""
    fused: dict[str, dict] = {}
    for channel, hits in (("dense", dense), ("keyword", keyword)):
        for rank, (chunk_id, score) in enumerate(hits):
            entry = fused.setdefault(
                chunk_id,
                {"rrf": 0.0, "dense_score": None, "keyword_score": None},
            )
            entry["rrf"] += 1.0 / (k + rank + 1)
            if channel == "dense":
                entry["dense_score"] = round(score, 6)
            else:
                entry["keyword_score"] = round(score, 6)

    ordered = sorted(fused.items(), key=lambda item: item[1]["rrf"], reverse=True)
    hits: list[HybridHit] = []
    for chunk_id, entry in ordered:
        record = records.get(chunk_id)
        if record is None:
            continue
        hits.append(
            HybridHit(
                chunk_id=chunk_id,
                rel_path=record["rel_path"],
                start_line=record["start_line"],
                end_line=record["end_line"],
                text=record["text"],
                score=round(entry["rrf"], 6),
                dense_score=entry["dense_score"],
                keyword_score=entry["keyword_score"],
            )
        )
    return hits


__all__ = ["HybridHit", "merge_hybrid"]
