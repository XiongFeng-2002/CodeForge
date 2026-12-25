"""Embedding 抽象层：入库批量向量化与查询向量化。"""

from backend.knowledge.embedding.base import EmbeddingProvider
from backend.knowledge.embedding.factory import create_embedding_provider
from backend.knowledge.embedding.mock import MockEmbeddingProvider
from backend.knowledge.embedding.openai_compatible import OpenAICompatibleEmbedding

__all__ = [
    "EmbeddingProvider",
    "MockEmbeddingProvider",
    "OpenAICompatibleEmbedding",
    "create_embedding_provider",
]
