"""Assistant Worker：仓库知识检索 + 带证据回答（接地 / 隔离 / 降级路径）。"""

from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

from backend.agents.intent import RuleIntentRouter
from backend.agents.stubs import real_agents
from backend.agents.supervisor import build_supervisor
from backend.api.app import create_app
from backend.db.conversation_store import InMemoryConversationStore
from backend.db.store import InMemoryTaskStore
from backend.knowledge.embedding import MockEmbeddingProvider
from backend.knowledge.repo_store import InMemoryRepoStore
from backend.knowledge.retrieval.rerank import MockReranker
from backend.knowledge.service import KnowledgeService
from backend.memory.service import MemoryService
from backend.memory.store import InMemoryMemoryStore


def _make_client(
    tmp_path: Path,
    memory_store: InMemoryMemoryStore | None = None,
) -> tuple[TestClient, InMemoryRepoStore]:
    repo_store = InMemoryRepoStore()
    knowledge = KnowledgeService(
        repo_store=repo_store,
        embedding=MockEmbeddingProvider(dim=8),
        reranker=MockReranker(),
        knowledge_root=tmp_path / "knowledge",
        auto_index_on_register=False,
    )
    memory_service = (
        MemoryService(memory_store, repo_store) if memory_store is not None else None
    )
    app = create_app(
        store=InMemoryTaskStore(),
        conversation_store=InMemoryConversationStore(),
        repo_store=repo_store,
        supervisor_factory=lambda: build_supervisor(
            agents=real_agents(
                knowledge_service=knowledge,
                repo_store=repo_store,
                memory_service=memory_service,
            ),
            router=RuleIntentRouter(),
        ),
        knowledge_service=knowledge,
        memory_service=memory_service,
    )
    return TestClient(app), repo_store


def _make_repo_root(tmp_path: Path, name: str = "repo") -> str:
    root = tmp_path / name
    root.mkdir()
    (root / "main.py").write_text(
        "def greet(name):\n    return f'hello {name}'\n\n"
        "def add(a, b):\n    return a + b\n",
        encoding="utf-8",
    )
    (root / "README.md").write_text("# demo repo\n", encoding="utf-8")
    return str(root.resolve())


def _register_and_index(client: TestClient, repo_path: str) -> dict:
    repo = client.post(
        "/api/repos",
        json={"repo_path": repo_path},
        headers={"X-User-Id": "alice"},
    ).json()
    response = client.post(
        f"/api/repos/{repo['id']}/index",
        params={"wait": "true"},
        headers={"X-User-Id": "alice"},
    )
    assert response.status_code == 200
    return repo


def _wait_for_terminal(
    client: TestClient,
    task_id: str,
    user_id: str = "alice",
    timeout: float = 8.0,
) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(
            f"/api/tasks/{task_id}", headers={"X-User-Id": user_id}
        ).json()
        if body["status"] in {"SUCCESS", "FAILED"}:
            return body
        time.sleep(0.05)
    raise AssertionError(f"任务 {task_id} 未在 {timeout}s 内结束")


def test_assistant_answers_with_repo_evidence(tmp_path) -> None:
    client, _ = _make_client(tmp_path)
    with client:
        repo = _register_and_index(client, _make_repo_root(tmp_path))

        created = client.post(
            "/api/tasks",
            json={
                "message": "解释一下 greet 函数做了什么",
                "repo_path": repo["repo_path"],
            },
            headers={"X-User-Id": "alice"},
        ).json()
        finished = _wait_for_terminal(client, created["id"])

        assert finished["status"] == "SUCCESS"
        result = finished["result"]
        assert result["agent"] == "assistant"
        assert result["grounded"] is True
        assert result["evidence"]
        assert result["evidence"][0]["rel_path"] == "main.py"
        assert result["repo"]["id"] == repo["id"]
        # mock LLM 会回显带【检索证据】的用户上下文
        assert "检索证据" in result["answer"]

        retrieved = [e for e in finished["events"] if e["type"] == "assistant_retrieved"]
        assert retrieved and retrieved[0]["payload"]["evidence_count"] > 0


def test_assistant_answers_general_question_without_repo(tmp_path) -> None:
    client, _ = _make_client(tmp_path)
    with client:
        created = client.post(
            "/api/tasks",
            json={"message": "介绍一下 LangGraph 的用途"},
            headers={"X-User-Id": "alice"},
        ).json()
        finished = _wait_for_terminal(client, created["id"])

        assert finished["status"] == "SUCCESS"
        result = finished["result"]
        assert result["agent"] == "assistant"
        assert result["grounded"] is False
        assert result["evidence"] == []
        assert result["answer"]


def test_assistant_rejects_unregistered_repo_path(tmp_path) -> None:
    client, _ = _make_client(tmp_path)
    with client:
        unregistered = str((tmp_path / "ghost").resolve())
        created = client.post(
            "/api/tasks",
            json={"message": "这个项目怎么用", "repo_path": unregistered},
            headers={"X-User-Id": "alice"},
        ).json()
        finished = _wait_for_terminal(client, created["id"])

        assert finished["status"] == "SUCCESS"
        result = finished["result"]
        assert result["grounded"] is False
        assert result["evidence"] == []
        assert "未找到路径" in result["answer"]


def test_assistant_waits_for_repo_index(tmp_path) -> None:
    client, _ = _make_client(tmp_path)
    with client:
        repo = client.post(
            "/api/repos",
            json={"repo_path": _make_repo_root(tmp_path, "pending")},
            headers={"X-User-Id": "alice"},
        ).json()
        created = client.post(
            "/api/tasks",
            json={"message": "这个项目怎么用", "repo_path": repo["repo_path"]},
            headers={"X-User-Id": "alice"},
        ).json()
        finished = _wait_for_terminal(client, created["id"])

        assert finished["status"] == "SUCCESS"
        result = finished["result"]
        assert result["grounded"] is False
        assert "尚未可检索" in result["answer"]


def test_assistant_knowledge_isolation_between_users(tmp_path) -> None:
    client, _ = _make_client(tmp_path)
    with client:
        repo = _register_and_index(client, _make_repo_root(tmp_path, "private"))

        created = client.post(
            "/api/tasks",
            json={"message": "解释一下 greet 函数", "repo_path": repo["repo_path"]},
            headers={"X-User-Id": "bob"},
        ).json()
        finished = _wait_for_terminal(client, created["id"], user_id="bob")

        assert finished["status"] == "SUCCESS"
        result = finished["result"]
        assert result["grounded"] is False
        assert result["evidence"] == []
        assert "未找到路径" in result["answer"]


def test_assistant_recalls_user_profile_without_repo(tmp_path) -> None:
    client, _ = _make_client(tmp_path, InMemoryMemoryStore())
    with client:
        client.post(
            "/api/memory/entries",
            json={"topic": "comment_style", "content": "代码注释要写中文注释"},
            headers={"X-User-Id": "alice"},
        )
        created = client.post(
            "/api/tasks",
            json={"message": "我写代码注释喜欢用什么语言？"},
            headers={"X-User-Id": "alice"},
        ).json()
        finished = _wait_for_terminal(client, created["id"])

        assert finished["status"] == "SUCCESS"
        result = finished["result"]
        assert result["agent"] == "assistant"
        assert result["grounded"] is True
        assert result["memory"]
        assert result["memory"][0]["kind"] == "profile"
        assert "历史记忆" in result["answer"]
