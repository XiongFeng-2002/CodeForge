"""OpenAI-compatible embedding provider（硅基流动 / ModelScope / vLLM 等）。

复用 openai SDK 的 /v1/embeddings 端点；供应商差异只体现在 base_url / model，
因此不需要为每家厂商各写一个客户端。
"""

from __future__ import annotations

import httpx

from backend.knowledge.embedding.base import EmbeddingProvider


class OpenAICompatibleEmbedding(EmbeddingProvider):
    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout: int = 60,
        batch_size: int = 32,
        http_client: httpx.Client | None = None,
    ) -> None:
        missing = [
            name
            for name, value in {
                "RAG_BASE_URL": base_url,
                "RAG_API_KEY": api_key,
                "RAG_EMBEDDING_MODEL": model,
            }.items()
            if not value
        ]
        if missing:
            raise ValueError(f"Embedding 配置不完整，缺少: {', '.join(missing)}（请在 .env 中配置）")

        self.model = model
        self.batch_size = batch_size

        from openai import OpenAI

        self._client = OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            http_client=http_client,
        )

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start : start + self.batch_size]
            response = self._client.embeddings.create(model=self.model, input=batch)
            ordered = sorted(response.data, key=lambda item: item.index)
            vectors.extend(item.embedding for item in ordered)
        if self.dim is None:
            self.dim = len(vectors[0])
        return vectors


__all__ = ["OpenAICompatibleEmbedding"]
