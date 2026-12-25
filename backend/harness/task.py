"""Task 领域对象：任务状态机与事件记录。

与 LangGraph 解耦：API、Supervisor、Eval 共用同一任务模型。
状态机：PENDING -> RUNNING -> (WAITING_HUMAN <-> RUNNING) -> SUCCESS | FAILED
事件 seq 是事件在 task.events 中的下标，SSE 客户端按 seq 去重（断线重连安全）。
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum


class TaskType(str, Enum):
    BUILD = "BUILD"
    VERIFY = "VERIFY"
    ASSISTANT = "ASSISTANT"
    DEBUG = "DEBUG"  # 按需能力：根因分析与修复（暂挂）


class TaskStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    WAITING_HUMAN = "WAITING_HUMAN"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"


# 合法迁移表：终态（SUCCESS/FAILED）不可再迁移
_ALLOWED_TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.PENDING: frozenset({TaskStatus.RUNNING, TaskStatus.FAILED}),
    TaskStatus.RUNNING: frozenset({TaskStatus.WAITING_HUMAN, TaskStatus.SUCCESS, TaskStatus.FAILED}),
    TaskStatus.WAITING_HUMAN: frozenset({TaskStatus.RUNNING, TaskStatus.FAILED}),
    TaskStatus.SUCCESS: frozenset(),
    TaskStatus.FAILED: frozenset(),
}


@dataclass(frozen=True)
class TaskEvent:
    """一条任务事件；seq 在 task.events 中的下标，SSE 按 seq 去重。"""

    type: str
    payload: dict
    seq: int


@dataclass
class Task:
    """统一任务模型：状态机 + 事件序列 + 请求/结果载荷。"""

    type: TaskType
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    user_id: str = "anonymous"
    conversation_id: str | None = None
    referenced_task_id: str | None = None
    status: TaskStatus = TaskStatus.PENDING
    events: list[TaskEvent] = field(default_factory=list)
    request: dict = field(default_factory=dict)
    result: dict | None = None
    error: str | None = None
    state: dict | None = None  # supervisor 断点快照（执行位置 + 通道值）
    audit: list[dict] = field(default_factory=list)  # 每步执行审计（agent/耗时/事件数）
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def transition(self, new_status: TaskStatus) -> None:
        """状态迁移校验；非法迁移抛 ValueError。"""
        allowed = _ALLOWED_TRANSITIONS[self.status]
        if new_status not in allowed:
            raise ValueError(
                f"非法状态迁移: {self.status.value} -> {new_status.value}"
            )
        self.status = new_status
        self.updated_at = time.time()

    def append_event(self, event_type: str, payload: dict | None = None) -> TaskEvent:
        """追加事件，seq 自动递增（= 当前事件数）。"""
        event = TaskEvent(type=event_type, payload=dict(payload or {}), seq=len(self.events))
        self.events.append(event)
        self.updated_at = time.time()
        return event

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "type": self.type.value,
            "user_id": self.user_id,
            "conversation_id": self.conversation_id,
            "referenced_task_id": self.referenced_task_id,
            "status": self.status.value,
            "request": self.request,
            "result": self.result,
            "error": self.error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "audit": self.audit,
            "events": [
                {"type": event.type, "payload": event.payload, "seq": event.seq}
                for event in self.events
            ],
        }
