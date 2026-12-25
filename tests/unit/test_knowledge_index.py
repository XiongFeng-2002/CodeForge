"""知识索引：切块、分析器、索引-检索服务编排与状态流转。"""

from __future__ import annotations

from itertools import pairwise
from pathlib import Path

import pytest

from backend.knowledge.chunking import chunk_source_text
from backend.knowledge.embedding import MockEmbeddingProvider
from backend.knowledge.repo import Repo, RepoStatus
from backend.knowledge.repo_store import InMemoryRepoStore
from backend.knowledge.retrieval.analyzer import tokenize_text
from backend.knowledge.retrieval.rerank import MockReranker
from backend.knowledge.service import (
    KnowledgeError,
    KnowledgeService,
    RepoNotIndexedError,
)


def test_chunker_preserves_all_lines_when_overlap_disabled() -> None:
    lines = [f"line {index:02d} 内容{index}" for index in range(60)]
    text = "\n".join(lines)
    chunks = chunk_source_text("a.py", text, max_chars=120, overlap_chars=0)
    assert chunks
    assert chunks[0].start_line == 1
    assert chunks[-1].end_line == 60
    assert "\n".join(chunk.text for chunk in chunks) == text
    assert all(
        chunk.end_line >= chunk.start_line and chunk.rel_path == "a.py" for chunk in chunks
    )


def test_chunker_overlap_reuses_tail_lines() -> None:
    text = "\n".join(f"row {index}" for index in range(40))
    chunks = chunk_source_text("a.txt", text, max_chars=90, overlap_chars=40)
    assert len(chunks) >= 2
    for previous, current in pairwise(chunks):
        assert current.start_line <= previous.end_line


def test_analyzer_splits_identifiers_and_cjk() -> None:
    tokens = tokenize_text("fetch_user_by_id 中文检索 http retry")
    assert {"fetch", "user", "id", "http", "retry"} <= set(tokens)
    assert "中文" in tokens
    assert "检索" in tokens


def _make_repo_root(tmp_path: Path, name: str = "demo") -> str:
    root = tmp_path / name
    root.mkdir()
    (root / "math_utils.py").write_text(
        "def add(a, b):\n    return a + b\n\n"
        "def multiply(a, b):\n    return a * b\n",
        encoding="utf-8",
    )
    (root / "README.md").write_text("# calc utils 计算工具\n", encoding="utf-8")
    ignored = root / "__pycache__"
    ignored.mkdir()
    (ignored / "cache.pyc").write_text("x", encoding="utf-8")
    return str(root)


def _make_service(tmp_path: Path) -> tuple[InMemoryRepoStore, KnowledgeService, Repo]:
    store = InMemoryRepoStore()
    service = KnowledgeService(
        repo_store=store,
        embedding=MockEmbeddingProvider(dim=8),
        reranker=MockReranker(),
        knowledge_root=tmp_path / "knowledge",
    )
    repo = Repo(
        user_id="alice",
        name="demo",
        repo_path=_make_repo_root(tmp_path),
    )
    store.create(repo)
    return store, service, repo


def test_index_then_hybrid_search_with_mock(tmp_path) -> None:
    store, service, repo = _make_service(tmp_path)

    stats = service.index(repo)

    assert repo.status is RepoStatus.READY
    assert repo.error is None
    assert stats["files"] == 2
    assert stats["chunks"] >= 2
    assert store.get(repo.id) is not None

    results = service.search(repo, "add two numbers", top_k=1)
    assert results
    assert results[0]["rel_path"] == "math_utils.py"
    assert "def add" in results[0]["text"]
    assert results[0]["keyword_score"] is not None
    assert results[0]["rerank_score"] is not None


def test_search_before_index_raises(tmp_path) -> None:
    _, service, repo = _make_service(tmp_path)
    with pytest.raises(RepoNotIndexedError):
        service.search(repo, "anything")


def test_index_failure_marks_repo_failed(tmp_path) -> None:
    store = InMemoryRepoStore()
    service = KnowledgeService(
        repo_store=store,
        embedding=MockEmbeddingProvider(dim=8),
        knowledge_root=tmp_path / "knowledge",
    )
    repo = Repo(
        user_id="alice",
        name="broken",
        repo_path=str(tmp_path / "not-exists"),
    )
    store.create(repo)

    with pytest.raises(KnowledgeError, match="索引失败"):
        service.index(repo)
    assert repo.status is RepoStatus.FAILED
    assert repo.error


def test_delete_index_removes_persistent_file(tmp_path) -> None:
    _, service, repo = _make_service(tmp_path)
    service.index(repo)
    repo_dir = Path(tmp_path) / "knowledge" / "alice" / repo.id
    assert repo_dir.is_dir()
    assert (repo_dir / "vector" / "chroma.sqlite3").exists()

    service.delete_index(repo)
    assert not repo_dir.exists()
