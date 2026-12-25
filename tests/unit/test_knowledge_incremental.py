"""增量索引：文件指纹 diff、幂等重写、异步提交与对账自愈。"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from fastapi.testclient import TestClient

from backend.agents.intent import RuleIntentRouter
from backend.agents.stubs import default_agents
from backend.agents.supervisor import build_supervisor
from backend.api.app import create_app
from backend.db.conversation_store import InMemoryConversationStore
from backend.db.store import InMemoryTaskStore
from backend.knowledge.embedding import MockEmbeddingProvider
from backend.knowledge.indexing.keyword import Bm25KeywordStore
from backend.knowledge.indexing.manifest import ManifestStore
from backend.knowledge.repo import Repo
from backend.knowledge.repo_store import InMemoryRepoStore
from backend.knowledge.retrieval.rerank import MockReranker
from backend.knowledge.service import KnowledgeService


def _make_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "math_utils.py").write_text(
        "def add(a, b):\n    return a + b\n",
        encoding="utf-8",
    )
    (root / "README.md").write_text("# demo 增量索引\n", encoding="utf-8")
    return root


def _make_service(tmp_path: Path) -> tuple[InMemoryRepoStore, KnowledgeService, Repo]:
    store = InMemoryRepoStore()
    service = KnowledgeService(
        repo_store=store,
        embedding=MockEmbeddingProvider(dim=8),
        reranker=MockReranker(),
        knowledge_root=tmp_path / "knowledge",
    )
    repo = Repo(user_id="alice", name="demo", repo_path=str(_make_repo(tmp_path)))
    store.create(repo)
    return store, service, repo


def test_first_index_marks_all_files_added(tmp_path) -> None:
    _, service, repo = _make_service(tmp_path)

    stats = service.index(repo)

    assert stats["added"] == 2
    assert stats["updated"] == 0
    assert stats["removed"] == 0
    assert stats["unchanged"] == 0
    assert stats["chunks"] >= 2
    manifest = Path(tmp_path) / "knowledge" / "alice" / repo.id / "manifest.sqlite"
    assert manifest.exists()


def test_second_index_without_changes_is_noop(tmp_path) -> None:
    _, service, repo = _make_service(tmp_path)
    first = service.index(repo)

    second = service.index(repo)

    assert second["added"] == 0
    assert second["updated"] == 0
    assert second["removed"] == 0
    assert second["unchanged"] == 2
    assert second["chunks"] == first["chunks"]


def test_added_file_indexed_incrementally(tmp_path) -> None:
    _, service, repo = _make_service(tmp_path)
    service.index(repo)
    root = Path(repo.repo_path)
    (root / "retry_utils.py").write_text(
        "def retry(call, times=3):\n    return call()\n",
        encoding="utf-8",
    )

    stats = service.index(repo)

    assert stats["added"] == 1
    assert stats["unchanged"] == 2
    hits = service.search(repo, "retry call", top_k=3)
    assert any(hit["rel_path"] == "retry_utils.py" for hit in hits)


def test_modified_file_replaces_old_chunks(tmp_path) -> None:
    _, service, repo = _make_service(tmp_path)
    root = Path(repo.repo_path)
    (root / "math_utils.py").write_text(
        "def add(a, b):\n    return a + b  # v1onlymarker\n",
        encoding="utf-8",
    )
    service.index(repo)
    assert service.search(repo, "v1onlymarker", top_k=5)

    (root / "math_utils.py").write_text(
        "def add(a, b):\n    return a + b  # v2onlymarker\n",
        encoding="utf-8",
    )
    stats = service.index(repo)

    assert stats["updated"] == 1
    assert stats["unchanged"] == 1
    stale = service.search(repo, "v1onlymarker", top_k=5)
    assert all("v1onlymarker" not in hit["text"] for hit in stale)
    fresh = service.search(repo, "v2onlymarker", top_k=5)
    assert any("v2onlymarker" in hit["text"] for hit in fresh)


def test_deleted_file_removes_chunks(tmp_path) -> None:
    _, service, repo = _make_service(tmp_path)
    root = Path(repo.repo_path)
    (root / "legacy.py").write_text(
        "def legacy():\n    return 'legacymarker'\n",
        encoding="utf-8",
    )
    service.index(repo)
    assert service.search(repo, "legacymarker", top_k=5)

    (root / "legacy.py").unlink()
    stats = service.index(repo)

    assert stats["removed"] == 1
    hits = service.search(repo, "legacymarker", top_k=5)
    assert all("legacymarker" not in hit["text"] for hit in hits)


def test_reconcile_cleans_orphan_store_rows(tmp_path) -> None:
    _, service, repo = _make_service(tmp_path)
    service.index(repo)
    bm25_path = Path(tmp_path) / "knowledge" / "alice" / repo.id / "bm25.sqlite"
    conn = sqlite3.connect(str(bm25_path))
    conn.execute(
        "INSERT INTO chunks (chunk_id, rel_path, start_line, end_line, text, num_tokens)"
        " VALUES ('ghost.py:1-2', 'ghost.py', 1, 2, 'orphan text', 2)"
    )
    conn.execute(
        "INSERT INTO terms (term, chunk_id, freq) VALUES ('orphan', 'ghost.py:1-2', 1)"
    )
    conn.commit()
    conn.close()

    stats = service.index(repo)

    assert stats["unchanged"] == 2
    with Bm25KeywordStore(bm25_path) as keyword_store:
        assert "ghost.py" not in keyword_store.list_paths()


def test_algorithm_version_bump_forces_rebuild(tmp_path) -> None:
    _, service, repo = _make_service(tmp_path)
    service.index(repo)
    manifest_path = Path(tmp_path) / "knowledge" / "alice" / repo.id / "manifest.sqlite"
    with ManifestStore(manifest_path) as manifest:
        manifest.set_meta("store_version", "1")

    stats = service.index(repo)

    assert stats["added"] == 2
    assert stats["unchanged"] == 0
    with ManifestStore(manifest_path) as manifest:
        assert manifest.get_meta("store_version") == "4"


def _make_api_client(
    tmp_path: Path,
    *,
    auto_index: bool = False,
) -> tuple[TestClient, InMemoryRepoStore]:
    repo_store = InMemoryRepoStore()
    knowledge = KnowledgeService(
        repo_store=repo_store,
        embedding=MockEmbeddingProvider(dim=8),
        reranker=MockReranker(),
        knowledge_root=tmp_path / "knowledge",
        auto_index_on_register=auto_index,
    )
    app = create_app(
        store=InMemoryTaskStore(),
        conversation_store=InMemoryConversationStore(),
        repo_store=repo_store,
        supervisor_factory=lambda: build_supervisor(
            agents=default_agents(),
            router=RuleIntentRouter(),
        ),
        knowledge_service=knowledge,
    )
    return TestClient(app), repo_store


def test_async_index_returns_202_and_becomes_ready(tmp_path) -> None:
    client, _ = _make_api_client(tmp_path)
    repo_path = str(_make_repo(tmp_path).resolve())
    with client:
        repo = client.post(
            "/api/repos",
            json={"repo_path": repo_path},
            headers={"X-User-Id": "alice"},
        ).json()
        submitted = client.post(
            f"/api/repos/{repo['id']}/index",
            headers={"X-User-Id": "alice"},
        )
        assert submitted.status_code == 202

        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            body = client.get(
                f"/api/repos/{repo['id']}", headers={"X-User-Id": "alice"}
            ).json()
            if body["status"] == "READY":
                break
            time.sleep(0.05)
        else:
            raise AssertionError("异步索引未在超时时间内完成")

        searched = client.post(
            f"/api/repos/{repo['id']}/search",
            json={"query": "add numbers", "top_k": 2},
            headers={"X-User-Id": "alice"},
        )
        assert searched.status_code == 200
        assert searched.json()["results"]


def test_registration_auto_triggers_background_index(tmp_path) -> None:
    client, _ = _make_api_client(tmp_path, auto_index=True)
    repo_path = str(_make_repo(tmp_path).resolve())
    with client:
        created = client.post(
            "/api/repos",
            json={"repo_path": repo_path},
            headers={"X-User-Id": "alice"},
        )
        assert created.status_code == 201
        repo = created.json()
        assert repo["status"] in {"INDEXING", "READY"}

        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            body = client.get(
                f"/api/repos/{repo['id']}", headers={"X-User-Id": "alice"}
            ).json()
            if body["status"] == "READY":
                break
            time.sleep(0.05)
        else:
            raise AssertionError("注册自动索引未在超时时间内完成")

        # 无需再调用 index 接口，直接可检索
        searched = client.post(
            f"/api/repos/{repo['id']}/search",
            json={"query": "add numbers", "top_k": 2},
            headers={"X-User-Id": "alice"},
        )
        assert searched.status_code == 200
        assert searched.json()["results"]
