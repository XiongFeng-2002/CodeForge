"""Memory v1：任务沉淀 / 画像版本化 / 结构化召回 / 软删 / 会话归档 / API。"""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from backend.agents.intent import RuleIntentRouter
from backend.agents.stubs import default_agents
from backend.agents.supervisor import build_supervisor
from backend.api.app import create_app
from backend.api.runner import TaskRunner
from backend.db.conversation_store import InMemoryConversationStore
from backend.db.store import InMemoryTaskStore, TaskEventBus
from backend.harness.conversation import Conversation
from backend.harness.task import Task, TaskStatus, TaskType
from backend.knowledge.repo import Repo
from backend.knowledge.repo_store import InMemoryRepoStore
from backend.memory.entry import MemoryEntry, MemoryKind, MemoryStatus
from backend.memory.service import MemoryService
from backend.memory.store import InMemoryMemoryStore


def _make_task(
    *,
    task_type: TaskType = TaskType.ASSISTANT,
    status: TaskStatus = TaskStatus.SUCCESS,
    message: str = "介绍一下这个项目",
    repo_path: str | None = None,
) -> Task:
    task = Task(type=task_type, user_id="alice", request={"message": message})
    task.transition(TaskStatus.RUNNING)
    task.transition(status)
    if repo_path:
        task.request["repo_path"] = repo_path
    task.result = {"agent": "assistant", "answer": "mock answer"}
    return task


def test_record_task_memory_is_deterministic_with_repo_scope(tmp_path) -> None:
    repo_store = InMemoryRepoStore()
    repo_path = str((tmp_path / "demo").resolve())
    repo = Repo(user_id="alice", name="demo", repo_path=repo_path)
    repo_store.create(repo)
    store = InMemoryMemoryStore()
    service = MemoryService(store, repo_store)

    entry = service.record_task_memory(
        _make_task(message="改一下重试逻辑", repo_path=repo_path)
    )

    assert entry is not None
    assert entry.owner == "alice"
    assert entry.kind is MemoryKind.TASK
    assert entry.task_id
    assert entry.scope_repo_id == repo.id
    assert entry.payload["agent"] == "assistant"
    assert "ASSISTANT 成功" in entry.title


def test_record_task_memory_ignores_non_terminal(tmp_path) -> None:
    service = MemoryService(InMemoryMemoryStore())
    task = Task(type=TaskType.ASSISTANT, user_id="alice", request={"message": "x"})
    task.transition(TaskStatus.RUNNING)
    assert service.record_task_memory(task) is None


def test_profile_versioning_supersedes_previous() -> None:
    store = InMemoryMemoryStore()
    service = MemoryService(store)

    first = service.save_profile("alice", "comment_style", "代码注释用中文")
    second = service.save_profile("alice", "comment_style", "注释优先用英文")

    assert first.version == 1
    assert second.version == 2
    assert second.supersedes_id == first.id
    first_after = store.get(first.id)
    assert first_after is not None
    assert first_after.status is MemoryStatus.SUPERSEDED
    active = service.list_memory("alice", kind=MemoryKind.PROFILE)
    assert [entry.id for entry in active] == [second.id]


def test_memory_search_filters_by_repo_scope_and_recalls_profile(tmp_path) -> None:
    repo_store = InMemoryRepoStore()
    repo_a = Repo(user_id="alice", name="a", repo_path=str((tmp_path / "a").resolve()))
    repo_b = Repo(user_id="alice", name="b", repo_path=str((tmp_path / "b").resolve()))
    repo_store.create(repo_a)
    repo_store.create(repo_b)
    store = InMemoryMemoryStore()
    service = MemoryService(store, repo_store)

    task_a = service.record_task_memory(
        _make_task(message="给 http 调用加重试", repo_path=repo_a.repo_path)
    )
    service.record_task_memory(
        _make_task(message="数据库连接池调优", repo_path=repo_b.repo_path)
    )
    service.save_profile("alice", "comment_style", "代码注释用中文")

    assert task_a is not None
    in_repo_a = service.search("alice", "重试", repo_id=repo_a.id)
    assert any(entry.id == task_a.id for entry in in_repo_a)
    assert all(entry.scope_repo_id in (None, repo_a.id) for entry in in_repo_a)

    profiles = service.search("alice", "注释 中文", repo_id=None)
    assert profiles and profiles[0].kind is MemoryKind.PROFILE


