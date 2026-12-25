"""短期记忆窗口：最近轮次原文按位置注入（不靠检索）的会话连续性测试。

角色分层后，历史不再拍平进最后一条 user 消息，而是按真实 user/assistant
角色交替注入；因此这里改为捕获发给 LLM 的 messages 来断言注入契约。
"""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from backend.agents.assistant import graph as assistant_graph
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


def _wait_for_terminal(client: TestClient, task_id: str, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(f"/api/tasks/{task_id}").json()
        if body["status"] in {"SUCCESS", "FAILED"}:
            return body
        time.sleep(0.05)
    raise AssertionError(f"任务 {task_id} 未结束")


def test_recent_turns_are_injected_by_position(tmp_path, monkeypatch) -> None:
    captured: list[list[dict]] = []

    class RecordingLLM:
        """记录每次调用收到的 messages，并按最后一条用户内容回显。"""

        def _render(self, messages: list[dict]) -> str:
            captured.append(list(messages))
            history = [
                item["content"]
                for item in messages
                if item["role"] in {"user", "assistant"}
            ]
            return "[mock] " + " | ".join(history)

        def generate(self, messages):
            return self._render(messages)

        def stream(self, messages):
            yield self._render(messages)

        def generate_with_tools(self, messages, tools):
            return {"content": self._render(messages), "tool_calls": []}

    monkeypatch.setattr(
        assistant_graph, "create_llm_provider", lambda: RecordingLLM()
    )

    store = InMemoryTaskStore()
    repo_store = InMemoryRepoStore()
    knowledge = KnowledgeService(
        repo_store=repo_store,
        embedding=MockEmbeddingProvider(dim=8),
        reranker=MockReranker(),
        knowledge_root=tmp_path / "knowledge",
        auto_index_on_register=False,
    )
    memory_store = InMemoryMemoryStore()
    memory_service = MemoryService(memory_store, repo_store)
    app = create_app(
        store=store,
        conversation_store=InMemoryConversationStore(),
        repo_store=repo_store,
        supervisor_factory=lambda: build_supervisor(
            agents=real_agents(
                knowledge_service=knowledge,
                repo_store=repo_store,
                memory_service=memory_service,
                task_store=store,
            ),
            router=RuleIntentRouter(),
        ),
        knowledge_service=knowledge,
        memory_service=memory_service,
    )

    with TestClient(app) as client:
        conversation = client.post("/api/conversations", json={}).json()
        first = client.post(
            f"/api/conversations/{conversation['id']}/messages",
            json={"message": "解释一下 retry 函数做了什么"},
        ).json()
        _wait_for_terminal(client, first["id"])

        second = client.post(
            f"/api/conversations/{conversation['id']}/messages",
            json={"message": "那它的错误处理是怎么设计的呢"},
        ).json()
        finished = _wait_for_terminal(client, second["id"])

        assert finished["status"] == "SUCCESS"
        answer = finished["result"]["answer"]
        # 回显内容包含本轮问题与历史消息
        assert "解释一下 retry 函数做了什么" in answer
        assert "那它的错误处理是怎么设计的呢" in answer

    # 第一轮没有历史：仍然只有 system + user 两条
    assert [item["role"] for item in captured[0]] == ["system", "user"]

    # 第二轮：system → 历史(user/assistant 交替) → 当前 user
    last_roles = [item["role"] for item in captured[-1]]
    assert last_roles[0] == "system"
    assert last_roles[-1] == "user"
    assert last_roles[1:-1] == ["user", "assistant"]
    history_user = captured[-1][1]
    assert history_user["role"] == "user"
    assert "解释一下 retry 函数做了什么" in history_user["content"]
    assert captured[-1][2]["role"] == "assistant"
    # 历史不再落在不可信资料块里
    assert "<untrusted_data>" not in history_user["content"]
