"""记忆语义召回索引（产品级：PG 真相 + 向量加速层）。

- 每条 ACTIVE 记忆写入/更新时同步 embedding 进 Qdrant collection
  （collection 按 owner 隔离：memory_{owner}）；
- SUPERSEDED / DELETED 的记忆从索引移除（真相仍在 PG，索引可重建）；
- 查询：query embedding 语义召回 → MemoryService 与词元结果融合。
"""

from __future__ import annotations

from typing import Any

from backend.knowledge.embedding.base import EmbeddingProvider


def create_memory_indexer(settings) -> MemoryVectorIndex | None:
    """按运行配置构造记忆向量索引；mock/本地非 qdrant 时不启用。"""
    rag = settings.rag
    if rag.provider == "mock" or rag.vector_store != "qdrant" or not rag.qdrant_url:
        return None
    from qdrant_client import QdrantClient

    from backend.knowledge.embedding import create_embedding_provider

    return MemoryVectorIndex(
        embedding=create_embedding_provider(rag),
        qdrant_client=QdrantClient(
            url=rag.qdrant_url,
            api_key=rag.qdrant_api_key,
        ),
    )


class MemoryVectorIndex:
    def __init__(
        self,
        embedding: EmbeddingProvider,
        qdrant_client: Any,
        *,
        vector_size: int | None = None,
    ) -> None:
        self._embedding = embedding
        self._client = qdrant_client
        self._vector_size = vector_size
        self._collections: set[str] = set()

    def _collection(self, owner: str) -> str:
        return f"memory_{owner}"

    def _ensure_collection(self, owner: str, vector_size: int) -> None:
        name = self._collection(owner)
        if name in self._collections:
            return
        from qdrant_client import models as qdrant_models

        try:
            self._client.create_collection(
                collection_name=name,
                vectors_config=qdrant_models.VectorParams(
                    size=vector_size,
                    distance=qdrant_models.Distance.COSINE,
                ),
            )
        except Exception:  # noqa: BLE001, S110 - 已存在等并发场景视为就绪
            pass
        self._collections.add(name)

    def _text(self, entry) -> str:
        return f"{entry.topic or ''} {entry.title} {entry.content}"

    def index(self, entry) -> None:
        """写入/更新记忆向量（按 entry_id 幂等 upsert）。"""
        from qdrant_client import models as qdrant_models

        vectors = self._embedding.embed_texts([self._text(entry)[:1500]])
        vector_size = self._vector_size or len(vectors[0])
        self._ensure_collection(entry.owner, vector_size)
        self._client.upsert(
            collection_name=self._collection(entry.owner),
            points=[
                qdrant_models.PointStruct(
                    id=f"memory_{entry.id}",
                    vector=[float(value) for value in vectors[0]],
                    payload={
                        "entry_id": entry.id,
                        "owner": entry.owner,
                        "kind": entry.kind.value,
                        "topic": entry.topic,
                        "status": entry.status.value,
                    },
                )
            ],
        )

    def remove(self, entry) -> None:
        """按 entry_id 移除向量（SUPERSEDED/DELETED 后调用）。"""
        from qdrant_client import models as qdrant_models

        name = self._collection(entry.owner)
        self._client.delete(
            collection_name=name,
            points_selector=qdrant_models.FilterSelector(
                filter=qdrant_models.Filter(
                    must=[
                        qdrant_models.FieldCondition(
                            key="entry_id",
                            match=qdrant_models.MatchValue(value=entry.id),
                        )
                    ]
                )
            ),
        )

    def search(
        self,
        owner: str,
        query: str,
        limit: int = 10,
        kind: str | None = None,
    ) -> list[tuple[str, float]]:
        """语义召回：返回 [(entry_id, score)]，按相关度降序。"""
        from qdrant_client import models as qdrant_models

        query_vector = self._embedding.embed_query(query)
        must = [
            qdrant_models.FieldCondition(
                key="owner",
                match=qdrant_models.MatchValue(value=owner),
            )
        ]
        if kind is not None:
            must.append(
                qdrant_models.FieldCondition(
                    key="kind",
                    match=qdrant_models.MatchValue(value=kind),
                )
            )
        response = self._client.query_points(
            collection_name=self._collection(owner),
            query=[float(value) for value in query_vector],
            limit=limit,
            with_payload=True,
            query_filter=qdrant_models.Filter(must=must),
        )
        hits: list[tuple[str, float]] = []
        for point in response.points:
            payload = point.payload or {}
            if payload.get("entry_id"):
                hits.append(
                    (str(payload["entry_id"]), round(float(point.score), 6))
                )
        return hits

    def similar_profiles(
        self,
        owner: str,
        content: str,
        limit: int = 5,
    ) -> list[tuple[str, float]]:
        """候选画像的语义相似召回（topic 归一化的写入前通道）。"""
        return self.search(
            owner,
            content,
            limit=limit,
            kind="profile",
        )


__all__ = ["MemoryVectorIndex", "create_memory_indexer"]
