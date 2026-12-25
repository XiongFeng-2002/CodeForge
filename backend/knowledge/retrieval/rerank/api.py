"""硅基流动 rerank 薄适配器：POST /v1/rerank。

rerank 端点不兼容 OpenAI Chat/Embedding 协议，用 httpx 直接调用；
供应商差异被 Reranker 接口屏蔽，检索链路不感知具体实现。
"""

from __future__ import annotations

import httpx

from backend.knowledge.retrieval.rerank.base import Reranker, RerankHit


class SiliconFlowReranker(Reranker):
    """BAAI/bge-reranker-v2-m3 托管推理。

    候选集分批调用（单请求有文档数上限），按原始 index 合并后做全局 top_n 截断，
    避免每批各自截断导致跨批漏掉更优候选。
    """

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.siliconflow.cn/v1",
        model: str = "BAAI/bge-reranker-v2-m3",
        timeout: int = 60,
        batch_size: int = 20,
        client: httpx.Client | None = None,
    ) -> None:
        missing = [
            name
            for name, value in {"RAG_API_KEY": api_key, "RAG_RERANKER_MODEL": model}.items()
            if not value
        ]
        if missing:
            raise ValueError(f"Rerank 配置不完整，缺少: {', '.join(missing)}（请在 .env 中配置）")

        self.model = model
        self.batch_size = batch_size
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._rerank_url = f"{base_url.rstrip('/')}/rerank"
        self._client = client or httpx.Client(
            timeout=timeout,
        )

    def rerank(
        self,
        query: str,
        documents: list[str],
        top_n: int | None = None,
    ) -> list[RerankHit]:
        if not documents:
            return []

        hits: list[RerankHit] = []
        for start in range(0, len(documents), self.batch_size):
            batch = documents[start : start + self.batch_size]
            payload = {"model": self.model, "query": query, "documents": batch}
            response = self._client.post(self._rerank_url, json=payload, headers=self._headers)
            response.raise_for_status()
            for item in response.json()["results"]:
                local = item["index"]
                hits.append(
                    RerankHit(
                        index=start + local,
                        score=float(item["relevance_score"]),
                        text=batch[local],
                    )
                )

        hits.sort(key=lambda hit: hit.score, reverse=True)
        return hits if top_n is None else hits[:top_n]


__all__ = ["SiliconFlowReranker"]
