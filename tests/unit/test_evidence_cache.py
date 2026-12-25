"""EvidenceCache：规范化命中 / 语义相似 / 索引指纹失效 + 检索接入。"""

from __future__ import annotations

from pathlib import Path

from backend.knowledge.embedding import MockEmbeddingProvider
from backend.knowledge.evidence_cache import InMemoryEvidenceCache
from backend.knowledge.repo import Repo
from backend.knowledge.repo_store import InMemoryRepoStore
from backend.knowledge.service import KnowledgeService


def _hit(text: str) -> dict:
    return {
        "chunk_id": f"{text}:1",
        "rel_path": "main.py",
        "start_line": 1,
        "end_line": 2,
        "text": text,
        "score": 0.9,
        "rerank_score": 0.9,
    }


def test_inmemory_cache_canonical_semantic_and_fingerprint() -> None:
    cache = InMemoryEvidenceCache()
    vector = [1.0, 0.0, 0.0]
    cache.put(
        "alice", "repo1", "retry 的错误处理怎么做",
        fingerprint="fp-1",
        query_vector=vector,
        hits=[_hit("retry.py")],
    )

    # 规范化精确命中
    assert (
        cache.lookup("alice", "repo1", "  retry的错误处理怎么做 ",
                     fingerprint="fp-1")
        == [_hit("retry.py")]
    )
    # 语义相似命中（同向量近似）
    assert (
        cache.lookup(
            "alice",
            "repo1",
            "retry 错误处理逻辑",
            fingerprint="fp-1",
            query_vector=[0.99, 0.1, 0.0],
            threshold=0.93,
        )
        == [_hit("retry.py")]
    )
    # 索引指纹变化 → 失效
    assert (
        cache.lookup("alice", "repo1", "retry 的错误处理怎么做",
                     fingerprint="fp-2")
        is None
    )


def test_search_uses_cache_and_skips_embedding_on_hit(
    tmp_path: Path,
    monkeypatch,
) -> None:
    repo_store = InMemoryRepoStore()
    cache = InMemoryEvidenceCache()
    embedding = MockEmbeddingProvider(dim=8)
    service = KnowledgeService(
        repo_store=repo_store,
        embedding=embedding,
        knowledge_root=tmp_path / "knowledge",
        auto_index_on_register=False,
        evidence_cache=cache,
    )
    root = tmp_path / "repo"
    root.mkdir()
    (root / "main.py").write_text(
        "def retry_error():\n    return 'retry 错误处理'\n",
        encoding="utf-8",
    )
    repo = Repo(user_id="alice", repo_path=str(root), name="repo")
    repo_store.create(repo)
    service.index(repo)
    repo = repo_store.get(repo.id)

    calls = {"n": 0}
    original = embedding.embed_query

    def counted(text):
        calls["n"] += 1
        return original(text)

    monkeypatch.setattr(embedding, "embed_query", counted)

    # 证据缓存只在开启精排时生效（避免把 RRF 融合序写进 rerank 口径的缓存），
    # 因此这里必须用 use_rerank=True 才能验证"命中缓存跳过 embedding"。
    first = service.search(repo, "retry 错误处理怎么做", use_rerank=True)
    assert first
    assert calls["n"] >= 1

    before = calls["n"]
    second = service.search(
        repo_store.get(repo.id),
        "retry 错误处理怎么做",
        use_rerank=True,
    )
    assert second == first  # 规范化命中：跳过 embedding/检索
    assert calls["n"] == before
    assert cache.stats()["hits"] >= 1
