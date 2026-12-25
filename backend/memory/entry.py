"""Memory 领域对象：kind / status / 归属 / 版本（供 store 与 service 共用）。"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum


class MemoryKind(str, Enum):
    TASK = "task"
    PROFILE = "profile"
    SESSION_DIGEST = "session_digest"


class MemoryStatus(str, Enum):
    ACTIVE = "ACTIVE"
    SUPERSEDED = "SUPERSEDED"
    DELETED = "DELETED"
    EXPIRED = "EXPIRED"


@dataclass
class MemoryEntry:
    owner: str
    kind: MemoryKind
    title: str
    content: str = ""
    payload: dict = field(default_factory=dict)
    source: str = "task_terminal"
    topic: str | None = None
    scope_repo_id: str | None = None
    scope_conversation_id: str | None = None
    task_id: str | None = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    status: MemoryStatus = MemoryStatus.ACTIVE
    version: int = 1
    supersedes_id: str | None = None
    expires_at: float | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "owner": self.owner,
            "kind": self.kind.value,
            "status": self.status.value,
            "topic": self.topic,
            "title": self.title,
            "content": self.content,
            "payload": self.payload,
            "source": self.source,
            "scope_repo_id": self.scope_repo_id,
            "scope_conversation_id": self.scope_conversation_id,
            "task_id": self.task_id,
            "version": self.version,
            "supersedes_id": self.supersedes_id,
            "expires_at": self.expires_at,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


__all__ = ["MemoryEntry", "MemoryKind", "MemoryStatus"]
