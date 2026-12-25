"""ChromaVectorStore：稠密召回适配器。

每仓库独立 PersistentClient 目录 + 固定 collection，从根上隔离用户数据；
collection 使用余弦空间（hnsw:space=cosine），与 bge-m3 语义检索一致。
"""

from __future__ import annotations

from typing import Any


class ChromaVectorStore:
    def __init__(self, client: Any, collection_name: str = "chunks") -> None:
        self._collection = client.get_or_create_collection(
            name=collection_name,
            metadata={"hnsw:space": "cosine"},
        )

    def save_chunks(self, chunks: list[dict]) -> None:
        if not chunks:
            return
        self._collection.upsert(
            ids=[chunk["chunk_id"] for chunk in chunks],
            embeddings=[
                [float(value) for value in chunk["embedding"]] for chunk in chunks
            ],
            metadatas=[
                {
                    "rel_path": chunk["rel_path"],
                    "start_line": chunk["start_line"],
                    "end_line": chunk["end_line"],
                }
                for chunk in chunks
            ],
            documents=[chunk["text"] for chunk in chunks],
        )

    def delete_paths(self, rel_paths: list[str]) -> None:
        """按文件删除旧向量（Chroma 元数据过滤按单值精确匹配，逐个执行）。"""
        for rel_path in rel_paths:
            self._collection.delete(where={"rel_path": rel_path})

    def delete_chunk_ids(self, chunk_ids: list[str]) -> None:
        if chunk_ids:
            self._collection.delete(ids=chunk_ids)

    def update_metadata(self, chunk_ids: list[str], rows: list[dict]) -> None:
        """复用块只刷新行号元数据，不重写向量。"""
        if not chunk_ids:
            return
        self._collection.update(
            ids=chunk_ids,
            metadatas=[
                {
                    "rel_path": row["rel_path"],
                    "start_line": row["start_line"],
                    "end_line": row["end_line"],
                }
                for row in rows
            ],
        )

    def list_paths(self) -> set[str]:
        """返回当前 collection 中的文件路径（对账用）。"""
        metadatas = self._collection.get(include=["metadatas"])["metadatas"]
        return {
            metadata["rel_path"]
            for metadata in metadatas
            if metadata and metadata.get("rel_path")
        }

    def search(self, query_vector: list[float], top_k: int) -> list[tuple[str, float]]:
        """余弦距离转相似度：score = 1 - distance。"""
        if not self._collection.count():
            return []
        result = self._collection.query(
            query_embeddings=[[float(value) for value in query_vector]],
            n_results=top_k,
            include=["distances"],
        )
        hits: list[tuple[str, float]] = []
        for chunk_id, distance in zip(result["ids"][0], result["distances"][0]):
            if distance is None:
                continue
            hits.append((chunk_id, round(1.0 - distance, 6)))
        return hits


__all__ = ["ChromaVectorStore"]
