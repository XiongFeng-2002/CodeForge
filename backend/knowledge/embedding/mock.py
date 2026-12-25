"""确定性 Mock Embedding：无网环境跑通入库与检索，向量可复现。"""

from __future__ import annotations

import hashlib

from backend.knowledge.embedding.base import EmbeddingProvider


class MockEmbeddingProvider(EmbeddingProvider):
    def __init__(self, dim: int = 1024, model: str = "mock-bge-m3") -> None:
        self.dim = dim
        self.model = model

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return [[self._coord(text, index) for index in range(self.dim)] for text in texts]

    def _coord(self, text: str, index: int) -> float:
        digest = hashlib.sha256(f"{index}:{text}".encode()).digest()
        return int.from_bytes(digest[:8], "big") / 2**64


__all__ = ["MockEmbeddingProvider"]
