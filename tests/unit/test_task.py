"""Task 状态机与事件约定测试。"""

from __future__ import annotations

import pytest

from backend.harness.task import Task, TaskStatus, TaskType


def test_valid_transition_pending_to_running() -> None:
    task = Task(type=TaskType.ASSISTANT)
    task.transition(TaskStatus.RUNNING)
    assert task.status is TaskStatus.RUNNING


def test_invalid_transition_raises() -> None:
    task = Task(type=TaskType.DEBUG)
    with pytest.raises(ValueError):
        task.transition(TaskStatus.SUCCESS)  # PENDING 不能直接到 SUCCESS


def test_terminal_states_are_final() -> None:
    task = Task(type=TaskType.BUILD)
    task.transition(TaskStatus.RUNNING)
    task.transition(TaskStatus.SUCCESS)
    with pytest.raises(ValueError):
        task.transition(TaskStatus.RUNNING)


def test_human_in_the_loop_round_trip() -> None:
    task = Task(type=TaskType.DEBUG)
    task.transition(TaskStatus.RUNNING)
    task.transition(TaskStatus.WAITING_HUMAN)
    task.transition(TaskStatus.RUNNING)
    task.transition(TaskStatus.SUCCESS)
    assert task.status is TaskStatus.SUCCESS


def test_append_event_assigns_increasing_seq() -> None:
    task = Task(type=TaskType.ASSISTANT)
    first = task.append_event("task_created", {"a": 1})
    second = task.append_event("task_started")
    assert first.seq == 0
    assert second.seq == 1
    assert [event.type for event in task.events] == ["task_created", "task_started"]