"""持久化回归：DB store 关闭后重新打开，任务/会话/事件仍在（模拟服务重启）。"""

from __future__ import annotations

from backend.db.sql_store import SqlAlchemyConversationStore, SqlAlchemyTaskStore
from backend.harness.conversation import Conversation
from backend.harness.task import Task, TaskStatus, TaskType


def _db_url(tmp_path) -> str:
    return f"sqlite:///{(tmp_path / 'codeforge.db').as_posix()}"


def test_task_survives_store_reopen(tmp_path) -> None:
    url = _db_url(tmp_path)
    store1 = SqlAlchemyTaskStore(url)
    task = Task(type=TaskType.BUILD, user_id="alice", request={"message": "帮我实现登录模块"})
    task.append_event("task_created", {"message": "帮我实现登录模块"})
    task.transition(TaskStatus.RUNNING)
    task.append_event("task_started", {"task_id": task.id})
    store1.create(task)
    task.status = TaskStatus.SUCCESS
    task.result = {"agent": "build", "stub": True}
    store1.update(task)

    # 模拟服务重启：用全新 store 实例打开同一数据库文件
    store2 = SqlAlchemyTaskStore(url)
    loaded = store2.get(task.id)
    assert loaded is not None
    assert loaded.user_id == "alice"
    assert loaded.status is TaskStatus.SUCCESS
    assert loaded.result == {"agent": "build", "stub": True}
    assert [event.type for event in loaded.events] == ["task_created", "task_started"]


def test_state_checkpoint_persisted(tmp_path) -> None:
    url = _db_url(tmp_path)
    store = SqlAlchemyTaskStore(url)
    task = Task(type=TaskType.ASSISTANT, user_id="bob")
    task.state = {"current_agent": "assistant", "handoff_count": 0, "events": []}
    store.create(task)

    reloaded = SqlAlchemyTaskStore(url).get(task.id)
    assert reloaded is not None
    assert reloaded.state == {"current_agent": "assistant", "handoff_count": 0, "events": []}


def test_conversation_survives_store_reopen(tmp_path) -> None:
    url = _db_url(tmp_path)
    store1 = SqlAlchemyConversationStore(url)
    conversation = Conversation(user_id="alice", title="天气应用")
    store1.create(conversation)

    store2 = SqlAlchemyConversationStore(url)
    assert store2.get(conversation.id) is not None
    assert [item.id for item in store2.list("alice")] == [conversation.id]
    assert store2.list("bob") == []


def test_list_orders_by_creation(tmp_path) -> None:
    url = _db_url(tmp_path)
    store = SqlAlchemyTaskStore(url)
    first = Task(type=TaskType.BUILD, user_id="u")
    second = Task(type=TaskType.ASSISTANT, user_id="u")
    store.create(first)
    store.create(second)
    assert [task.id for task in store.list()] == [first.id, second.id]
