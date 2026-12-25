"""最小工作区管理：每任务一个隔离目录（原始仓库只读，产物落在任务工作区）。"""

from __future__ import annotations

import shutil
from pathlib import Path


class WorkspaceManager:
    """按 user_id/task_id 派生确定性路径：{root}/{user_id}/{task_id}。"""

    def __init__(self, root: str | Path = ".workspaces") -> None:
        self.root = Path(root).expanduser().resolve()

    def path(self, user_id: str, task_id: str) -> Path:
        target = (self.root / user_id / task_id).resolve()
        try:
            target.relative_to(self.root)
        except ValueError as exc:
            raise ValueError(f"非法工作区路径: {user_id}/{task_id}") from exc
        target.mkdir(parents=True, exist_ok=True)
        return target

    def write(self, user_id: str, task_id: str, relative_path: str, content: str) -> Path:
        workspace = self.path(user_id, task_id)
        target = (workspace / relative_path).resolve()
        try:
            target.relative_to(workspace)
        except ValueError as exc:
            raise ValueError(f"工作区路径越界: {relative_path}") from exc
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def remove(self, user_id: str, task_id: str) -> bool:
        """删除任务工作区（幂等）；路径必须落在 root 内，越界直接拒绝。

        返回是否真的删除了目录（不存在或已删过返回 False）。
        """
        target = (self.root / user_id / task_id).resolve()
        try:
            target.relative_to(self.root)
        except ValueError as exc:
            raise ValueError(f"拒绝删除工作区之外的路径: {target}") from exc
        if target == self.root or not target.exists():
            return False
        shutil.rmtree(target, ignore_errors=False)
        return True


__all__ = ["WorkspaceManager"]
