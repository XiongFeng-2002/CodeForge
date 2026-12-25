"""Embedding 工厂：mock（测试/无网）与 OpenAI-compatible 系（真实托管推理）。"""

from __future__ import annotations

from backend.config import RAGSettings, get_settings
from backend.knowledge.embedding.base import EmbeddingProvider
from backend.knowledge.embedding.mock import MockEmbeddingProvider
from backend.knowledge.embedding.openai_compatible import OpenAICompatibleEmbedding

OPENAI_COMPATIBLE_PROVIDERS = {
    "openai",
    "openai-compatible",
    "custom",
    "siliconflow",
    "modelscope",
    "dashscope",
    "vllm",
    "local",
}


def create_embedding_provider(settings: RAGSettings | None = None) -> EmbeddingProvider:
    settings = settings or get_settings().rag
    provider = settings.provider.lower()

    if provider == "mock":
        return MockEmbeddingProvider()

    if provider in OPENAI_COMPATIBLE_PROVIDERS:
        return OpenAICompatibleEmbedding(
            base_url=settings.base_url or "",
            api_key=settings.api_key or "",
            model=settings.embedding_model,
            timeout=settings.timeout,
        )

    raise ValueError(f"不支持的 embedding provider: {settings.provider}")


__all__ = ["OPENAI_COMPATIBLE_PROVIDERS", "create_embedding_provider"]
