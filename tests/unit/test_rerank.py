"""Rerank 抽象：Mock 排序、硅基流动 API 客户端（分批/合并/鉴权）与工厂开关。"""

from __future__ import annotations

import json

import httpx
import pytest

from backend.config import RAGSettings
from backend.knowledge.retrieval.rerank import (
    MockReranker,
    SiliconFlowReranker,
    create_reranker,
)


def test_mock_reranker_ranks_by_token_hits() -> None:
    reranker = MockReranker()
    documents = ["send http request", "connect to database", "http timeout retry"]
    hits = reranker.rerank("http retry", documents, top_n=2)
    assert [hit.index for hit in hits] == [2, 0]
    assert hits[0].score == 2
    assert hits[1].score == 1


def test_siliconflow_reranker_batches_and_merges_by_original_index() -> None:
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer k"
        payload = json.loads(request.content)
        calls.append(payload)
        documents = payload["documents"]
        return httpx.Response(
            200,
            json={
                "id": "rerank-test",
                "results": [
                    {"index": index, "relevance_score": len(doc) / 100.0, "text": doc}
                    for index, doc in enumerate(documents)
                ],
            },
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    reranker = SiliconFlowReranker(
        api_key="k",
        model="BAAI/bge-reranker-v2-m3",
        batch_size=10,
        client=http_client,
    )
    documents = [f"d{index:02d}" + "x" * (index + 1) for index in range(25)]

    hits = reranker.rerank("query", documents, top_n=3)

    assert len(calls) == 3
    assert calls[0]["model"] == "BAAI/bge-reranker-v2-m3"
    assert "top_n" not in calls[0]
    assert calls[1]["documents"][0] == documents[10]
    assert calls[2]["documents"][-1] == documents[24]
    expected = sorted(range(25), key=lambda index: len(documents[index]), reverse=True)[:3]
    assert [hit.index for hit in hits] == expected
    assert all(hit.text == documents[hit.index] for hit in hits)


def test_siliconflow_reranker_empty_documents_returns_early() -> None:
    reranker = SiliconFlowReranker(api_key="k", client=httpx.Client())
    assert reranker.rerank("query", []) == []


def test_rerank_factory_disabled_returns_none() -> None:
    assert create_reranker(RAGSettings(provider="mock", reranker_enabled=False)) is None


def test_rerank_factory_mock_when_enabled() -> None:
    reranker = create_reranker(RAGSettings(provider="mock", reranker_enabled=True))
    assert isinstance(reranker, MockReranker)


def test_rerank_factory_requires_api_key_for_siliconflow() -> None:
    with pytest.raises(ValueError, match="Rerank 配置不完整"):
        create_reranker(RAGSettings(provider="siliconflow", reranker_enabled=True, api_key=""))


def test_rerank_factory_returns_siliconflow_with_credentials() -> None:
    reranker = create_reranker(
        RAGSettings(
            provider="siliconflow",
            reranker_enabled=True,
            api_key="k",
            base_url="https://api.siliconflow.cn/v1",
        )
    )
    assert isinstance(reranker, SiliconFlowReranker)


def test_rerank_factory_rejects_unsupported_provider() -> None:
    with pytest.raises(ValueError, match="不支持的 rerank provider"):
        create_reranker(RAGSettings(provider="unknown-vendor", reranker_enabled=True))
