"""工作区兜底回收：失败任务过保留期清理；等待交付确认超时则终止并清理。"""

from __future__ import annotations

import time

from backend.db.store import InMemoryTaskStore
from backend.harness.task import Task, TaskStatus, TaskType
from backend.workspace.maintenance import TaskWorkspaceReaper
from backend.workspace.manager import WorkspaceManager


def _workspace_path(workspace: WorkspaceManager, task_id: str):
    """期望的工作区路径（不调用 path()，避免把目录又创建出来）。"""
    return workspace.root / "u1" / task_id


def _failed_task(
    store: InMemoryTaskStore, workspace: WorkspaceManager, age: float
) -> tuple[Task, object]:
    task = Task(type=TaskType.BUILD, user_id="u1", request={"message": "写一个脚本"})
    store.create(task)
    task.transition(TaskStatus.RUNNING)
    task.transition(TaskStatus.FAILED)
    task.error = "任务执行异常: boom"
    task.updated_at = time.time() - age
    store.update(task)
    path = _workspace_path(workspace, task.id)
    path.mkdir(parents=True, exist_ok=True)
    (path / "main.py").write_text("x = 1\n", encoding="utf-8")
    return task, path


def _pending_task(
    store: InMemoryTaskStore, workspace: WorkspaceManager, age: float
) -> tuple[Task, object]:
    task = Task(type=TaskType.BUILD, user_id="u1", request={"message": "写一个脚本"})
    store.create(task)
    task.transition(TaskStatus.RUNNING)
    task.transition(TaskStatus.WAITING_HUMAN)
    task.updated_at = time.time() - age
    store.update(task)
    path = _workspace_path(workspace, task.id)
    path.mkdir(parents=True, exist_ok=True)
    (path / "main.py").write_text("x = 1\n", encoding="utf-8")
    return task, path


def _reaper(store: InMemoryTaskStore, workspace: WorkspaceManager) -> TaskWorkspaceReaper:
    return TaskWorkspaceReaper(
        store,
        workspace,
        failed_ttl_seconds=24 * 3600,
        pending_ttl_seconds=7 * 24 * 3600,
    )


def test_failed_task_workspace_cleaned_after_retention(tmp_path) -> None:
    store = InMemoryTaskStore()
    workspace = WorkspaceManager(tmp_path / "ws")
    task, path = _failed_task(store, workspace, age=25 * 3600)

    result = _reaper(store, workspace).reap()

    assert result.failed_cleaned == 1
    assert not path.exists()
    refreshed = store.get(task.id)
    assert refreshed.status is TaskStatus.FAILED  # 状态不变，只补审计
    expired = [e for e in refreshed.events if e.type == "workspace_expired"]
    assert expired and expired[-1].payload["reason"] == "failed_retention"


def test_failed_task_within_retention_is_kept(tmp_path) -> None:
    store = InMemoryTaskStore()
    workspace = WorkspaceManager(tmp_path / "ws")
    _task, path = _failed_task(store, workspace, age=3600)

    result = _reaper(store, workspace).reap()

    assert result.failed_cleaned == 0
    assert path.exists()


def test_pending_task_expired_terminates_and_cleans(tmp_path) -> None:
    store = InMemoryTaskStore()
    workspace = WorkspaceManager(tmp_path / "ws")
    task, path = _pending_task(store, workspace, age=8 * 24 * 3600)

    result = _reaper(store, workspace).reap()

    assert result.pending_expired == 1
    assert not path.exists()
    refreshed = store.get(task.id)
    # 挂起超时即终止：会话不再被"等待人工"卡住
    assert refreshed.status is TaskStatus.FAILED
    assert "超时" in (refreshed.error or "")
    assert [e.type for e in refreshed.events][-1] == "task_failed"
    expired = [e for e in refreshed.events if e.type == "workspace_expired"]
    assert expired[-1].payload["reason"] == "pending_timeout"


def test_pending_task_within_timeout_is_kept(tmp_path) -> None:
    store = InMemoryTaskStore()
    workspace = WorkspaceManager(tmp_path / "ws")
    task, path = _pending_task(store, workspace, age=3600)

    result = _reaper(store, workspace).reap()

    assert result.pending_expired == 0
    assert path.exists()
    assert store.get(task.id).status is TaskStatus.WAITING_HUMAN


def test_reap_is_idempotent(tmp_path) -> None:
    store = InMemoryTaskStore()
    workspace = WorkspaceManager(tmp_path / "ws")
    task, _path = _failed_task(store, workspace, age=25 * 3600)

    first = _reaper(store, workspace).reap()
    second = _reaper(store, workspace).reap()

    assert first.failed_cleaned == 1
    assert second.failed_cleaned == 0  # 已清理，不重复计数
    events = [e for e in store.get(task.id).events if e.type == "workspace_expired"]
    assert len(events) == 1  # 也不重复写事件


def test_reap_does_not_touch_success_tasks(tmp_path) -> None:
    store = InMemoryTaskStore()
    workspace = WorkspaceManager(tmp_path / "ws")
    task = Task(type=TaskType.BUILD, user_id="u1", request={"message": "写一个脚本"})
    store.create(task)
    task.transition(TaskStatus.RUNNING)
    task.transition(TaskStatus.SUCCESS)
    task.updated_at = time.time() - 30 * 24 * 3600
    store.update(task)
    path = _workspace_path(workspace, task.id)
    path.mkdir(parents=True, exist_ok=True)
    (path / "main.py").write_text("x = 1\n", encoding="utf-8")

    result = _reaper(store, workspace).reap()

    assert result.total == 0
    assert path.exists()
