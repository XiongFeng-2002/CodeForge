"""TaskRunner：把 Supervisor 事件流接入任务对象、事件总线与持久化存储。

约定（Conventions §7/§8）：supervisor.stream(..., stream_mode="values") 逐节点产出状态，
新增事件实时发布到总线；**每步把任务状态/事件/断点快照落库**。

恢复语义：
- 服务崩溃后，任务停留在 RUNNING：启动时从 PostgresSaver checkpoint 续跑（invoke(None)）；
- 图内 interrupt（审批 / 交付交互）：任务置 WAITING_HUMAN，等待 resume 端点
  以 Command(resume=用户回复) 从同一中断点恢复；
- 事件去重：resume 时 published 从已落库事件数开始，不重复发布。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from langgraph.types import Command

from backend.db.store import TaskEventBus, TaskStore
from backend.harness.task import Task, TaskStatus
from backend.llm import telemetry
from backend.memory.service import MemoryService

TERMINAL_EVENTS = {"task_completed", "task_failed"}


class TaskRunner:
    def __init__(
        self,
        store: TaskStore,
        bus: TaskEventBus,
        supervisor_factory: Callable[[], Any],
        max_handoffs: int = 3,
        recursion_limit: int = 100,
        memory_service: MemoryService | None = None,
    ) -> None:
        self.store = store
        self.bus = bus
        self.supervisor_factory = supervisor_factory
        self.max_handoffs = max_handoffs
        self.recursion_limit = recursion_limit
        self.memory_service = memory_service

    def start(self, task: Task) -> None:
        """在后台线程执行任务（API 不阻塞）。"""
        thread = threading.Thread(target=self.run, args=(task,), daemon=True)
        thread.start()

    def recover(self, task: Task, resume_value: Any | None = None) -> None:
        """服务重启后恢复任务（后台线程执行）。

        RUNNING：从 checkpoint 续跑（invoke(None)）；
        WAITING_HUMAN：以 resume_value 作为用户回复恢复 interrupt。
        """
        if task.status not in {TaskStatus.RUNNING, TaskStatus.WAITING_HUMAN}:
            return
        thread = threading.Thread(
            target=self.run,
            args=(task,),
            kwargs={"resume": True, "resume_value": resume_value},
            daemon=True,
        )
        thread.start()

    def run(self, task: Task, resume: bool = False, resume_value: Any | None = None) -> None:
        telemetry_token = telemetry.begin(task.id)
        if resume:
            if task.status is TaskStatus.WAITING_HUMAN:
                task.transition(TaskStatus.RUNNING)
                self.store.update(task)
        else:
            task.transition(TaskStatus.RUNNING)
            self._append_and_publish(task, "task_started", {"task_id": task.id})
            self.store.update(task)

        initial: Any
        if resume and resume_value is not None:
            initial = Command(resume=resume_value)
        elif resume:
            initial = None  # 从 checkpoint 继续（崩溃恢复）
        else:
            initial = {
                "task": {
                    "id": task.id,
                    "user_id": task.user_id,
                    "type": task.type.value,
                    "conversation_id": task.conversation_id,
                    "request": dict(task.request),
                },
                "events": [],
                "handoff_count": 0,
                "max_handoffs": self.max_handoffs,
            }

        published = len(task.events)  # resume 时跳过已落库事件
        final_state: dict[str, Any] = {}
        step_started = time.monotonic()
        try:
            for step in self.supervisor_factory().stream(
                initial,
                config={
                    "configurable": {"thread_id": task.id},
                    "recursion_limit": self.recursion_limit,
                },
                stream_mode="values",
            ):
                final_state = step
                events = list(step.get("events", []))
                for event in events[published:]:
                    self._append_and_publish(task, event["type"], event.get("payload", {}))
                added_count = len(events) - published
                published = len(events)
                # 策略钩子（审计）：每步记录 agent / 耗时 / 新增事件数
                if step.get("current_agent"):
                    task.audit.append(
                        {
                            "step": len(task.audit) + 1,
                            "agent": step.get("current_agent"),
                            "duration_ms": round((time.monotonic() - step_started) * 1000, 1),
                            "new_events": added_count,
                        }
                    )
                step_started = time.monotonic()
                # 每步落库：状态 + 事件 + supervisor 断点快照（业务 checkpoint）
                # 剔除 __interrupt__（含不可序列化的 Interrupt 对象），只留业务可读状态
                task.state = {key: value for key, value in step.items() if key != "__interrupt__"}
                self.store.update(task)
        except Exception as exc:  # noqa: BLE001 - 任务级兜底
            task.error = f"任务执行异常: {exc}"
            self._flush_llm_usage(task)
            self._finish(task, TaskStatus.FAILED)
            telemetry.end(telemetry_token)
            return

        self._flush_llm_usage(task)

        if final_state.get("__interrupt__"):
            # 图内 interrupt（审批 / 交付交互）：挂起等待用户回复
            task.transition(TaskStatus.WAITING_HUMAN)
            interrupt_value = final_state["__interrupt__"][0].value
            payload = (
                interrupt_value if isinstance(interrupt_value, dict) else {"value": str(interrupt_value)}
            )
            self._append_and_publish(task, "task_waiting_human", payload)
            self.store.update(task)
            telemetry.end(telemetry_token)
            return

        status = final_state.get("status")
        task.result = final_state.get("result")
        task.error = final_state.get("error")
        if status == "SUCCESS":
            self._finish(task, TaskStatus.SUCCESS)
        else:
            self._finish(task, TaskStatus.FAILED)
        telemetry.end(telemetry_token)

    def _append_and_publish(self, task: Task, event_type: str, payload: dict) -> None:
        event = task.append_event(event_type, payload)
        self.bus.publish(task.id, {"type": event.type, "payload": event.payload, "seq": event.seq})

    def _flush_llm_usage(self, task: Task) -> None:
        """把本轮 LLM usage 记录写入 llm_call 事件并落库。"""
        records = telemetry.drain()
        if not records:
            return
        for record in records:
            self._append_and_publish(
                task,
                "llm_call",
                {
                    "model": record.model,
                    "kind": record.kind,
                    "prompt_tokens": record.prompt_tokens,
                    "completion_tokens": record.completion_tokens,
                    "duration_ms": round(record.duration_ms, 1),
                },
            )
        self.store.update(task)

    def _finish(self, task: Task, status: TaskStatus) -> None:
        if status is TaskStatus.SUCCESS:
            task.transition(TaskStatus.SUCCESS)
            self._append_and_publish(task, "task_completed", {"task_id": task.id, "result": task.result})
        else:
            task.transition(TaskStatus.FAILED)
            self._append_and_publish(task, "task_failed", {"task_id": task.id, "error": task.error})
        self.store.update(task)
        # Harness 策略钩子：任务终态后沉淀 Task memory（不进图；失败不影响任务收尾）
        if self.memory_service is not None:
            try:
                entry = self.memory_service.record_task_memory(task)
                if entry is not None:
                    self._append_and_publish(
                        task,
                        "memory_written",
                        {
                            "trigger": "task_terminal",
                            "id": entry.id,
                            "kind": entry.kind.value,
                            "topic": entry.topic,
                            "source": entry.source,
                            "version": entry.version,
                            "supersedes_id": entry.supersedes_id,
                        },
                    )
                    self.store.update(task)
            except Exception:  # noqa: BLE001, S110
                pass
        # 滚动会话摘要：任务收尾后增量压实窗口外轮次（失败不影响收尾）
        if self.memory_service is not None and task.conversation_id:
            try:
                conversation_tasks = sorted(
                    (
                        item
                        for item in self.store.list()
                        if item.conversation_id == task.conversation_id
                        and item.user_id == task.user_id
                    ),
                    key=lambda item: item.created_at,
                )
                digest = self.memory_service.compact_conversation(
                    task.user_id,
                    task.conversation_id,
                    conversation_tasks,
                    narrative=True,
                )
                if digest is not None:
                    self._append_and_publish(
                        task,
                        "memory_written",
                        {
                            "trigger": "rolling_digest",
                            "id": digest.id,
                            "kind": digest.kind.value,
                            "topic": digest.topic,
                            "source": digest.source,
                            "version": digest.version,
                            "supersedes_id": digest.supersedes_id,
                        },
                    )
                    self.store.update(task)
            except Exception:  # noqa: BLE001, S110
                pass