def test_memory_search_requires_relevance_and_excludes_unscoped_tasks(tmp_path) -> None:
    """B1：零命中不靠时效硬凑；仓库检索不含无仓库任务记忆。"""
    repo_store = InMemoryRepoStore()
    repo_a = Repo(user_id="alice", name="a", repo_path=str((tmp_path / "a").resolve()))
    repo_store.create(repo_a)
    store = InMemoryMemoryStore()
    service = MemoryService(store, repo_store)

    # 最近的无仓库任务记忆（旧语义会因时效被召回）
    service.record_task_memory(
        _make_task(message="写一个二分排序算法", status=TaskStatus.SUCCESS)
    )
    # 仓库 A 的相关任务
    in_a = service.record_task_memory(
        _make_task(message="给 http 调用加重试", repo_path=repo_a.repo_path)
    )
    assert in_a is not None

    unrelated = service.search("alice", "重试函数怎么做", repo_id=repo_a.id)
    assert any(entry.id == in_a.id for entry in unrelated)
    assert all(entry.scope_repo_id == repo_a.id for entry in unrelated)

    # 零命中：最近的无关联任务不会被"时效兜底"召回
    assert service.search("alice", "retry 的实现位置", repo_id=None) == []


def test_record_task_memory_applies_extracted_summary(tmp_path) -> None:
    """B2：注入提炼器后 topic/content 写入，title 保持兼容短标签。"""
    repo_store = InMemoryRepoStore()
    service = MemoryService(
        InMemoryMemoryStore(),
        repo_store,
        extract=lambda task, existing: (
            "decision",
            "create",
            "LRU 缓存实现",
            "实现了 get/put；基础检查通过",
        ),
    )
    entry = service.record_task_memory(
        _make_task(message="生成一个LRU脚本", status=TaskStatus.SUCCESS)
    )
    assert entry is not None
    assert entry.topic == "LRU 缓存实现"
    assert entry.content == "实现了 get/put；基础检查通过"
    assert "ASSISTANT 成功" in entry.title


def test_llm_extract_parses_topic_and_summary(tmp_path, monkeypatch) -> None:
    """llm_extract 按 topic:/summary: 行解析。"""
    from backend.memory import extract as extract_module
    from backend.memory.extract import llm_extract

    class _FakeProvider:
        def generate(self, messages):
            return (
                "memory: decision\n"
                "action: create\n"
                "topic: 重试逻辑修改\n"
                "summary: 给 http 调用加了指数退避重试\n"
            )

    monkeypatch.setattr(extract_module, "create_llm_provider", lambda: _FakeProvider())
    result = llm_extract(
        _make_task(message="给 http 调用加重试", status=TaskStatus.SUCCESS)
    )
    assert result == (
        "decision",
        "create",
        "重试逻辑修改",
        "给 http 调用加了指数退避重试",
    )


def test_llm_merge_decision_parses_merge_and_new(monkeypatch) -> None:
    from backend.memory import extract as extract_module
    from backend.memory.extract import llm_merge_decision

    class _MergeProvider:
        def __init__(self, answer: str) -> None:
            self.answer = answer

        def generate(self, messages):
            return self.answer

    monkeypatch.setattr(
        extract_module,
        "create_llm_provider",
        lambda: _MergeProvider("merge: old-1\n"),
    )
    assert (
        llm_merge_decision(
            "注释风格：用中文",
            [("old-1", "注释语言：用中文"), ("old-2", "回复风格：简洁")],
        )
        == "old-1"
    )

    monkeypatch.setattr(
        extract_module,
        "create_llm_provider",
        lambda: _MergeProvider("new\n"),
    )
    assert (
        llm_merge_decision(
            "回复风格：要简洁",
            [("old-1", "注释语言：用中文")],
        )
        == "new"
    )


