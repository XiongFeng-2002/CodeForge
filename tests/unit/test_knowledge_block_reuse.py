"""块级复用：只重嵌变化块；未变块行号平移时仅刷新元数据。"""

from __future__ import annotations

from pathlib import Path

from backend.knowledge.embedding import MockEmbeddingProvider
from backend.knowledge.repo import Repo
from backend.knowledge.repo_store import InMemoryRepoStore
from backend.knowledge.retrieval.rerank import MockReranker
from backend.knowledge.service import KnowledgeService


class CountingEmbedding(MockEmbeddingProvider):
    """统计 embed_texts 调用次数（query 走 embed_query 不计入）。"""

    def __init__(self, dim: int = 8) -> None:
        super().__init__(dim=dim)
        self.embed_calls = 0

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        self.embed_calls += 1
        return super().embed_texts(texts)


def _make_service(
    tmp_path: Path,
    py_content: str,
) -> tuple[KnowledgeService, Repo, CountingEmbedding, Path]:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "mod.py").write_text(py_content, encoding="utf-8")
    (root / "README.md").write_text("# demo\n", encoding="utf-8")

    store = InMemoryRepoStore()
    embedding = CountingEmbedding(dim=8)
    service = KnowledgeService(
        repo_store=store,
        embedding=embedding,
        reranker=MockReranker(),
        knowledge_root=tmp_path / "knowledge",
    )
    repo = Repo(user_id="alice", name="demo", repo_path=str(root))
    store.create(repo)
    return service, repo, embedding, root


def _start_line_of(service: KnowledgeService, repo: Repo, marker: str) -> int:
    hits = service.search(repo, marker, top_k=5)
    return next(hit["start_line"] for hit in hits if marker in hit["text"])


def test_only_changed_function_is_reembedded(tmp_path) -> None:
    initial = (
        "def alpha():\n"
        "    return 'alpha_marker'\n\n"
        "def beta():\n"
        "    return 'beta_old'\n"
    )
    service, repo, embedding, root = _make_service(tmp_path, initial)
    service.index(repo)

    (root / "mod.py").write_text(
        initial.replace("beta_old", "beta_new"),
        encoding="utf-8",
    )
    calls_before = embedding.embed_calls
    stats = service.index(repo)

    assert stats["updated"] == 1
    assert stats["unchanged"] == 1
    # 只有被改的 beta 块重新 embedding；alpha 与 README 均复用
    assert embedding.embed_calls - calls_before == 1
    assert any(
        "beta_new" in hit["text"]
        for hit in service.search(repo, "beta_new", top_k=5)
    )
    assert any(
        "alpha_marker" in hit["text"]
        for hit in service.search(repo, "alpha_marker", top_k=5)
    )


def test_line_shift_updates_metadata_without_reembedding(tmp_path) -> None:
    initial = (
        "def first():\n"
        "    return 'first_marker'\n\n"
        "def second():\n"
        "    return 'second_marker'\n"
    )
    service, repo, embedding, root = _make_service(tmp_path, initial)
    service.index(repo)
    old_start = _start_line_of(service, repo, "second_marker")

    # 在文件顶部插入新函数：first/second 内容未变，行号整体下移
    (root / "mod.py").write_text(
        "def zzz():\n"
        "    return 'zzz_marker'\n\n" + initial,
        encoding="utf-8",
    )
    calls_before = embedding.embed_calls
    stats = service.index(repo)

    assert stats["updated"] == 1
    assert embedding.embed_calls - calls_before == 1  # 仅新函数 zzz 被嵌入
    new_start = _start_line_of(service, repo, "second_marker")
    assert new_start == old_start + 3


def test_middle_chunk_growth_reuses_unchanged_last_chunk(tmp_path) -> None:
    """中间块变长导致末块行号下移，但末块内容未变 → 只重嵌中间块。"""
    initial = (
        "def alpha():\n"
        "    return 'alpha_marker'\n\n"
        "def beta():\n"
        "    return 'beta_v1'\n\n"
        "def gamma():\n"
        "    return 'gamma_marker'\n"
    )
    service, repo, embedding, root = _make_service(tmp_path, initial)
    service.index(repo)
    gamma_old = _start_line_of(service, repo, "gamma_marker")

    # beta 变长（插入两行），gamma 行号整体下移但内容不变
    (root / "mod.py").write_text(
        initial.replace(
            "    return 'beta_v1'",
            "    x = 1\n    y = 2\n    return 'beta_v2'",
        ),
        encoding="utf-8",
    )
    calls_before = embedding.embed_calls
    stats = service.index(repo)

    assert stats["updated"] == 1
    assert stats["unchanged"] == 1
    assert embedding.embed_calls - calls_before == 1  # 只有 beta 重嵌
    gamma_hits = service.search(repo, "gamma_marker", top_k=5)
    assert any(
        "def gamma()" in hit["text"] and hit["start_line"] == gamma_old + 2
        for hit in gamma_hits
    )
