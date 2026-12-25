"""git 拉取式变更检测：commit diff / 干净跳过 / 未提交与未跟踪文件。"""

from __future__ import annotations

import subprocess
from pathlib import Path

from backend.knowledge.embedding import MockEmbeddingProvider
from backend.knowledge.repo import Repo
from backend.knowledge.repo_store import InMemoryRepoStore
from backend.knowledge.retrieval.rerank import MockReranker
from backend.knowledge.service import KnowledgeService


class CountingEmbedding(MockEmbeddingProvider):
    def __init__(self, dim: int = 8) -> None:
        super().__init__(dim=dim)
        self.embedded_chunks = 0

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        self.embedded_chunks += len(texts)
        return super().embed_texts(texts)


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        check=True,
        timeout=20,
    )


def _commit(root: Path, message: str) -> None:
    _git(root, "add", "-A")
    _git(
        root,
        "-c",
        "user.name=codeforge-test",
        "-c",
        "user.email=test@codeforge.local",
        "commit",
        "-m",
        message,
    )


def _make_git_repo(tmp_path: Path) -> tuple[KnowledgeService, Repo, CountingEmbedding, Path]:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-b", "main")
    initial = (
        "def alpha():\n"
        "    return 'alpha_marker'\n\n"
        "def beta():\n"
        "    return 'beta_v1'\n"
    )
    (root / "mod.py").write_text(initial, encoding="utf-8")
    (root / "README.md").write_text("# demo\n", encoding="utf-8")
    _commit(root, "init")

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


def test_commit_change_reembeds_only_changed_file(tmp_path) -> None:
    service, repo, embedding, root = _make_git_repo(tmp_path)
    service.index(repo)

    (root / "mod.py").write_text(
        (root / "mod.py").read_text(encoding="utf-8").replace("beta_v1", "beta_v2"),
        encoding="utf-8",
    )
    _commit(root, "update beta")
    calls_before = embedding.embedded_chunks
    stats = service.index(repo)

    assert stats["updated"] == 1
    assert stats["unchanged"] == 1
    assert embedding.embedded_chunks - calls_before == 1


def test_clean_git_repo_skips_work(tmp_path) -> None:
    service, repo, embedding, _ = _make_git_repo(tmp_path)
    service.index(repo)
    calls_before = embedding.embedded_chunks

    stats = service.index(repo)

    assert stats["added"] == 0
    assert stats["updated"] == 0
    assert stats["removed"] == 0
    assert stats["unchanged"] == 2
    assert embedding.embedded_chunks == calls_before


def test_dirty_working_tree_and_untracked_file_detected(tmp_path) -> None:
    service, repo, embedding, root = _make_git_repo(tmp_path)
    service.index(repo)

    (root / "mod.py").write_text(
        (root / "mod.py").read_text(encoding="utf-8").replace("alpha_marker", "alpha_new"),
        encoding="utf-8",
    )
    (root / "extra.py").write_text(
        "def extra():\n    return 'extra_marker'\n",
        encoding="utf-8",
    )
    calls_before = embedding.embedded_chunks
    stats = service.index(repo)

    assert stats["updated"] == 1
    assert stats["added"] == 1
    assert embedding.embedded_chunks - calls_before == 2


def test_non_git_directory_falls_back_to_scan(tmp_path) -> None:
    root = tmp_path / "plain"
    root.mkdir()
    (root / "mod.py").write_text(
        "def alpha():\n    return 'alpha_marker'\n",
        encoding="utf-8",
    )
    store = InMemoryRepoStore()
    service = KnowledgeService(
        repo_store=store,
        embedding=MockEmbeddingProvider(dim=8),
        knowledge_root=tmp_path / "knowledge",
    )
    repo = Repo(user_id="alice", name="plain", repo_path=str(root))
    store.create(repo)

    stats = service.index(repo)

    assert repo.status.value == "READY"
    assert stats["added"] == 1
