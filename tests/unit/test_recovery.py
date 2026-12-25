"""断点恢复测试：interrupt → WAITING_HUMAN → resume；业务库滞后 checkpoint 的崩溃恢复。"""

from __future__ import annotations

import time

from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, StateGraph
from langgraph.types import interrupt

from backend.agents.supervisor import SupervisorState
from backend.api.app import create_app
from backend.api.runner import TaskRunner
from backend.db.conversation_store import InMemoryConversationStore
from backend.db.store import InMemoryTaskStore, TaskEventBus
from backend.harness.task import Task, TaskStatus, TaskType
from backend.knowledge.repo_store import InMemoryRepoStore


def _build_review_supervisor(checkpointer):
    """单节点图：request.metadata.approve 为真时 interrupt（模拟审批），否则直接成功。"""

    def review_node(state: SupervisorState) -> dict:
        request = state.get("task", {}).get("request", {})
        if not (request.get("metadata") or {}).get("approve"):
            return {"status": "SUCCESS", "result": {"agent": "assistant", "answer": "无需审批"}}
        decision = interrupt({"action": "review_candidate_patch", "patch": "..."})
        return {"status": "SUCCESS", "result": {"agent": "verify", "decision": decision}}

    graph = StateGraph(SupervisorState)
    graph.add_node("review", review_node)
    graph.set_entry_point("review")
    graph.add_edge("review", END)
    return graph.compile(checkpointer=checkpointer)


def _wait_status(store: InMemoryTaskStore, task_id: str, status: TaskStatus, timeout: float = 8.0) -> Task:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        task = store.get(task_id)
        if task is not None and task.status is status:
            return task
        time.sleep(0.05)
    raise AssertionError(f"任务 {task_id} 未在 {timeout}s 内到达 {status}")


def test_interrupt_sets_waiting_human_then_resume() -> None:
    checkpointer = InMemorySaver()
    supervisor = _build_review_supervisor(checkpointer)
    store = InMemoryTaskStore()
    runner = TaskRunner(store, TaskEventBus(), lambda: supervisor)

    task = Task(type=TaskType.VERIFY, request={"message": "审批补丁", "metadata": {"approve": True}})
    store.create(task)

    # 第一轮：图内 interrupt → 任务挂起 WAITING_HUMAN（不判失败）
    runner.run(task)
    assert task.status is TaskStatus.WAITING_HUMAN
    assert any(event.type == "task_waiting_human" for event in task.events)

    # 恢复：用户回复 → 从同一中断点继续 → SUCCESS
    runner.recover(task, resume_value={"decision": "approve"})
    finished = _wait_status(store, task.id, TaskStatus.SUCCESS)
    assert finished.result == {"agent": "verify", "decision": {"decision": "approve"}}
    assert any(event.type == "task_completed" for event in finished.events)


def test_business_row_behind_checkpoint_recovered() -> None:
    """模拟：图已执行完（checkpoint 在 END），业务库还没更新（任务仍 RUNNING）。"""
    checkpointer = InMemorySaver()

    def ok_node(state: SupervisorState) -> dict:
        return {"status": "SUCCESS", "result": {"agent": "build", "stub": True}}

    graph = StateGraph(SupervisorState)
    graph.add_node("ok", ok_node)
    graph.set_entry_point("ok")
    graph.add_edge("ok", END)
    supervisor = graph.compile(checkpointer=checkpointer)

    # 先完整跑一遍，留下 END 处的 checkpoint
    supervisor.invoke(
        {"task": {"id": "t1", "request": {}}, "events": [], "handoff_count": 0, "max_handoffs": 3},
        config={"configurable": {"thread_id": "t1"}},
    )

    # 业务库滞后：任务仍是 RUNNING（模拟崩溃发生在业务落库前）
    store = InMemoryTaskStore()
    task = Task(id="t1", type=TaskType.BUILD, request={}, status=TaskStatus.RUNNING)
    store.create(task)
    runner = TaskRunner(store, TaskEventBus(), lambda: supervisor)

    runner.recover(task)  # resume_value=None → invoke(None) 从 checkpoint 继续
    finished = _wait_status(store, "t1", TaskStatus.SUCCESS)
    assert finished.result == {"agent": "build", "stub": True}


def test_resume_endpoint_flow() -> None:
    checkpointer = InMemorySaver()
    store = InMemoryTaskStore()
    supervisor = _build_review_supervisor(checkpointer)

    with TestClient(
        create_app(
            store=store,
            conversation_store=InMemoryConversationStore(),
            repo_store=InMemoryRepoStore(),
            checkpointer=checkpointer,
            supervisor_factory=lambda: supervisor,
        )
    ) as client:
        created = client.post(
            "/api/tasks",
            json={
                "message": "帮我验证这个补丁",
                "task_type_hint": "VERIFY",
                "metadata": {"approve": True},
            },
        ).json()

        waiting = _wait_status(store, created["id"], TaskStatus.WAITING_HUMAN)
        assert waiting.status is TaskStatus.WAITING_HUMAN

        # 非 WAITING_HUMAN 状态不可 resume
        done_task = client.post(
            "/api/tasks", json={"message": "简单任务", "task_type_hint": "ASSISTANT"}
        ).json()
        time.sleep(0.5)
        assert (
            client.post(
                f"/api/tasks/{done_task['id']}/resume",
                json={"reply": {"decision": "approve"}},
            ).status_code
            == 409
        )

        # 正常 resume
        response = client.post(
            f"/api/tasks/{created['id']}/resume",
            json={"reply": {"decision": "approve"}},
        )
        assert response.status_code == 200
        finished = _wait_status(store, created["id"], TaskStatus.SUCCESS)
        assert finished.result["decision"] == {"decision": "approve"}


def test_resume_requires_owner() -> None:
    checkpointer = InMemorySaver()
    store = InMemoryTaskStore()
    supervisor = _build_review_supervisor(checkpointer)

    with TestClient(
        create_app(
            store=store,
            conversation_store=InMemoryConversationStore(),
            repo_store=InMemoryRepoStore(),
            checkpointer=checkpointer,
            supervisor_factory=lambda: supervisor,
        )
    ) as client:
        created = client.post(
            "/api/tasks",
            json={"message": "审批补丁", "metadata": {"approve": True}},
            headers={"X-User-Id": "alice"},
        ).json()
        _wait_status(store, created["id"], TaskStatus.WAITING_HUMAN)
        assert (
            client.post(
                f"/api/tasks/{created['id']}/resume",
                json={"reply": {"decision": "approve"}},
                headers={"X-User-Id": "bob"},
            ).status_code
            == 403
        )
