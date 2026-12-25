"""Qdrant 向量存储：适配器读写/删除/元数据更新 + KnowledgeService 后端切换。"""

from __future__ import annotations

from pathlib import Path

from qdrant_client import QdrantClient

from backend.knowledge.embedding import MockEmbeddingProvider
from backend.knowledge.indexing.qdrant_store import QdrantVectorStore
from backend.knowledge.repo import Repo
from backend.knowledge.repo_store import InMemoryRepoStore
from backend.knowledge.retrieval.rerank import MockReranker
from backend.knowledge.service import KnowledgeService


def _chunk(chunk_id: str, rel_path: str, vector: list[float], start: int = 1) -> dict:
    return {
        "chunk_id": chunk_id,
        "rel_path": rel_path,
        "start_line": start,
        "end_line": start + 2,
        "text": f"{rel_path}:{chunk_id}",
        "embedding": vector,
        "tokens": ["token"],
    }


def test_qdrant_store_roundtrip(tmp_path: Path) -> None:
    client = QdrantClient(path=str(tmp_path / "qdrant"))
    store = QdrantVectorStore(client, "alice_repo")
    store.save_chunks(
        [
            _chunk("a1", "a.py", [1.0, 0.0]),
            _chunk("b1", "b.py", [0.0, 1.0]),
        ]
    )

    hits = store.search([1.0, 0.0], top_k=1)
    assert hits[0][0] == "a1"
    assert store.list_paths() == {"a.py", "b.py"}

    store.update_metadata(
        ["a1"],
        [{"rel_path": "a.py", "start_line": 99, "end_line": 101}],
    )
    points, _ = client.scroll(
        collection_name="alice_repo",
        with_payload=True,
    )
    updated = next(p for p in points if p.payload["chunk_id"] == "a1")
    assert updated.payload["start_line"] == 99

    store.delete_chunk_ids(["a1"])
    assert client.count("alice_repo").count == 1
    store.delete_paths(["b.py"])
    assert store.list_paths() == set()
    client.close()


def test_knowledge_service_with_qdrant_backend(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "mod.py").write_text(
        "def alpha():\n"
        "    return 'alpha_marker'\n\n"
        "def beta():\n"
        "    return 'beta_marker'\n",
        encoding="utf-8",
    )
    qdrant_client = QdrantClient(path=str(tmp_path / "qdrant"))
    repo_store = InMemoryRepoStore()
    repo = Repo(user_id="alice", name="demo", repo_path=str(root))
    repo_store.create(repo)
    service = KnowledgeService(
        repo_store=repo_store,
        embedding=MockEmbeddingProvider(dim=16),
        reranker=MockReranker(),
        knowledge_root=tmp_path / "knowledge",
        vector_store_backend="qdrant",
        qdrant_client=qdrant_client,
    )

    service.index(repo)

    assert repo.status.value == "READY"
    hits = service.search(repo, "beta_marker", top_k=5)
    assert any("beta_marker" in hit["text"] for hit in hits)
    collections = qdrant_client.get_collections().collections
    assert any(collection.name == f"alice_{repo.id}" for collection in collections)

    service.delete_index(repo)
    collections_after = qdrant_client.get_collections().collections
    assert all(collection.name != f"alice_{repo.id}" for collection in collections_after)
    assert not (tmp_path / "knowledge" / "alice" / repo.id).exists()
    service.close()