def test_skip_turn_is_not_recorded_as_memory() -> None:
    service = MemoryService(
        InMemoryMemoryStore(),
        extract=lambda task, existing: (
            "skip",
            "create",
            None,
            "寒暄，无新事实",
        ),
    )
    entry = service.record_task_memory(
        _make_task(message="哈哈好的", status=TaskStatus.SUCCESS)
    )
    assert entry is None
    assert service.list_memory("alice") == []


def test_user_preference_is_routed_to_profile() -> None:
    service = MemoryService(
        InMemoryMemoryStore(),
        extract=lambda task, existing: (
            "user_preference",
            "create",
            "注释语言",
            "代码注释偏好使用中文",
        ),
    )
    entry = service.record_task_memory(
        _make_task(message="以后代码注释都用中文", status=TaskStatus.SUCCESS)
    )
    assert entry is not None
    assert entry.kind is MemoryKind.PROFILE
    assert entry.topic == "注释语言"
    assert entry.source == "task_extract"
    assert service.list_memory("alice", kind=MemoryKind.TASK) == []


def test_extractor_receives_existing_memory_for_novelty_judgment() -> None:
    store = InMemoryMemoryStore()
    service = MemoryService(
        store,
        extract=lambda task, existing: (
            "user_preference",
            "update",
            "注释语言",
            f"已看到旧记忆：{existing[:80]}",
        ),
    )
    service.save_profile("alice", "注释语言", "注释用中文")

    entry = service.record_task_memory(
        _make_task(message="以后注释都用英文吧", status=TaskStatus.SUCCESS)
    )
    assert entry is not None
    assert "注释用中文" in entry.content  # 判断时确实带上了已有记忆


def test_skip_duplicate_does_not_create_memory() -> None:
    store = InMemoryMemoryStore()
    service = MemoryService(
        store,
        extract=lambda task, existing: (
            "user_preference",
            "skip_duplicate",
            "注释语言",
            "与已有记忆重复",
        ),
    )
    service.save_profile("alice", "注释语言", "注释用中文")

    entry = service.record_task_memory(
        _make_task(message="注释还是要中文", status=TaskStatus.SUCCESS)
    )
    assert entry is None
    assert len(service.list_memory("alice", kind=MemoryKind.PROFILE)) == 1


class _FakeMemoryIndexer:
    def __init__(self) -> None:
        self.indexed: list[str] = []
        self.dropped: list[str] = []
        self.semantic_id: str | None = None

    def index(self, entry) -> None:
        self.indexed.append(entry.id)

    def remove(self, entry) -> None:
        self.dropped.append(entry.id)

    def search(self, owner, query, limit=10):
        if self.semantic_id:
            return [(self.semantic_id, 0.9)]
        return []

    def similar_profiles(self, owner, content, limit=5):
        if self.semantic_id:
            return [(self.semantic_id, 0.99)]
        return []


def test_memory_indexer_syncs_profile_version_and_delete() -> None:
    indexer = _FakeMemoryIndexer()
    service = MemoryService(InMemoryMemoryStore(), indexer=indexer)

    first = service.save_profile("alice", "style", "注释用中文")
    second = service.save_profile("alice", "style", "注释用英文")
    assert indexer.indexed == [first.id, second.id]
    assert indexer.dropped == [first.id]  # supersede 旧值移除向量

    service.delete(second.id, "alice")
    assert second.id in indexer.dropped


def test_semantic_topic_identity_merges_similar_profile() -> None:
    store = InMemoryMemoryStore()
    indexer = _FakeMemoryIndexer()

    def judge(candidate, existing):
        return existing[0][0]  # LLM 确认 merge 到第一条

    service = MemoryService(store, indexer=indexer, merge_judge=judge)
    first = service.save_profile("alice", "注释语言", "注释用中文")
    indexer.semantic_id = first.id

    second = service.save_profile("alice", "注释风格", "注释用英文")
    assert second.topic == "注释语言"  # 归一到旧 canonical topic
    assert second.version == 2
    assert second.supersedes_id == first.id
    assert store.get(first.id).status is MemoryStatus.SUPERSEDED


