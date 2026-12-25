"""LLM 调用遥测：contextvar 携带当前 task_id，provider 调用后落 usage 记录。

runner 在每个任务开始/结束时 begin/end，结束后 drain 记录并写入 llm_call 事件，
供 task_events 审计与 /metrics 聚合。
"""

from __future__ import annotations

import time
from contextvars import ContextVar
from dataclasses import dataclass, field


@dataclass
class LLMCallRecord:
    model: str
    kind: str  # generate | stream | generate_with_tools
    prompt_tokens: int = 0
    completion_tokens: int = 0
    duration_ms: float = 0.0
    started_at: float = field(default_factory=time.time)


@dataclass
class _Collector:
    task_id: str
    records: list[LLMCallRecord] = field(default_factory=list)

    def add(self, record: LLMCallRecord) -> None:
        self.records.append(record)


_collector: ContextVar[_Collector | None] = ContextVar(
    "codeforge_llm_collector", default=None
)


def begin(task_id: str):
    return _collector.set(_Collector(task_id=task_id))


def end(token) -> None:
    _collector.reset(token)


def current_task_id() -> str | None:
    collector = _collector.get()
    return collector.task_id if collector is not None else None


def record(record: LLMCallRecord) -> None:
    collector = _collector.get()
    if collector is not None:
        collector.add(record)


def drain() -> list[LLMCallRecord]:
    collector = _collector.get()
    if collector is None:
        return []
    records = list(collector.records)
    collector.records.clear()
    return records


__all__ = [
    "LLMCallRecord",
    "begin",
    "current_task_id",
    "drain",
    "end",
    "record",
]
