"""真实 Worker 闭环测试：Build（mock LLM 生成）→ Verify（写测试 + 本地 pytest）→ 证据报告。"""

from __future__ import annotations

from langgraph.checkpoint.memory import InMemorySaver

from backend.agents.intent import RuleIntentRouter
from backend.agents.stubs import real_agents
from backend.agents.supervisor import build_supervisor
from backend.api.runner import TaskRunner
from backend.db.store import InMemoryTaskStore, TaskEventBus
from backend.harness.task import Task, TaskStatus, TaskType
from backend.workspace.manager import WorkspaceManager


def test_parse_strips_markdown_fence() -> None:
    from backend.agents.files import parse_file_blocks

    text = (
        "=== FILE: main.py ===\n"
        "```python\n"
        "def run():\n"
        "    return 1\n"
        "```\n"
        "=== FILE: README.md ===\n"
        "# demo\n"
    )
    files = parse_file_blocks(text)
    assert files == [
        ("main.py", "def run():\n    return 1"),
        ("README.md", "# demo"),
    ]


def test_build_then_verify_loop(tmp_path) -> None:
    workspace = WorkspaceManager(tmp_path / "ws")
    supervisor = build_supervisor(
        agents=real_agents(workspace),
        router=RuleIntentRouter(),
        checkpointer=InMemorySaver(),
    )
    store = InMemoryTaskStore()
    runner = TaskRunner(store, TaskEventBus(), lambda: supervisor)

    task = Task(
        type=TaskType.BUILD,
        user_id="u1",
        request={"message": "帮我实现一个天气提醒脚本"},
    )
    store.create(task)
    runner.run(task)

    assert task.status is TaskStatus.SUCCESS
    assert task.result["agent"] == "verify"  # 最终证据来自独立验证
    assert task.result["report"]["passed"] is True
    # 执行审计：每步都有 agent / 耗时 / 事件数
    assert task.audit
    assert all(
        entry.get("agent") and entry.get("duration_ms") is not None
        for entry in task.audit
    )
    assert any(entry["agent"] == "build" for entry in task.audit)
    assert any(entry["agent"] == "verify" for entry in task.audit)

    workdir = workspace.path("u1", task.id)
    assert (workdir / "main.py").exists()

    # 移交事件存在：build → verify
    event_types = [event.type for event in task.events]
    assert "build_generated" in event_types
    assert "handoff" in event_types
    assert "verify_smoke" in event_types
    assert "verify_passed" in event_types
    assert "verify_passed" in event_types


def test_verify_reports_failure_when_tests_fail(tmp_path) -> None:
    """兜底验证：工作区无产物时，验证失败并携带证据，而不是假装成功。"""
    workspace = WorkspaceManager(tmp_path / "ws")
    supervisor = build_supervisor(
        agents=real_agents(workspace),
        router=RuleIntentRouter(),
        checkpointer=InMemorySaver(),
    )
    store = InMemoryTaskStore()
    runner = TaskRunner(store, TaskEventBus(), lambda: supervisor)

    task = Task(
        type=TaskType.VERIFY,
        user_id="u1",
        request={"message": "帮我验证一个不存在的项目"},
    )
    store.create(task)
    runner.run(task)

    assert task.status is TaskStatus.FAILED
    assert task.result["agent"] == "verify"
    assert task.result["report"]["passed"] is False
    assert "verify_failed" in [event.type for event in task.events]