def test_semantic_topic_identity_creates_when_judge_says_new() -> None:
    store = InMemoryMemoryStore()
    indexer = _FakeMemoryIndexer()

    def judge(candidate, existing):
        return "new"

    service = MemoryService(store, indexer=indexer, merge_judge=judge)
    first = service.save_profile("alice", "注释语言", "注释用中文")
    indexer.semantic_id = first.id

    second = service.save_profile("alice", "回复风格", "回复要简洁")
    assert second.id != first.id
    assert second.topic == "回复风格"
    assert store.get(first.id).status is MemoryStatus.ACTIVE


def test_memory_search_uses_semantic_recall_when_lexical_misses() -> None:
    store = InMemoryMemoryStore()
    indexer = _FakeMemoryIndexer()
    service = MemoryService(store, indexer=indexer)
    entry = MemoryEntry(
        owner="alice",
        kind=MemoryKind.TASK,
        title="环境变量偏好",
        content="密钥相关决策，词面与查询完全不同",
        source="task_terminal",
    )
    store.create(entry)
    indexer.semantic_id = entry.id

    hits = service.search("alice", "怎么存 API Key", limit=3)
    assert [hit.id for hit in hits] == [entry.id]


def test_memory_search_by_conversation(tmp_path) -> None:
    """B4：按会话召回任务记忆 + owner 级画像。"""
    store = InMemoryMemoryStore()
    service = MemoryService(store, InMemoryRepoStore())
    service.save_profile("alice", "comment_style", "代码注释用中文")

    task = _make_task(message="实现单词计数", status=TaskStatus.SUCCESS)
    task.conversation_id = "conv-1"
    task.result = {"agent": "assistant", "answer": "已实现 run(text)"}
    service.record_task_memory(task)

    other = _make_task(message="写天气脚本", status=TaskStatus.SUCCESS)
    other.conversation_id = "conv-2"
    service.record_task_memory(other)

    hits = service.search("alice", "单词计数", conversation_id="conv-1")
    assert any(entry.task_id == task.id for entry in hits)
    assert not any(entry.task_id == other.id for entry in hits)


def test_memory_soft_delete_isolated_by_owner() -> None:
    store = InMemoryMemoryStore()
    service = MemoryService(store)
    entry = service.save_profile("alice", "tone", "回复简洁")

    assert service.delete(entry.id, "bob") is False
    assert store.get(entry.id) is not None
    assert store.get(entry.id).status is MemoryStatus.ACTIVE

    assert service.delete(entry.id, "alice") is True
    assert store.get(entry.id).status is MemoryStatus.DELETED


def test_archive_conversation_produces_session_digest() -> None:
    store = InMemoryMemoryStore()
    service = MemoryService(store)
    conversation = Conversation(user_id="alice", title="调研")
    done = _make_task(message="介绍一下平台")
    failed = _make_task(
        task_type=TaskType.VERIFY,
        status=TaskStatus.FAILED,
        message="跑测试",
    )
    failed.error = "assert failed"

    digest = service.archive_conversation(conversation, [done, failed])

    assert digest.kind is MemoryKind.SESSION_DIGEST
    assert digest.scope_conversation_id == conversation.id
    assert "ASSISTANT 成功" in digest.content
    assert "VERIFY 失败" in digest.content


def _make_app_client(
    memory_store: InMemoryMemoryStore,
) -> tuple[TestClient, InMemoryTaskStore, InMemoryConversationStore, MemoryService]:
    task_store = InMemoryTaskStore()
    conversation_store = InMemoryConversationStore()
    repo_store = InMemoryRepoStore()
    memory_service = MemoryService(memory_store, repo_store)
    app = create_app(
        store=task_store,
        conversation_store=conversation_store,
        repo_store=repo_store,
        supervisor_factory=lambda: build_supervisor(
            agents=default_agents(),
            router=RuleIntentRouter(),
        ),
        memory_service=memory_service,
        digest_async=False,
    )
    return TestClient(app), task_store, conversation_store, memory_service


def _wait_for_terminal(client: TestClient, task_id: str, user_id: str = "alice") -> dict:
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        body = client.get(
            f"/api/tasks/{task_id}", headers={"X-User-Id": user_id}
        ).json()
        if body["status"] in {"SUCCESS", "FAILED"}:
            return body
        time.sleep(0.05)
    raise AssertionError(f"任务 {task_id} 未在超时时间内结束")


