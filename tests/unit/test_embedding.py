"""Embedding 抽象：Mock 确定性、OpenAI-compatible 客户端解析/分批与工厂路由。"""

from __future__ import annotations

import json

import httpx
import pytest

from backend.config import RAGSettings
from backend.knowledge.embedding import (
    MockEmbeddingProvider,
    OpenAICompatibleEmbedding,
    create_embedding_provider,
)


def test_mock_embedding_is_deterministic_and_dimensioned() -> None:
    provider = MockEmbeddingProvider(dim=8)
    first = provider.embed_texts(["同一段文本", "另一段文本"])
    second = provider.embed_texts(["同一段文本", "另一段文本"])
    assert first == second
    assert len(first) == 2
    assert all(len(vector) == 8 for vector in first)
    assert first[0] != first[1]
    assert len(provider.embed_query("查询")) == 8


def test_openai_compatible_embedding_batches_and_parses() -> None:
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        calls.append(payload)
        inputs = payload["input"]
        return httpx.Response(
            200,
            json={
                "object": "list",
                "model": payload["model"],
                "data": [
                    {
                        "object": "embedding",
                        "index": index,
                        # 向量只依赖文本长度，规避每批 index 从 0 重置带来的歧义
                        "embedding": [float(len(text)), 0.0, 0.0, 0.0],
                    }
                    for index, text in enumerate(inputs)
                ],
            },
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleEmbedding(
        base_url="https://api.siliconflow.cn/v1",
        api_key="k",
        model="BAAI/bge-m3",
        batch_size=2,
        http_client=http_client,
    )

    vectors = provider.embed_texts(["a", "bb", "ccc"])

    assert len(calls) == 2
    assert calls[0]["input"] == ["a", "bb"]
    assert calls[1]["input"] == ["ccc"]
    assert calls[0]["model"] == "BAAI/bge-m3"
    assert vectors == [[1.0, 0.0, 0.0, 0.0], [2.0, 0.0, 0.0, 0.0], [3.0, 0.0, 0.0, 0.0]]
    assert provider.dim == 4


def test_embedding_factory_defaults_to_mock() -> None:
    provider = create_embedding_provider(RAGSettings(provider="mock"))
    assert isinstance(provider, MockEmbeddingProvider)


def test_embedding_factory_rejects_unknown_provider() -> None:
    with pytest.raises(ValueError, match="不支持的 embedding provider"):
        create_embedding_provider(RAGSettings(provider="unknown-vendor"))


def test_embedding_factory_requires_credentials_for_real_provider() -> None:
    with pytest.raises(ValueError, match="Embedding 配置不完整"):
        create_embedding_provider(
            RAGSettings(provider="siliconflow", api_key="", base_url="", embedding_model="")
        )


def test_embedding_factory_routes_openai_compatible_with_credentials() -> None:
    provider = create_embedding_provider(
        RAGSettings(
            provider="siliconflow",
            api_key="k",
            base_url="https://api.siliconflow.cn/v1",
            embedding_model="BAAI/bge-m3",
        )
    )
    assert isinstance(provider, OpenAICompatibleEmbedding)
