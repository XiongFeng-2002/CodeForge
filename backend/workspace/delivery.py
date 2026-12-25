"""交付动作：复制产物到指定路径 / zip 打包（项目 + 说明书）。"""

from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

IGNORED_NAMES = {"__pycache__", ".pytest_cache", ".ruff_cache", ".git", ".venv", "node_modules"}


class DeliveryService:
    def __init__(self, workspace_root: str | Path = ".workspaces") -> None:
        self.workspace_root = Path(workspace_root).expanduser().resolve()

    def copy_to(self, source: str | Path, target: str | Path) -> str:
        """把产物复制到用户指定目录；目标不存在则新建，已存在则合并。"""
        src = Path(source).resolve()
        dst = Path(target).expanduser().resolve()
        if not src.is_dir():
            raise ValueError(f"待交付目录不存在: {src}")
        shutil.copytree(
            src,
            dst,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(*IGNORED_NAMES),
        )
        return str(dst)

    def package(self, source: str | Path, user_id: str, task_id: str) -> str:
        """把产物打包成 zip（排除缓存/依赖目录），输出到 {root}/deliveries/{user}/。"""
        src = Path(source).resolve()
        if not src.is_dir():
            raise ValueError(f"待打包目录不存在: {src}")
        output_dir = self.workspace_root / "deliveries" / user_id
        output_dir.mkdir(parents=True, exist_ok=True)
        zip_path = output_dir / f"{task_id}.zip"

        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for file_path in sorted(src.rglob("*")):
                relative = file_path.relative_to(src)
                if any(part in IGNORED_NAMES for part in relative.parts):
                    continue
                if file_path.is_file():
                    archive.write(file_path, arcname=relative.as_posix())
        return str(zip_path)

    def discard(self, source: str | Path) -> bool:
        """交付完成后删除临时工作区（缓存目录语义，幂等）。

        只允许删除 workspace_root 之内的目录，避免误删用户资产；已删除或不
        存在时返回 False。
        """
        target = Path(source).resolve()
        try:
            target.relative_to(self.workspace_root)
        except ValueError as exc:
            raise ValueError(f"拒绝删除工作区之外的路径: {target}") from exc
        if target == self.workspace_root or not target.exists():
            return False
        shutil.rmtree(target, ignore_errors=False)
        return True


__all__ = ["DeliveryService"]