def test_task_runner_writes_memory_at_terminal(tmp_path) -> None:
    memory_store = InMemoryMemoryStore()
    service = MemoryService(memory_store)
    supervisor = build_supervisor(agents=default_agents(), router=RuleIntentRouter())
    store = InMemoryTaskStore()
    runner = TaskRunner(store, TaskEventBus(), lambda: supervisor, memory_service=service)
    task = Task(
        type=TaskType.BUILD,
        user_id="alice",
        request={"message": "生成一个天气脚本"},
    )
    store.create(task)

    runner.run(task)

    assert task.status is TaskStatus.SUCCESS
    entries = memory_store.list("alice", kind=MemoryKind.TASK)
    assert len(entries) == 1
    assert entries[0].task_id == task.id
    assert entries[0].payload["agent"] == "build"


def test_memory_api_crud_and_user_isolation() -> None:
    client, _, _, _ = _make_app_client(InMemoryMemoryStore())
    with client:
        created = client.post(
            "/api/memory/entries",
            json={"topic": "comment_style", "content": "代码注释用中文"},
            headers={"X-User-Id": "alice"},
        )
        assert created.status_code == 201
        entry_id = created.json()["id"]

        assert len(client.get("/api/memory", headers={"X-User-Id": "alice"}).json()) == 1
        assert client.get("/api/memory", headers={"X-User-Id": "bob"}).json() == []
        assert (
            client.delete(f"/api/memory/{entry_id}", headers={"X-User-Id": "bob"}).status_code
            == 404
        )
        assert (
            client.delete(
                f"/api/memory/{entry_id}", headers={"X-User-Id": "alice"}
            ).status_code
            == 204
        )
        assert (
            client.delete(
                f"/api/memory/{entry_id}", headers={"X-User-Id": "alice"}
            ).status_code
            == 404
        )


def test_memory_search_api_ranks_by_query() -> None:
    client, _, _, _ = _make_app_client(InMemoryMemoryStore())
    with client:
        client.post(
            "/api/memory/entries",
            json={"topic": "tone", "content": "回复要简洁直接"},
            headers={"X-User-Id": "alice"},
        )
        client.post(
            "/api/memory/entries",
            json={"topic": "stack", "content": "喜欢用 FastAPI 和 PostgreSQL"},
            headers={"X-User-Id": "alice"},
        )
        hits = client.get(
            "/api/memory",
            params={"q": "FastAPI 技术栈"},
            headers={"X-User-Id": "alice"},
        ).json()
        assert hits
        assert hits[0]["topic"] == "stack"


def test_conversation_archive_endpoint_sets_archived_and_digest() -> None:
    client, _, _, memory_service = _make_app_client(InMemoryMemoryStore())
    with client:
        conversation = client.post(
            "/api/conversations",
            json={"title": "调研"},
            headers={"X-User-Id": "alice"},
        ).json()
        created = client.post(
            f"/api/conversations/{conversation['id']}/messages",
            json={"message": "介绍一下这个平台"},
            headers={"X-User-Id": "alice"},
        ).json()
        _wait_for_terminal(client, created["id"])

        archived = client.post(
            f"/api/conversations/{conversation['id']}/archive",
            headers={"X-User-Id": "alice"},
        )
        assert archived.status_code == 200
        assert archived.json()["conversation"]["archived_at"] is not None

        digests = memory_service.list_memory(
            "alice", kind=MemoryKind.SESSION_DIGEST
        )
        assert len(digests) == 1
        assert digests[0].scope_conversation_id == conversation["id"]

        again = client.post(
            f"/api/conversations/{conversation['id']}/archive",
            headers={"X-User-Id": "alice"},
        )
        assert again.status_code == 409


