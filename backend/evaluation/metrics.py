"""轻量计数 Provider：包装真实/模拟模型，统计调用量与成本代理指标。"""

from __future__ import annotations

from collections.abc import Iterator

from backend.llm.base import ChatMessage


class CountingEmbedding:
    """包装 EmbeddingProvider：记录批量调用次数与嵌入文本数。"""

    def __init__(self, inner) -> None:
        self._inner = inner
        self.embed_calls = 0
        self.embedded_texts = 0
        self.query_calls = 0

    @property
    def dim(self) -> int | None:
        return getattr(self._inner, "dim", None)

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        self.embed_calls += 1
        self.embedded_texts += len(texts)
        return self._inner.embed_texts(texts)

    def embed_query(self, query: str) -> list[float]:
        self.query_calls += 1
        return self._inner.embed_query(query)


class CountingLLM:
    """包装 LLMProvider：记录 generate 调用次数与输出字符数（token 代理）。"""

    def __init__(self, inner) -> None:
        self._inner = inner
        self.generate_calls = 0
        self.characters = 0

    def generate(self, messages: list[ChatMessage]) -> str:
        text = self._inner.generate(messages)
        self.generate_calls += 1
        self.characters += len(text)
        return text

    def stream(self, messages: list[ChatMessage]) -> Iterator[str]:
        collected: list[str] = []
        for chunk in self._inner.stream(messages):
            collected.append(chunk)
            yield chunk
        self.generate_calls += 1
        self.characters += sum(len(chunk) for chunk in collected)


__all__ = ["CountingEmbedding", "CountingLLM"]
