"""QdrantVectorStore：稠密召回适配器（服务化向量库，每仓库一个 collection）。

与 ChromaVectorStore 暴露相同方法集，KnowledgeService 按
RAG_VECTOR_STORE=qdrant 切换后端，检索/增量逻辑不感知差异。
"""

from __future__ import annotations

import uuid
from typing import Any

from qdrant_client import QdrantClient
from qdrant_client.http import models as qdrant_models


def _point_id(chunk_id: str) -> str:
    """稳定映射 chunk_id → Qdrant point id（uuid5，内容不变则 id 不变）。"""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, chunk_id))


class QdrantVectorStore:
    def __init__(self, client: QdrantClient, collection_name: str) -> None:
        self._client = client
        self._collection_name = collection_name

    def _collection_exists(self) -> bool:
        try:
            self._client.get_collection(self._collection_name)
            return True
        except Exception:  # noqa: BLE001 - collection 不存在/不可达视为未创建
            return False

    def _ensure_collection(self, vector_size: int) -> None:
        if not self._collection_exists():
            self._client.create_collection(
                collection_name=self._collection_name,
                vectors_config=qdrant_models.VectorParams(
                    size=vector_size,
                    distance=qdrant_models.Distance.COSINE,
                ),
            )

    def save_chunks(self, chunks: list[dict]) -> None:
        if not chunks:
            return
        vector_size = len(chunks[0]["embedding"])
        self._ensure_collection(vector_size)
        points = [
            qdrant_models.PointStruct(
                id=_point_id(chunk["chunk_id"]),
                vector=[float(value) for value in chunk["embedding"]],
                payload={
                    "chunk_id": chunk["chunk_id"],
                    "rel_path": chunk["rel_path"],
                    "start_line": chunk["start_line"],
                    "end_line": chunk["end_line"],
                    "text": chunk["text"],
                },
            )
            for chunk in chunks
        ]
        self._client.upsert(self._collection_name, points=points)

    def search(self, query_vector: list[float], top_k: int) -> list[tuple[str, float]]:
        if not self._collection_exists():
            return []
        response = self._client.query_points(
            collection_name=self._collection_name,
            query=[float(value) for value in query_vector],
            limit=top_k,
            with_payload=True,
        )
        hits: list[tuple[str, float]] = []
        for point in response.points:
            payload = point.payload or {}
            if payload.get("chunk_id"):
                hits.append((str(payload["chunk_id"]), round(float(point.score), 6)))
        return hits

    def delete_chunk_ids(self, chunk_ids: list[str]) -> None:
        if not chunk_ids:
            return
        if self._collection_exists():
            self._client.delete(
                collection_name=self._collection_name,
                points_selector=qdrant_models.PointIdsList(
                    points=[_point_id(chunk_id) for chunk_id in chunk_ids]
                ),
            )

    def delete_paths(self, rel_paths: list[str]) -> None:
        if not self._collection_exists():
            return
        for rel_path in rel_paths:
            self._client.delete(
                collection_name=self._collection_name,
                points_selector=qdrant_models.FilterSelector(
                    filter=qdrant_models.Filter(
                        must=[
                            qdrant_models.FieldCondition(
                                key="rel_path",
                                match=qdrant_models.MatchValue(value=rel_path),
                            )
                        ]
                    )
                ),
            )

    def update_metadata(self, chunk_ids: list[str], rows: list[dict]) -> None:
        if not chunk_ids:
            return
        if not self._collection_exists():
            return
        for chunk_id, row in zip(chunk_ids, rows):
            self._client.set_payload(
                collection_name=self._collection_name,
                payload={
                    "rel_path": row["rel_path"],
                    "start_line": row["start_line"],
                    "end_line": row["end_line"],
                },
                points=[_point_id(chunk_id)],
            )

    def list_paths(self) -> set[str]:
        if not self._collection_exists():
            return set()
        paths: set[str] = set()
        offset: Any = None
        while True:
            points, offset = self._client.scroll(
                collection_name=self._collection_name,
                limit=100,
                offset=offset,
                with_payload=True,
            )
            for point in points:
                payload = point.payload or {}
                if payload.get("rel_path"):
                    paths.add(str(payload["rel_path"]))
            if offset is None:
                break
        return paths


__all__ = ["QdrantVectorStore"]