def test_digest_endpoint_extracts_memory_without_archiving() -> None:
    client, _, _, memory_service = _make_app_client(InMemoryMemoryStore())
    with client:
        conversation = client.post(
            "/api/conversations",
            json={"title": "长期记忆"},
            headers={"X-User-Id": "alice"},
        ).json()
        created = client.post(
            f"/api/conversations/{conversation['id']}/messages",
            json={"message": "我偏好 Python 类型标注"},
            headers={"X-User-Id": "alice"},
        ).json()
        _wait_for_terminal(client, created["id"])

        response = client.post(
            f"/api/conversations/{conversation['id']}/digest",
            headers={"X-User-Id": "alice"},
        )
        assert response.status_code == 200
        assert response.json()["conversation"]["archived_at"] is None

        rows = client.get(
            "/api/conversations", headers={"X-User-Id": "alice"}
        ).json()
        assert any(row["id"] == conversation["id"] for row in rows)  # 历史仍可见
        digests = memory_service.list_memory(
            "alice", kind=MemoryKind.SESSION_DIGEST
        )
        assert len(digests) == 1
        assert digests[0].scope_conversation_id == conversation["id"]


def test_digest_endpoint_async_dispatches_worker_job() -> None:
    memory_store = InMemoryMemoryStore()
    dispatched: list[str] = []
    with TestClient(
        create_app(
            store=InMemoryTaskStore(),
            conversation_store=InMemoryConversationStore(),
            repo_store=InMemoryRepoStore(),
            supervisor_factory=lambda: build_supervisor(
                agents=default_agents(),
                router=RuleIntentRouter(),
            ),
            memory_service=MemoryService(memory_store, InMemoryRepoStore()),
            digest_async=True,
            digest_dispatcher=dispatched.append,
        )
    ) as client:
        conversation = client.post(
            "/api/conversations",
            json={},
            headers={"X-User-Id": "alice"},
        ).json()
        response = client.post(
            f"/api/conversations/{conversation['id']}/digest",
            headers={"X-User-Id": "alice"},
        )
        assert response.status_code == 200
        assert response.json()["status"] == "queued"
        assert dispatched == [conversation["id"]]
        # 异步未完成前不应产生摘要
        assert len(memory_store.list("alice")) == 0


def test_memory_entries_get_default_retention() -> None:
    service = MemoryService(InMemoryMemoryStore())
    now = time.time()
    task_entry = service.record_task_memory(
        _make_task(message="生成 LRU", status=TaskStatus.SUCCESS)
    )
    profile = service.save_profile("alice", "style", "注释用中文")
    digest = service.record_session_digest(
        "alice", "conv-1", "会话一", "摘要"
    )
    assert task_entry.expires_at is not None
    assert task_entry.expires_at <= now + 7 * 24 * 3600
    assert profile.expires_at <= now + 30 * 24 * 3600
    assert digest.expires_at <= now + 14 * 24 * 3600


def test_expire_due_marks_and_drops_vector() -> None:
    store = InMemoryMemoryStore()
    indexer = _FakeMemoryIndexer()
    service = MemoryService(store, indexer=indexer)
    entry = service.save_profile("alice", "style", "注释用中文")
    entry.expires_at = time.time() - 1
    store.update(entry)

    assert service.expire_due() == 1
    refreshed = store.get(entry.id)
    assert refreshed.status is MemoryStatus.EXPIRED
    assert entry.id in indexer.dropped
    # 过期后不再进入 ACTIVE 召回
    assert store.list("alice") == []


def test_expire_repo_and_conversation_cascade() -> None:
    store = InMemoryMemoryStore()
    indexer = _FakeMemoryIndexer()
    service = MemoryService(store, indexer=indexer)
    repo_task = service.record_task_memory(
        _make_task(message="仓库任务", status=TaskStatus.SUCCESS)
    )
    repo_task.scope_repo_id = "repo-1"
    store.update(repo_task)
    conv_task = service.record_task_memory(
        _make_task(message="会话任务", status=TaskStatus.SUCCESS)
    )
    conv_task.scope_conversation_id = "conv-1"
    store.update(conv_task)

    assert service.expire_repo_memory("alice", "repo-1") == 1
    assert service.expire_conversation_tasks("alice", "conv-1") == 1
    assert store.get(repo_task.id).status is MemoryStatus.EXPIRED
    assert store.get(conv_task.id).status is MemoryStatus.EXPIRED


