"""知识库 API：仓库索引、混合检索与用户隔离的端到端行为。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from backend.agents.intent import RuleIntentRouter
from backend.agents.stubs import default_agents
from backend.agents.supervisor import build_supervisor
from backend.api.app import create_app
from backend.db.conversation_store import InMemoryConversationStore
from backend.db.store import InMemoryTaskStore
from backend.knowledge.embedding import MockEmbeddingProvider
from backend.knowledge.repo_store import InMemoryRepoStore
from backend.knowledge.retrieval.rerank import MockReranker
from backend.knowledge.service import KnowledgeService


def _make_client(tmp_path, repo_store: InMemoryRepoStore | None = None):
    repo_store = repo_store or InMemoryRepoStore()
    service = KnowledgeService(
        repo_store=repo_store,
        embedding=MockEmbeddingProvider(dim=8),
        reranker=MockReranker(),
        knowledge_root=tmp_path / "knowledge",
        auto_index_on_register=False,
    )
    app = create_app(
        store=InMemoryTaskStore(),
        conversation_store=InMemoryConversationStore(),
        repo_store=repo_store,
        supervisor_factory=lambda: build_supervisor(
            agents=default_agents(), router=RuleIntentRouter()
        ),
        knowledge_service=service,
    )
    return TestClient(app), service


def _make_fake_repo(tmp_path, name: str = "repo") -> str:
    root = tmp_path / name
    root.mkdir()
    (root / "main.py").write_text(
        "def greet(name):\n    return f'hello {name}'\n\n"
        "def add(a, b):\n    return a + b\n",
        encoding="utf-8",
    )
    (root / "README.md").write_text("# demo greeting app\n", encoding="utf-8")
    return str(root)


def test_index_and_search_end_to_end(tmp_path) -> None:
    client, _ = _make_client(tmp_path)
    with client:
        repo = client.post(
            "/api/repos",
            json={"repo_path": _make_fake_repo(tmp_path)},
            headers={"X-User-Id": "alice"},
        ).json()

        indexed = client.post(
            f"/api/repos/{repo['id']}/index",
            params={"wait": "true"},
            headers={"X-User-Id": "alice"},
        )
        assert indexed.status_code == 200
        body = indexed.json()
        assert body["repo"]["status"] == "READY"
        assert body["stats"]["chunks"] >= 2

        searched = client.post(
            f"/api/repos/{repo['id']}/search",
            json={"query": "greet someone", "top_k": 2},
            headers={"X-User-Id": "alice"},
        )
        assert searched.status_code == 200
        results = searched.json()["results"]
        assert results
        assert any("def greet" in hit["text"] for hit in results)


def test_search_requires_index_first(tmp_path) -> None:
    client, _ = _make_client(tmp_path)
    with client:
        repo = client.post(
            "/api/repos",
            json={"repo_path": _make_fake_repo(tmp_path)},
            headers={"X-User-Id": "alice"},
        ).json()
        response = client.post(
            f"/api/repos/{repo['id']}/search",
            json={"query": "hello"},
            headers={"X-User-Id": "alice"},
        )
        assert response.status_code == 409


def test_repo_knowledge_isolation_between_users(tmp_path) -> None:
    client, _ = _make_client(tmp_path)
    with client:
        repo = client.post(
            "/api/repos",
            json={"repo_path": _make_fake_repo(tmp_path, "priv")},
            headers={"X-User-Id": "alice"},
        ).json()
        client.post(
            f"/api/repos/{repo['id']}/index",
            params={"wait": "true"},
            headers={"X-User-Id": "alice"},
        )

        assert (
            client.post(
                f"/api/repos/{repo['id']}/search",
                json={"query": "hello"},
                headers={"X-User-Id": "bob"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/repos/{repo['id']}/index",
                params={"wait": "true"},
                headers={"X-User-Id": "bob"},
            ).status_code
            == 403
        )


def test_delete_repo_removes_index_files(tmp_path) -> None:
    client, _ = _make_client(tmp_path)
    with client:
        repo = client.post(
            "/api/repos",
            json={"repo_path": _make_fake_repo(tmp_path, "del")},
            headers={"X-User-Id": "alice"},
        ).json()
        client.post(
            f"/api/repos/{repo['id']}/index",
            params={"wait": "true"},
            headers={"X-User-Id": "alice"},
        )
        repo_dir = tmp_path / "knowledge" / "alice" / repo["id"]
        assert repo_dir.is_dir()

        response = client.delete(
            f"/api/repos/{repo['id']}", headers={"X-User-Id": "alice"}
        )
        assert response.status_code == 204
        assert not repo_dir.exists()
