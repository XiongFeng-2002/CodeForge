"""Reranker 工厂：reranker_enabled=false 时返回 None，链路降级为融合分排序。"""

from __future__ import annotations

from backend.config import RAGSettings, get_settings
from backend.knowledge.retrieval.rerank.api import SiliconFlowReranker
from backend.knowledge.retrieval.rerank.base import Reranker
from backend.knowledge.retrieval.rerank.mock import MockReranker


def create_reranker(settings: RAGSettings | None = None) -> Reranker | None:
    settings = settings or get_settings().rag
    if not settings.reranker_enabled:
        return None

    provider = settings.provider.lower()
    if provider == "mock":
        return MockReranker()
    if provider == "siliconflow":
        return SiliconFlowReranker(
            api_key=settings.api_key or "",
            base_url=settings.base_url or "https://api.siliconflow.cn/v1",
            model=settings.reranker_model,
            timeout=settings.timeout,
        )

    raise ValueError(f"不支持的 rerank provider（当前仅支持 siliconflow）: {settings.provider}")


__all__ = ["create_reranker"]
