"""任务工作区回收（缓存目录语义的定时兜底）。

交付动作完成后的即时清理由交付节点负责；本模块兜底两类"没人管"的残留：

- **失败任务**：任务已是终态 FAILED，工作区超过保留期后清理（状态不变，只补审计事件）；
- **等待交付确认的任务**：`WAITING_HUMAN` 超过挂起期视为过期 —— 终止任务
  （`WAITING_HUMAN → FAILED`，状态机允许的唯一非恢复迁移）并清理工作区，
  避免"用户不响应 → 目录永留 → 会话被永久卡住"。

约定：清理只允许发生在工作区根目录之内（由 WorkspaceManager.remove 校验），
且幂等——目录已不存在时不重复写事件。
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from backend.harness.task import TaskStatus
from backend.workspace.manager import WorkspaceManager

DEFAULT_FAILED_TTL_SECONDS = 24 * 3600
DEFAULT_PENDING_TTL_SECONDS = 7 * 24 * 3600


@dataclass(frozen=True)
class ReapResult:
    """一轮回收的统计（供日志与审计）。"""

    failed_cleaned: int = 0
    pending_expired: int = 0
    errors: int = 0

    @property
    def total(self) -> int:
        return self.failed_cleaned + self.pending_expired


class TaskWorkspaceReaper:
    """按保留期回收残留任务工作区。"""

    def __init__(
        self,
        store,
        workspace: WorkspaceManager,
        *,
        failed_ttl_seconds: int = DEFAULT_FAILED_TTL_SECONDS,
        pending_ttl_seconds: int = DEFAULT_PENDING_TTL_SECONDS,
        now: float | None = None,
    ) -> None:
        self.store = store
        self.workspace = workspace
        self.failed_ttl_seconds = max(0, int(failed_ttl_seconds))
        self.pending_ttl_seconds = max(0, int(pending_ttl_seconds))
        self._now = now

    def reap(self) -> ReapResult:
        """扫描全部任务，按状态与保留期回收残留工作区。"""
        now = self._now if self._now is not None else time.time()
        failed_cleaned = 0
        pending_expired = 0
        errors = 0

        for task in self.store.list():
            age = max(0.0, now - float(task.updated_at or task.created_at))
            try:
                if (
                    task.status is TaskStatus.FAILED
                    and age >= self.failed_ttl_seconds
                ):
                    if self._remove_workspace(task):
                        task.append_event(
                            "workspace_expired",
                            {
                                "reason": "failed_retention",
                                "ttl_seconds": self.failed_ttl_seconds,
                                "age_seconds": round(age, 1),
                            },
                        )
                        self.store.update(task)
                        failed_cleaned += 1
                elif (
                    task.status is TaskStatus.WAITING_HUMAN
                    and age >= self.pending_ttl_seconds
                ):
                    removed = self._remove_workspace(task)
                    task.append_event(
                        "workspace_expired",
                        {
                            "reason": "pending_timeout",
                            "ttl_seconds": self.pending_ttl_seconds,
                            "age_seconds": round(age, 1),
                            "workspace_removed": removed,
                        },
                    )
                    task.error = (
                        "交付确认超时，临时工作区已回收；如需该产物请重新发起任务"
                    )
                    task.transition(TaskStatus.FAILED)
                    task.append_event(
                        "task_failed",
                        {"task_id": task.id, "error": task.error},
                    )
                    self.store.update(task)
                    pending_expired += 1
            except Exception:  # noqa: BLE001 - 单任务失败不影响整轮回收
                errors += 1
                continue

        return ReapResult(
            failed_cleaned=failed_cleaned,
            pending_expired=pending_expired,
            errors=errors,
        )

    def _remove_workspace(self, task) -> bool:
        """删除任务工作区；目录不存在或已清理返回 False。"""
        return self.workspace.remove(task.user_id, task.id)


__all__ = [
    "DEFAULT_FAILED_TTL_SECONDS",
    "DEFAULT_PENDING_TTL_SECONDS",
    "ReapResult",
    "TaskWorkspaceReaper",
]
