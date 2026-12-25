"""存储抽象：TaskStore（Protocol）+ 内存实现；TaskEventBus（SSE 发布/订阅）。

后续 PostgreSQL / Redis 实现只需实现同一接口。
"""

from __future__ import annotations

import queue
import threading
from typing import Protocol

from backend.harness.task import Task


class TaskStore(Protocol):
    def create(self, task: Task) -> Task: ...
    def get(self, task_id: str) -> Task | None: ...
    def update(self, task: Task) -> None: ...
    def list(self) -> list[Task]: ...


class InMemoryTaskStore:
    """进程内 TaskStore（单 worker 场景；多实例需换 PostgreSQL）。"""

    def __init__(self) -> None:
        self._tasks: dict[str, Task] = {}
        self._lock = threading.Lock()

    def create(self, task: Task) -> Task:
        with self._lock:
            self._tasks[task.id] = task
        return task

    def get(self, task_id: str) -> Task | None:
        with self._lock:
            return self._tasks.get(task_id)

    def update(self, task: Task) -> None:
        with self._lock:
            self._tasks[task.id] = task

    def list(self) -> list[Task]:
        with self._lock:
            return list(self._tasks.values())


class TaskEventBus:
    """内存事件总线：订阅者队列 + 发布；后续可换 Redis Pub/Sub。"""

    def __init__(self) -> None:
        self._subscribers: dict[str, list[queue.Queue]] = {}
        self._lock = threading.Lock()

    def subscribe(self, task_id: str) -> queue.Queue:
        with self._lock:
            self._subscribers.setdefault(task_id, [])
            subscriber: queue.Queue = queue.Queue(maxsize=1024)
            self._subscribers[task_id].append(subscriber)
            return subscriber

    def unsubscribe(self, task_id: str, subscriber: queue.Queue) -> None:
        with self._lock:
            subscribers = self._subscribers.get(task_id)
            if subscribers:
                subscribers.remove(subscriber)
                if not subscribers:
                    self._subscribers.pop(task_id, None)

    def publish(self, task_id: str, event: dict) -> None:
        with self._lock:
            subscribers = list(self._subscribers.get(task_id, []))
        for subscriber in subscribers:
            try:
                subscriber.put_nowait(event)
            except queue.Full:
                pass