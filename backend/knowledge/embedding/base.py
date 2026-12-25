"""向量化接口：knowledge 全链路只依赖该抽象，不直接绑具体供应商。

embed_texts：入库阶段批量向量化（chunk → vector），一次调用可传多条；
embed_query：查询阶段单条向量化。
"""

from __future__ import annotations

from abc import ABC, abstractmethod


class EmbeddingProvider(ABC):
    """文本向量化提供方。

    dim 在首次批量调用后由实现填充（Mock 在构造时即已知），调用方据此校验
    向量库维度是否一致。
    """

    dim: int | None = None

    @abstractmethod
    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """批量向量化，返回与输入等长的向量列表。"""

    def embed_query(self, query: str) -> list[float]:
        """单条查询向量化，默认复用批量实现。"""
        return self.embed_texts([query])[0]


__all__ = ["EmbeddingProvider"]
