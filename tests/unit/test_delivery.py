"""交付交互测试：验证通过 → WAITING_HUMAN → resume（打包/复制/不交付/非法）+ 缓存清理。"""

from __future__ import annotations

import time
import zipfile
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from backend.agents.intent import RuleIntentRouter
from backend.agents.stubs import real_agents
from backend.agents.supervisor import build_supervisor
from backend.api.runner import TaskRunner
from backend.db.store import InMemoryTaskStore, TaskEventBus
from backend.harness.task import Task, TaskStatus, TaskType
from backend.workspace.delivery import DeliveryService
from backend.workspace.manager import WorkspaceManager


def _build_env(tmp_path):
    # 工作区与交付服务共用同一个 root（与生产一致），交付后的清理才有权限校验意义
    workspace = WorkspaceManager(tmp_path / "ws")
    delivery = DeliveryService(tmp_path / "ws")
    supervisor = build_supervisor(
        agents=real_agents(workspace),
        router=RuleIntentRouter(),
        checkpointer=InMemorySaver(),
        delivery=delivery,
    )
    store = InMemoryTaskStore()
    runner = TaskRunner(store, TaskEventBus(), lambda: supervisor)
    return workspace, delivery, runner, store


def _run_build_to_delivery(runner, store, task: Task) -> Task:
    store.create(task)
    runner.run(task)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        current = store.get(task.id)
        if current.status is TaskStatus.WAITING_HUMAN:
            return current
        time.sleep(0.05)
    raise AssertionError(f"任务未进入交付交互: {task.status}")


def _resume(store, runner, task_id: str, reply: dict) -> Task:
    task = store.get(task_id)
    runner.recover(task, resume_value=reply)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        current = store.get(task_id)
        if current.status in {TaskStatus.SUCCESS, TaskStatus.FAILED}:
            return current
        time.sleep(0.05)
    raise AssertionError("任务未在恢复后结束")


def test_build_waits_for_delivery_choice(tmp_path) -> None:
    _workspace, _delivery, runner, store = _build_env(tmp_path)
    task = Task(type=TaskType.BUILD, user_id="u1", request={"message": "帮我实现一个天气提醒脚本"})
    waiting = _run_build_to_delivery(runner, store, task)

    assert waiting.status is TaskStatus.WAITING_HUMAN
    assert any(event.type == "verify_passed" for event in waiting.events)
    delivery_events = [e for e in waiting.events if e.type == "task_waiting_human"]
    assert delivery_events
    assert delivery_events[-1].payload.get("action") == "delivery_request"


def test_workspace_survives_until_delivery_decision(tmp_path) -> None:
    """等待用户确认期间必须保留工作区（用户要看预览、要确认）。"""
    workspace, _delivery, runner, store = _build_env(tmp_path)
    task = Task(type=TaskType.BUILD, user_id="u1", request={"message": "帮我实现一个天气提醒脚本"})
    _run_build_to_delivery(runner, store, task)
    assert workspace.path("u1", task.id).joinpath("main.py").exists()


def test_delivery_copy_to_specified_path_then_cleans_workspace(tmp_path) -> None:
    _workspace, _delivery, runner, store = _build_env(tmp_path)
    task = Task(type=TaskType.BUILD, user_id="u1", request={"message": "帮我实现一个天气提醒脚本"})
    _run_build_to_delivery(runner, store, task)

    workspace_path = _workspace.path("u1", task.id)
    target = tmp_path / "myapps" / "weather"
    finished = _resume(store, runner, task.id, {"mode": "path", "target_path": str(target)})
    assert finished.status is TaskStatus.SUCCESS
    assert finished.result["delivery"]["mode"] == "path"
    assert target.joinpath("main.py").exists()
    assert target.joinpath("README.md").exists()
    # 交付完成即清理临时工作区
    assert not workspace_path.exists()
    assert any(event.type == "workspace_cleaned" for event in finished.events)


def test_delivery_package_zip_then_cleans_workspace(tmp_path) -> None:
    workspace, _delivery, runner, store = _build_env(tmp_path)
    task = Task(type=TaskType.BUILD, user_id="u1", request={"message": "帮我实现一个天气提醒脚本"})
    _run_build_to_delivery(runner, store, task)

    workspace_path = workspace.path("u1", task.id)
    finished = _resume(store, runner, task.id, {"mode": "package"})
    assert finished.status is TaskStatus.SUCCESS
    package_path = finished.result["delivery"]["path"]
    with zipfile.ZipFile(package_path) as archive:
        names = archive.namelist()
    assert "main.py" in names
    assert "README.md" in names
    assert not any("__pycache__" in name for name in names)
    assert Path(package_path).exists()  # 打包产物保留
    assert not workspace_path.exists()  # 临时工作区清理


def test_delivery_skip_means_no_delivery_and_cleanup(tmp_path) -> None:
    """跳过 = 不交付 = 删除临时目录的直接信号。"""
    workspace, _delivery, runner, store = _build_env(tmp_path)
    task = Task(type=TaskType.BUILD, user_id="u1", request={"message": "帮我实现一个天气提醒脚本"})
    _run_build_to_delivery(runner, store, task)

    workspace_path = workspace.path("u1", task.id)
    finished = _resume(store, runner, task.id, {"mode": "skip"})
    assert finished.status is TaskStatus.SUCCESS
    assert finished.result["delivery"] == {"mode": "skip", "path": ""}
    assert not workspace_path.exists()


def test_delivery_path_without_target_fails_and_keeps_workspace(tmp_path) -> None:
    """不再支持"就地保留工作区"：未填目标路径即失败，工作区保留供排查。"""
    workspace, _delivery, runner, store = _build_env(tmp_path)
    task = Task(type=TaskType.BUILD, user_id="u1", request={"message": "帮我实现一个天气提醒脚本"})
    _run_build_to_delivery(runner, store, task)

    workspace_path = workspace.path("u1", task.id)
    finished = _resume(store, runner, task.id, {"mode": "path"})
    assert finished.status is TaskStatus.FAILED
    assert "目标路径" in (finished.error or "")
    assert workspace_path.exists()


def test_delivery_invalid_mode_fails(tmp_path) -> None:
    _workspace, _delivery, runner, store = _build_env(tmp_path)
    task = Task(type=TaskType.BUILD, user_id="u1", request={"message": "帮我实现一个天气提醒脚本"})
    _run_build_to_delivery(runner, store, task)

    finished = _resume(store, runner, task.id, {"mode": "email"})
    assert finished.status is TaskStatus.FAILED
    assert "不支持的交付模式" in (finished.error or "")


def test_delivery_discard_is_idempotent_and_scoped(tmp_path) -> None:
    delivery = DeliveryService(tmp_path / "ws")
    inside = tmp_path / "ws" / "u1" / "t1"
    inside.mkdir(parents=True)
    (inside / "main.py").write_text("x = 1\n", encoding="utf-8")

    assert delivery.discard(inside) is True
    assert delivery.discard(inside) is False  # 幂等

    outside = tmp_path / "user-assets"
    outside.mkdir()
    with pytest.raises(ValueError):
        delivery.discard(outside)


def test_workspace_manager_remove_is_scoped(tmp_path) -> None:
    manager = WorkspaceManager(tmp_path / "ws")
    path = manager.path("u1", "t1")
    (path / "main.py").write_text("x = 1\n", encoding="utf-8")

    assert manager.remove("u1", "t1") is True
    assert not path.exists()
    assert manager.remove("u1", "t1") is False  # 幂等
    with pytest.raises(ValueError):
        manager.remove("..", "t1")