def test_conversation_tasks_takes_recent_by_position_and_excludes_window() -> None:
    store = InMemoryMemoryStore()
    service = MemoryService(store)
    for index in range(3):
        entry = MemoryEntry(
            owner="alice",
            kind=MemoryKind.TASK,
            source="task_terminal",
            title=f"任务 {index}",
            content=f"摘要 {index}",
            scope_conversation_id="conv-1",
            task_id=f"task-{index}",
        )
        entry.updated_at = 100.0 + index
        store.create(entry)

    # 窗口内（task-2）排除；其余按更新时间倒序取 2 条
    result = service.conversation_tasks(
        "alice",
        "conv-1",
        exclude_task_ids={"task-2"},
        limit=2,
    )
    assert [entry.task_id for entry in result] == ["task-1", "task-0"]


def test_owner_profile_only_unbound_and_ordered() -> None:
    store = InMemoryMemoryStore()
    service = MemoryService(store)
    for index, scope in enumerate([None, "repo-a", "conv-1"]):
        entry = MemoryEntry(
            owner="alice",
            kind=MemoryKind.PROFILE,
            source="explicit",
            topic=f"topic-{index}",
            title=f"偏好 {index}",
            content="内容",
            scope_repo_id=None if scope != "repo-a" else "repo-a",
            scope_conversation_id=None if scope != "conv-1" else "conv-1",
        )
        entry.updated_at = 100.0 + index
        store.create(entry)

    result = service.owner_profile("alice", limit=5)
    assert [entry.topic for entry in result] == ["topic-0"]


def test_compact_conversation_rolls_incrementally() -> None:
    store = InMemoryMemoryStore()
    service = MemoryService(store)

    def make_turn(index: int) -> Task:
        task = Task(
            type=TaskType.ASSISTANT,
            user_id="alice",
            request={"message": f"问题 {index}"},
        )
        task.id = f"task-{index}"
        task.conversation_id = "conv-1"
        task.status = TaskStatus.SUCCESS
        task.result = {"agent": "assistant", "answer": f"答案 {index}"}
        return task

    tasks = [make_turn(index) for index in range(8)]
    first = service.compact_conversation(
        "alice", "conv-1", tasks, window=6
    )
    assert first is not None
    assert "问题 0" in first.content
    assert "问题 1" in first.content
    assert "问题 2" not in first.content  # 窗口内不压缩

    # 无新过期轮次：幂等，不重复追加、不新版本
    again = service.compact_conversation("alice", "conv-1", tasks, window=6)
    assert again is not None and again.id == first.id

    # 新增两轮后：只增量压缩新过期轮次（问题 2/3），版本递增
    extended = [make_turn(index) for index in range(10)]
    rolled = service.compact_conversation("alice", "conv-1", extended, window=6)
    assert rolled is not None
    assert rolled.id != first.id
    assert rolled.version == first.version + 1
    assert "问题 2" in rolled.content
    assert store.get(first.id).status is MemoryStatus.SUPERSEDED


def test_compact_conversation_narrative_mode_uses_llm_every_interval(
    tmp_path,
    monkeypatch,
) -> None:
    from backend.memory import service as memory_service_module

    store = InMemoryMemoryStore()
    service = MemoryService(store)

    def make_turn(index: int) -> Task:
        task = Task(
            type=TaskType.ASSISTANT,
            user_id="alice",
            request={"message": f"轮次 {index}"},
        )
        task.id = f"task-{index}"
        task.conversation_id = "conv-n"
        task.status = TaskStatus.SUCCESS
        task.result = {"agent": "assistant", "answer": f"回答 {index}"}
        return task

    calls = {"n": 0}

    def fake_compact(existing, source):
        calls["n"] += 1
        return f"叙事摘要 v{calls['n']}：{source[:20]}"

    monkeypatch.setattr(memory_service_module, "llm_compact", fake_compact)

    first = service.compact_conversation(
        "alice",
        "conv-n",
        [make_turn(index) for index in range(11)],
        window=6,
        narrative=True,
    )
    assert first is not None
    assert calls["n"] == 1
    assert (first.payload or {}).get("source") == "narrative"
    assert first.content.startswith("叙事摘要 v1")

    # 再次仅少量新轮次：未达间隔不逐轮 LLM
    second = service.compact_conversation(
        "alice",
        "conv-n",
        [make_turn(index) for index in range(12)],
        window=6,
        narrative=True,
    )
    assert second is not None and second.id == first.id
    assert calls["n"] == 1
