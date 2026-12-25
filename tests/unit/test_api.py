"""API 入口测试：创建任务 / 查询 / 事件流。"""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from backend.agents.intent import RuleIntentRouter
from backend.agents.stubs import default_agents
from backend.agents.supervisor import build_supervisor
from backend.api.app import create_app
from backend.db.conversation_store import InMemoryConversationStore
from backend.db.store import InMemoryTaskStore
from backend.knowledge.repo_store import InMemoryRepoStore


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


def _wait_for_terminal(client: TestClient, task_id: str, timeout: float = 8.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/tasks/{task_id}")
        assert response.status_code == 200
        body = response.json()
        if body["status"] in {"SUCCESS", "FAILED"}:
            return body
        time.sleep(0.05)
    raise AssertionError(f"任务 {task_id} 未在 {timeout}s 内结束")


def test_health() -> None:
    with _make_client() as client:
        assert client.get("/health").json() == {"status": "ok"}


def test_create_and_run_assistant_task() -> None:
    with _make_client() as client:
        response = client.post("/api/tasks", json={"message": "这个项目是做什么的？"})
        assert response.status_code == 201
        body = response.json()
        assert body["type"] == "ASSISTANT"
        assert body["status"] in {"PENDING", "RUNNING", "SUCCESS"}

        finished = _wait_for_terminal(client, body["id"])
        assert finished["status"] == "SUCCESS"
        assert finished["result"]["agent"] == "assistant"
        event_types = [event["type"] for event in finished["events"]]
        assert "task_created" in event_types
        assert "task_started" in event_types
        assert "agent_started" in event_types
        assert "task_completed" in event_types


def test_create_error_task_routes_to_verify() -> None:
    with _make_client() as client:
        response = client.post("/api/tasks", json={"message": "程序报错了，帮我排查修复"})
        body = response.json()
        assert body["type"] == "VERIFY"

        finished = _wait_for_terminal(client, body["id"])
        assert finished["result"]["agent"] == "verify"


def test_task_type_hint_override() -> None:
    with _make_client() as client:
        response = client.post(
            "/api/tasks", json={"message": "你好", "task_type_hint": "BUILD"}
        )
        body = response.json()
        assert body["type"] == "BUILD"
        finished = _wait_for_terminal(client, body["id"])
        assert finished["result"]["agent"] == "build"


def test_unknown_task_returns_404() -> None:
    with _make_client() as client:
        assert client.get("/api/tasks/does-not-exist").status_code == 404


def test_sse_stream_replays_and_terminates() -> None:
    with _make_client() as client:
        created = client.post("/api/tasks", json={"message": "介绍一下这个平台"}).json()
        _wait_for_terminal(client, created["id"])

        with client.stream("GET", f"/api/tasks/{created['id']}/events") as response:
            assert response.status_code == 200
            assert "text/event-stream" in response.headers["content-type"]
            lines = [line for line in response.iter_lines()]
        joined = "\n".join(lines)
        assert "event: task_created" in joined
        assert "event: task_completed" in joined
