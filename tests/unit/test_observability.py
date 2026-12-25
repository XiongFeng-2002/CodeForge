"""E1/E2：LLM 遥测 + /metrics 聚合。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from backend.agents.intent import RuleIntentRouter
from backend.agents.stubs import default_agents
from backend.agents.supervisor import build_supervisor
from backend.api.app import create_app
from backend.db.conversation_store import InMemoryConversationStore
from backend.db.store import InMemoryTaskStore
from backend.harness.task import Task, TaskStatus, TaskType
from backend.knowledge.repo_store import InMemoryRepoStore
from backend.llm import telemetry
from backend.llm.telemetry import LLMCallRecord


def test_telemetry_begin_record_drain_end() -> None:
    token = telemetry.begin("task-x")
    telemetry.record(
        LLMCallRecord(
            model="qwen",
            kind="generate",
            prompt_tokens=10,
            completion_tokens=20,
        )
    )
    assert telemetry.current_task_id() == "task-x"
    records = telemetry.drain()
    assert len(records) == 1
    assert records[0].model == "qwen"
    assert telemetry.drain() == []
    telemetry.end(token)
    assert telemetry.current_task_id() is None


def _make_metrics_client() -> TestClient:
    store = InMemoryTaskStore()
    task = Task(type=TaskType.ASSISTANT, user_id="alice")
    task.transition(TaskStatus.RUNNING)
    task.transition(TaskStatus.SUCCESS)
    task.request = {"message": "hi"}
    task.result = {"agent": "assistant", "answer": "hello"}
    store.create(task)
    return TestClient(
        create_app(
            store=store,
            conversation_store=InMemoryConversationStore(),
            repo_store=InMemoryRepoStore(),
            supervisor_factory=lambda: build_supervisor(
                agents=default_agents(), router=RuleIntentRouter()
            ),
        )
    )


def test_metrics_exposes_task_and_llm_counters() -> None:
    with _make_metrics_client() as client:
        text = client.get("/metrics").text
        task_line = next(
            line
            for line in text.splitlines()
            if line.startswith("codeforge_tasks_total{")
        )
        assert (
            task_line
            == 'codeforge_tasks_total{type="ASSISTANT",status="SUCCESS"} 1'
        )
        assert "codeforge_llm_calls_total 0" in text


def test_metrics_exposes_sandbox_isolation_state() -> None:
    """沙箱隔离状态必须可见：注入 supervisor 时没有真实沙箱，报 unknown/0。"""
    with _make_metrics_client() as client:
        text = client.get("/metrics").text
        line = next(
            line
            for line in text.splitlines()
            if line.startswith("codeforge_sandbox_isolated{")
        )
        assert 'backend="unknown"' in line
        assert line.endswith(" 0")
        assert "codeforge_memory_writes_total 0" in text
