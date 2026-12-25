"""确定性 Mock Reranker：按查询词在文档中的命中数排序，离线可复现。"""

from __future__ import annotations

from backend.knowledge.retrieval.rerank.base import Reranker, RerankHit


class MockReranker(Reranker):
    def __init__(self, model: str = "mock-reranker") -> None:
        self.model = model

    def rerank(
        self,
        query: str,
        documents: list[str],
        top_n: int | None = None,
    ) -> list[RerankHit]:
        tokens = set(query.lower().split())
        scored = [
            RerankHit(
                index=index,
                score=sum(1 for token in tokens if token in doc.lower()),
                text=doc,
            )
            for index, doc in enumerate(documents)
        ]
        scored.sort(key=lambda hit: (-hit.score, hit.index))
        return scored if top_n is None else scored[:top_n]


__all__ = ["MockReranker"]
