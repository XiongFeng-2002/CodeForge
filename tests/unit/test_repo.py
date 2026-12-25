"""知识库仓库注册测试：多仓库 / 用户隔离 / 重复路径 / 非法路径 / 删除。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from backend.agents.intent import RuleIntentRouter
from backend.agents.stubs import default_agents
from backend.agents.supervisor import build_supervisor
from backend.api.app import create_app
from backend.db.conversation_store import InMemoryConversationStore
from backend.db.store import InMemoryTaskStore
from backend.knowledge.embedding import MockEmbeddingProvider
from backend.knowledge.job import JobStatus
from backend.knowledge.job_store import InMemoryJobStore
from backend.knowledge.repo_store import InMemoryRepoStore
from backend.knowledge.service import KnowledgeService


def _make_client() -> TestClient:
    return TestClient(
        create_app(
            store=InMemoryTaskStore(),
            conversation_store=InMemoryConversationStore(),
            repo_store=InMemoryRepoStore(),
            supervisor_factory=lambda: build_supervisor(
                agents=default_agents(), router=RuleIntentRouter()
            ),
        )
    )


def _make_fake_repo(tmp_path, name: str) -> str:
    root = tmp_path / name
    root.mkdir()
    (root / "main.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    (root / "README.md").write_text("# demo\n", encoding="utf-8")
    (root / "__pycache__").mkdir()
    (root / "__pycache__" / "ignored.pyc").write_text("x", encoding="utf-8")
    return str(root)


def test_register_and_list_multiple_repos(tmp_path) -> None:
    with _make_client() as client:
        first = client.post(
            "/api/repos",
            json={"name": "demo-a", "repo_path": _make_fake_repo(tmp_path, "a")},
            headers={"X-User-Id": "alice"},
        ).json()
        second = client.post(
            "/api/repos",
            json={"name": "demo-b", "repo_path": _make_fake_repo(tmp_path, "b")},
            headers={"X-User-Id": "alice"},
        ).json()

        assert first["id"] != second["id"]
        # 忽略 __pycache__，只统计 main.py / README.md
        assert first["file_count"] == 2
        assert len(client.get("/api/repos", headers={"X-User-Id": "alice"}).json()) == 2


def test_repo_isolation_between_users(tmp_path) -> None:
    with _make_client() as client:
        repo = client.post(
            "/api/repos",
            json={"repo_path": _make_fake_repo(tmp_path, "priv")},
            headers={"X-User-Id": "alice"},
        ).json()

        assert (
            client.get(f"/api/repos/{repo['id']}", headers={"X-User-Id": "bob"}).status_code
            == 403
        )
        assert client.get("/api/repos", headers={"X-User-Id": "bob"}).json() == []
        assert (
            client.delete(
                f"/api/repos/{repo['id']}", headers={"X-User-Id": "bob"}
            ).status_code
            == 403
        )


def test_duplicate_path_rejected_per_user(tmp_path) -> None:
    path = _make_fake_repo(tmp_path, "dup")
    with _make_client() as client:
        assert (
            client.post(
                "/api/repos",
                json={"repo_path": path},
                headers={"X-User-Id": "alice"},
            ).status_code
            == 201
        )
        # 同一用户重复注册同一路径 → 409；不同用户可以注册同一路径（各自隔离索引）
        assert (
            client.post(
                "/api/repos",
                json={"repo_path": path},
                headers={"X-User-Id": "alice"},
            ).status_code
            == 409
        )
        assert (
            client.post(
                "/api/repos",
                json={"repo_path": path},
                headers={"X-User-Id": "bob"},
            ).status_code
            == 201
        )


def test_invalid_path_rejected(tmp_path) -> None:
    with _make_client() as client:
        response = client.post(
            "/api/repos",
            json={"repo_path": str(tmp_path / "not-exists")},
            headers={"X-User-Id": "alice"},
        )
        assert response.status_code == 400


def test_delete_repo_by_owner(tmp_path) -> None:
    with _make_client() as client:
        repo = client.post(
            "/api/repos",
            json={"repo_path": _make_fake_repo(tmp_path, "del")},
            headers={"X-User-Id": "alice"},
        ).json()
        assert (
            client.delete(f"/api/repos/{repo['id']}", headers={"X-User-Id": "alice"}).status_code
            == 204
        )
        assert (
            client.get(f"/api/repos/{repo['id']}", headers={"X-User-Id": "alice"}).status_code
            == 404
        )


def test_delete_repo_enqueues_cleanup_job(tmp_path) -> None:
    """企业式删除：解除关联时登记 cleanup job（不阻塞外部清理），不产生孤儿无标记。"""
    repo_store = InMemoryRepoStore()
    job_store = InMemoryJobStore()
    dispatched: list[str] = []
    knowledge = KnowledgeService(
        repo_store=repo_store,
        embedding=MockEmbeddingProvider(dim=8),
        knowledge_root=tmp_path / "knowledge",
        job_store=job_store,
        auto_index_on_register=False,
        dispatcher_cleanup=lambda job_id: dispatched.append(job_id),
    )
    with TestClient(
        create_app(
            store=InMemoryTaskStore(),
            conversation_store=InMemoryConversationStore(),
            repo_store=repo_store,
            knowledge_service=knowledge,
            supervisor_factory=lambda: build_supervisor(
                agents=default_agents(), router=RuleIntentRouter()
            ),
        )
    ) as client:
        repo = client.post(
            "/api/repos",
            json={"repo_path": _make_fake_repo(tmp_path, "async-del")},
            headers={"X-User-Id": "alice"},
        ).json()

        assert (
            client.delete(
                f"/api/repos/{repo['id']}", headers={"X-User-Id": "alice"}
            ).status_code
            == 204
        )
        assert repo_store.get(repo["id"]) is None  # 归属已解除
        jobs = [
            job
            for job in job_store.list_by_status(JobStatus.QUEUED)
            if job.kind == "cleanup" and job.repo_id == repo["id"]
        ]
        assert len(jobs) == 1
        assert dispatched == [jobs[0].id]  # 已投递给消费者
