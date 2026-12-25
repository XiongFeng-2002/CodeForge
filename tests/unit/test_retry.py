"""验证失败自动重试：verify 失败移交 build 带证据修复 → 重验（≤3 次）。"""

from __future__ import annotations

import time

from langgraph.checkpoint.memory import InMemorySaver

from backend.agents.intent import RuleIntentRouter
from backend.agents.stubs import real_agents
from backend.agents.supervisor import SupervisorState, build_supervisor
from backend.agents.verify.graph import verify_graph
from backend.api.runner import TaskRunner
from backend.db.store import InMemoryTaskStore, TaskEventBus
from backend.harness.task import Task, TaskStatus, TaskType
from backend.workspace.manager import WorkspaceManager


def _broken_main() -> str:
    """语法错误文件：L0 烟测（py_compile）必失败，作为真实失败信号。"""
    return "=== FILE: main.py ===\ndef run(:\n    pass\n"


def _with_run_main() -> str:
    return "=== FILE: main.py ===\ndef run():\n    return 'ok'\n"


class _ScriptedBuildLLM:
    """按轮次返回固定响应的 build LLM，模拟"先失败、修复后通过 / 一直失败"。"""

    def __init__(self, responses: list[str]) -> None:
        self._responses = responses
        self.calls = 0

    def generate(self, messages) -> str:
        text = self._responses[min(self.calls, len(self._responses) - 1)]
        self.calls += 1
        return text


def _build_env(tmp_path, build_responses: list[str], monkeypatch):
    import backend.agents.build.graph as build_graph_module

    workspace = WorkspaceManager(tmp_path / "ws")
    scripted = _ScriptedBuildLLM(build_responses)
    monkeypatch.setattr(build_graph_module, "create_llm_provider", lambda: scripted)
    supervisor = build_supervisor(
        agents=real_agents(workspace),
        router=RuleIntentRouter(),
        checkpointer=InMemorySaver(),
        max_handoffs=6,
    )
    store = InMemoryTaskStore()
    runner = TaskRunner(store, TaskEventBus(), lambda: supervisor, max_handoffs=6)
    return workspace, supervisor, scripted, runner, store


def _run_to_terminal(runner, store, task: Task) -> Task:
    store.create(task)
    runner.run(task)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        current = store.get(task.id)
        if current.status in {TaskStatus.SUCCESS, TaskStatus.FAILED}:
            return current
        time.sleep(0.05)
    raise AssertionError(f"任务未结束: {task.status}")


def test_verify_failure_hands_back_to_build(tmp_path) -> None:
    """Verify 失败应移交 build 并携带证据（attempt=1）。"""
    workspace = WorkspaceManager(tmp_path / "ws")
    graph = verify_graph(workspace)
    state: SupervisorState = {
        "task": {"id": "t1", "user_id": "u1", "request": {"message": "天气脚本"}},
        "events": [],
        "handoff_count": 0,
        "max_handoffs": 6,
        "current_agent": "verify",
        "status": None,
        "result": None,
        "error": None,
        "handoff": None,
        "worker_state": {
            "handoff_context": {
                "target": "verify",
                "reason": "实现完成",
                "context": {
                    "workspace": str(workspace.path("u1", "t1")),
                    "files": ["main.py"],
                    "message": "天气脚本",
                    "user_id": "u1",
                    "task_id": "t1",
                    "attempt": 0,
                },
            }
        },
    }
    # 空工作区：pytest 无法 import main → 必失败
    result = graph.invoke(state)
    assert result["status"] is None  # 失败带 handoff（移交 build），终态由 supervisor 推进
    assert result["handoff"]["target"] == "build"
    assert result["handoff"]["context"]["attempt"] == 1
    assert result["handoff"]["context"]["evidence"]["passed"] is False
    smoke_events = [event for event in result["events"] if event["type"] == "verify_smoke"]
    assert smoke_events and smoke_events[0]["payload"]["sandbox"] == "local"


def test_success_after_one_retry(tmp_path, monkeypatch) -> None:
    """第一轮代码没过测试 → build 带证据修复 → 第二轮通过。"""
    _workspace, _supervisor, scripted, runner, store = _build_env(
        tmp_path, [_broken_main(), _with_run_main()], monkeypatch
    )

    task = Task(
        type=TaskType.BUILD,
        user_id="u1",
        request={"message": "帮我实现一个天气提醒脚本", "task_type_hint": "build"},
    )
    finished = _run_to_terminal(runner, store, task)

    assert finished.status is TaskStatus.SUCCESS
    assert scripted.calls == 2  # build 跑了两轮（首次 + 一次修复）
    event_types = [event.type for event in finished.events]
    assert event_types.count("verify_failed") == 1
    assert event_types.count("verify_passed") == 1
    assert event_types.count("handoff") >= 1
    # 第二轮 build 携带了重试标记
    generated = [e for e in finished.events if e.type == "build_generated"]
    assert generated[1].payload.get("retry") is True


def test_exhaust_after_three_verify_attempts(tmp_path, monkeypatch) -> None:
    """一直失败 → 3 次验证后最终 FAILED，带完整证据。"""
    _workspace, _supervisor, scripted, runner, store = _build_env(
        tmp_path, [_broken_main(), _broken_main(), _broken_main()], monkeypatch
    )

    task = Task(
        type=TaskType.BUILD,
        user_id="u1",
        request={"message": "帮我实现一个天气提醒脚本", "task_type_hint": "build"},
    )
    finished = _run_to_terminal(runner, store, task)

    assert finished.status is TaskStatus.FAILED
    assert scripted.calls == 3  # build 修复了 3 次
    event_types = [event.type for event in finished.events]
    assert event_types.count("verify_failed") == 3
    assert "verify_passed" not in event_types
    assert finished.result["agent"] == "verify"
    assert finished.result["report"]["passed"] is False
