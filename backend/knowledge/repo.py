"""仓库实体（Knowledge 的归属单元）：User 1—N Repo，每 Repo 一套独立索引。

隔离：owner=user_id，所有建库/检索/删除都按 user 过滤，跨用户不可见。
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum


class RepoStatus(str, Enum):
    PENDING = "PENDING"  # 已登记，未建索引
    INDEXING = "INDEXING"  # 切块/向量化/建索引中
    READY = "READY"  # 索引就绪，可检索
    FAILED = "FAILED"


@dataclass
class Repo:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    user_id: str = "anonymous"
    name: str = ""
    repo_path: str = ""
    status: RepoStatus = RepoStatus.PENDING
    source: str = "local"  # local | generated
    source_task_id: str | None = None
    version: int = 1
    file_count: int = 0
    error: str | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "user_id": self.user_id,
            "name": self.name,
            "repo_path": self.repo_path,
            "status": self.status.value,
            "source": self.source,
            "source_task_id": self.source_task_id,
            "version": self.version,
            "file_count": self.file_count,
            "error": self.error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


__all__ = ["Repo", "RepoStatus"]
