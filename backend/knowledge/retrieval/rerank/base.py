"""重排抽象：混合召回结果用 Reranker 精排，可选的第二阶段排序。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class RerankHit:
    """重排结果：候选在原始列表中的 index、相关性得分与原文。"""

    index: int
    score: float
    text: str


class Reranker(ABC):
    @abstractmethod
    def rerank(
        self,
        query: str,
        documents: list[str],
        top_n: int | None = None,
    ) -> list[RerankHit]:
        """按 query 相关性精排；返回按 score 降序的结果，top_n=None 表示全量返回。"""


__all__ = ["RerankHit", "Reranker"]
