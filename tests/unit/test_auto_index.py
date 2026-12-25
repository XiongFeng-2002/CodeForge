"""新增文件自动索引（方案 C）：懒触发 + 周期扫描共用 refresh_if_stale。"""

from __future__ import annotations

import time
from pathlib import Path

from backend.knowledge.embedding import MockEmbeddingProvider
from backend.knowledge.repo import Repo, RepoStatus
from backend.knowledge.repo_store import InMemoryRepoStore
from backend.knowledge.service import KnowledgeService


def _make_service(tmp_path: Path) -> tuple[KnowledgeService, InMemoryRepoStore]:
    repo_store = InMemoryRepoStore()
    service = KnowledgeService(
        repo_store=repo_store,
        embedding=MockEmbeddingProvider(dim=8),
        knowledge_root=tmp_path / "knowledge",
        auto_index_on_register=False,
    )
    return service, repo_store


def _index_repo(
    tmp_path: Path,
    service: KnowledgeService,
    repo_store: InMemoryRepoStore,
    name: str,
) -> Repo:
    root = tmp_path / name
    root.mkdir(parents=True, exist_ok=True)
    (root / "main.py").write_text(
        "def run():\n    return 'ok'\n", encoding="utf-8"
    )
    repo = Repo(
        user_id="alice",
        repo_path=str(root),
        name=name,
        status=RepoStatus.PENDING,
    )
    repo_store.create(repo)
    service.index(repo)
    return repo_store.get(repo.id)


def _wait_file_count(
    repo_store: InMemoryRepoStore,
    repo_id: str,
    expected: int,
    timeout: float = 10.0,
) -> Repo:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = repo_store.get(repo_id)
        if current is not None and current.file_count == expected:
            return current
        time.sleep(0.05)
    raise AssertionError(f"仓库 {repo_id} 未在 {timeout}s 内完成索引（期望 {expected} 文件）")


def test_fresh_repo_returns_fresh(tmp_path) -> None:
    service, repo_store = _make_service(tmp_path)
    repo = _index_repo(tmp_path, service, repo_store, "fresh")

    assert repo.status is RepoStatus.READY
    assert service.refresh_if_stale(repo) == "fresh"


def test_added_file_triggers_reindex_and_becomes_searchable(tmp_path) -> None:
    service, repo_store = _make_service(tmp_path)
    repo = _index_repo(tmp_path, service, repo_store, "grow")
    root = Path(repo.repo_path)

    (root / "notes.py").write_text(
        "def ping():\n    return 42\n", encoding="utf-8"
    )
    assert service.refresh_if_stale(repo) == "submitted"

    ready = _wait_file_count(repo_store, repo.id, 2)
    assert ready.status is RepoStatus.READY
    assert service.refresh_if_stale(ready) == "fresh"

    hits = service.search(ready, "ping", top_k=5, use_rerank=False)
    assert any(hit["rel_path"] == "notes.py" for hit in hits)


def test_scan_changed_repos_submits_only_changed(tmp_path) -> None:
    service, repo_store = _make_service(tmp_path)
    repo_a = _index_repo(tmp_path, service, repo_store, "a")
    repo_b = _index_repo(tmp_path, service, repo_store, "b")
    (Path(repo_b.repo_path) / "extra.py").write_text("X = 1\n", encoding="utf-8")

    assert service.scan_changed_repos() == 1
    _wait_file_count(repo_store, repo_a.id, 1)
    _wait_file_count(repo_store, repo_b.id, 2)


def test_search_lazy_hook_auto_submits_on_stale(tmp_path) -> None:
    service, repo_store = _make_service(tmp_path)
    repo = _index_repo(tmp_path, service, repo_store, "lazy")
    root = Path(repo.repo_path)
    (root / "new_tool.py").write_text(
        "def ping():\n    return 42\n", encoding="utf-8"
    )

    # 首次搜索读到旧索引不抛错；懒检测已投递增量任务
    service.search(repo, "ping", use_rerank=False)
    ready = _wait_file_count(repo_store, repo.id, 2)
    hits = service.search(ready, "ping", top_k=5, use_rerank=False)
    assert any(hit["rel_path"] == "new_tool.py" for hit in hits)


def test_repo_store_list_all() -> None:
    repo_store = InMemoryRepoStore()
    repo_store.create(Repo(user_id="u1", repo_path="/x", name="x"))
    repo_store.create(Repo(user_id="u2", repo_path="/y", name="y"))

    assert {repo.name for repo in repo_store.list_all()} == {"x", "y"}
