"""会话层测试：多轮消息 / 引用解析 / 用户隔离 / resume 守卫。"""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from backend.agents.intent import RuleIntentRouter
from backend.agents.stubs import default_agents
from backend.agents.supervisor import build_supervisor
from backend.api.app import create_app
from backend.db.conversation_store import InMemoryConversationStore
from backend.db.store import InMemoryTaskStore
from backend.harness.conversation import build_retrieval_query
from backend.harness.task import TaskStatus
from backend.knowledge.repo import Repo
from backend.knowledge.repo_store import InMemoryRepoStore


def _make_client(store: InMemoryTaskStore | None = None) -> TestClient:
    return TestClient(
        create_app(
            store=store or InMemoryTaskStore(),
            conversation_store=InMemoryConversationStore(),
            repo_store=InMemoryRepoStore(),
            supervisor_factory=lambda: build_supervisor(
                agents=default_agents(), router=RuleIntentRouter()
            ),
        )
    )


def _wait_for_terminal(client: TestClient, task_id: str, timeout: float = 8.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/tasks/{task_id}")
        assert response.status_code == 200
        body = response.json()
        if body["status"] in {"SUCCESS", "FAILED"}:
            return body
        time.sleep(0.05)
    raise AssertionError(f"任务 {task_id} 未在 {timeout}s 内结束")


def test_create_conversation_and_first_message() -> None:
    with _make_client() as client:
        conversation = client.post(
            "/api/conversations", json={"title": "天气应用"}
        ).json()
        assert conversation["id"]
        assert conversation["user_id"] == "anonymous"

        task = client.post(
            f"/api/conversations/{conversation['id']}/messages",
            json={"message": "帮我实现一个用户登录模块"},
        ).json()
        assert task["conversation_id"] == conversation["id"]
        assert task["type"] == "BUILD"
        assert task["referenced_task_id"] is None


def test_followup_gets_referenced_task_and_routes_build() -> None:
    with _make_client() as client:
        conversation = client.post("/api/conversations", json={}).json()
        first = client.post(
            f"/api/conversations/{conversation['id']}/messages",
            json={"message": "帮我设计一个天气提醒应用"},
        ).json()
        _wait_for_terminal(client, first["id"])

        followup = client.post(
            f"/api/conversations/{conversation['id']}/messages",
            json={"message": "对了，在输出的开头加上日期"},
        ).json()
        assert followup["referenced_task_id"] == first["id"]
        assert followup["type"] == "BUILD"


def test_unrelated_question_has_no_reference() -> None:
    with _make_client() as client:
        conversation = client.post("/api/conversations", json={}).json()
        client.post(
            f"/api/conversations/{conversation['id']}/messages",
            json={"message": "帮我设计一个天气提醒应用"},
        )

        question = client.post(
            f"/api/conversations/{conversation['id']}/messages",
            json={"message": "我想知道最新的 agent 技术"},
        ).json()
        assert question["referenced_task_id"] is None
        assert question["type"] == "ASSISTANT"


def test_get_conversation_includes_tasks() -> None:
    with _make_client() as client:
        conversation = client.post("/api/conversations", json={}).json()
        client.post(
            f"/api/conversations/{conversation['id']}/messages",
            json={"message": "帮我设计一个天气提醒应用"},
        )
        client.post(
            f"/api/conversations/{conversation['id']}/messages",
            json={"message": "我想知道最新的 agent 技术"},
        )

        detail = client.get(f"/api/conversations/{conversation['id']}").json()
        assert len(detail["tasks"]) == 2
        assert all(task["conversation_id"] == conversation["id"] for task in detail["tasks"])


def test_list_conversations_returns_latest_first_with_preview() -> None:
    with _make_client() as client:
        first = client.post("/api/conversations", json={"title": "会话一"}).json()
        second = client.post("/api/conversations", json={}).json()
        task = client.post(
            f"/api/conversations/{second['id']}/messages",
            json={"message": "帮我设计一个天气提醒应用"},
        ).json()
        _wait_for_terminal(client, task["id"])

        rows = client.get("/api/conversations").json()
        assert [row["id"] for row in rows] == [second["id"], first["id"]]
        by_id = {row["id"]: row for row in rows}
        assert by_id[second["id"]]["preview"] == "帮我设计一个天气提醒应用"
        assert by_id[second["id"]]["task_count"] == 1
        assert by_id[first["id"]]["task_count"] == 0


def test_first_message_sets_default_title() -> None:
    with _make_client() as client:
        conversation = client.post("/api/conversations", json={}).json()
        client.post(
            f"/api/conversations/{conversation['id']}/messages",
            json={"message": "帮我实现一个非常长的天气提醒应用模块"},
        )
        detail = client.get(f"/api/conversations/{conversation['id']}").json()
        assert detail["conversation"]["title"] == "帮我实现一个非常长的天气提醒应用模块"


def test_rename_conversation() -> None:
    with _make_client() as client:
        conversation = client.post(
            "/api/conversations", json={"title": "旧标题"}
        ).json()
        renamed = client.post(
            f"/api/conversations/{conversation['id']}/rename",
            json={"title": "新标题"},
        ).json()
        assert renamed["title"] == "新标题"

        assert (
            client.post(
                f"/api/conversations/{conversation['id']}/rename",
                json={"title": "越权"},
                headers={"X-User-Id": "bob"},
            ).status_code
            == 403
        )


def test_delete_repo_archives_bound_conversations(tmp_path) -> None:
    """仓库解绑联动：绑定该仓库的会话归档，通用会话不受影响。"""
    repo_root = tmp_path / "proj"
    repo_root.mkdir()
    repos = InMemoryRepoStore()
    repo = Repo(
        user_id="alice",
        name="proj",
        repo_path=str(repo_root),
    )
    repos.create(repo)
    conv_store = InMemoryConversationStore()
    with TestClient(
        create_app(
            store=InMemoryTaskStore(),
            conversation_store=conv_store,
            repo_store=repos,
            supervisor_factory=lambda: build_supervisor(
                agents=default_agents(), router=RuleIntentRouter()
            ),
        )
    ) as client:
        bound = client.post(
            "/api/conversations",
            json={"repo_path": str(repo_root)},
            headers={"X-User-Id": "alice"},
        ).json()
        general = client.post(
            "/api/conversations",
            json={},
            headers={"X-User-Id": "alice"},
        ).json()

        assert (
            client.delete(
                f"/api/repos/{repo.id}",
                headers={"X-User-Id": "alice"},
            ).status_code
            == 204
        )
        rows = client.get(
            "/api/conversations", headers={"X-User-Id": "alice"}
        ).json()
        assert [row["id"] for row in rows] == [general["id"]]
        assert conv_store.get(bound["id"]).archived_at is not None


def test_update_conversation_binding_switches_repo(tmp_path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    repos = InMemoryRepoStore()
    repo = Repo(
        user_id="alice",
        name="proj",
        repo_path=str(root),
    )
    repos.create(repo)
    with TestClient(
        create_app(
            store=InMemoryTaskStore(),
            conversation_store=InMemoryConversationStore(),
            repo_store=repos,
            supervisor_factory=lambda: build_supervisor(
                agents=default_agents(), router=RuleIntentRouter()
            ),
        )
    ) as client:
        conversation = client.post(
            "/api/conversations",
            json={},
            headers={"X-User-Id": "alice"},
        ).json()
        bound = client.post(
            f"/api/conversations/{conversation['id']}/binding",
            json={"repo_path": str(root)},
            headers={"X-User-Id": "alice"},
        ).json()
        assert bound["repo_path"] == str(root)

        # 切回通用会话（不重开）
        general = client.post(
            f"/api/conversations/{conversation['id']}/binding",
            json={"repo_path": None},
            headers={"X-User-Id": "alice"},
        ).json()
        assert general["repo_path"] is None

        # 越权 / 无效仓库
        assert (
            client.post(
                f"/api/conversations/{conversation['id']}/binding",
                json={"repo_path": str(root)},
                headers={"X-User-Id": "bob"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/conversations/{conversation['id']}/binding",
                json={"repo_path": str(tmp_path / "ghost")},
                headers={"X-User-Id": "alice"},
            ).status_code
            == 400
        )


def test_user_isolation_across_conversations_and_tasks() -> None:
    with _make_client() as client:
        conversation = client.post(
            "/api/conversations", json={}, headers={"X-User-Id": "alice"}
        ).json()
        task = client.post(
            f"/api/conversations/{conversation['id']}/messages",
            json={"message": "帮我实现一个登录模块"},
            headers={"X-User-Id": "alice"},
        ).json()

        # bob 无权访问 alice 的会话 / 任务 / 事件流
        assert (
            client.get(
                f"/api/conversations/{conversation['id']}",
                headers={"X-User-Id": "bob"},
            ).status_code
            == 403
        )
        assert (
            client.get(f"/api/tasks/{task['id']}", headers={"X-User-Id": "bob"}).status_code
            == 403
        )
        assert (
            client.get(f"/api/tasks/{task['id']}/events", headers={"X-User-Id": "bob"}).status_code
            == 403
        )
        # bob 的任务列表看不到 alice 的任务
        bob_tasks = client.get("/api/tasks", headers={"X-User-Id": "bob"}).json()
        assert all(item["user_id"] == "bob" for item in bob_tasks)
        assert all(item["id"] != task["id"] for item in bob_tasks)


def test_message_while_waiting_human_is_rejected_not_new_task() -> None:
    store = InMemoryTaskStore()
    with _make_client(store=store) as client:
        conversation = client.post("/api/conversations", json={}).json()
        task = client.post(
            f"/api/conversations/{conversation['id']}/messages",
            json={"message": "帮我实现一个登录模块"},
        ).json()
        _wait_for_terminal(client, task["id"])

        # 模拟任务进入交付交互（WAITING_HUMAN）
        stored = store.get(task["id"])
        stored.status = TaskStatus.WAITING_HUMAN
        store.update(stored)

        response = client.post(
            f"/api/conversations/{conversation['id']}/messages",
            json={"message": "打包成 zip 发给我"},
        )
        assert response.status_code == 409
        assert len(store.list()) == 1  # 没有新建任务


def test_conversation_repo_binding_ownership_and_consistency() -> None:
    """A 方案：会话绑定仓库（归属校验）+ 消息仓库必须与会话一致。"""
    repos = InMemoryRepoStore()
    repo = Repo(
        user_id="alice",
        name="proj",
        repo_path=r"D:\work\proj",
    )
    repos.create(repo)
    with TestClient(
        create_app(
            store=InMemoryTaskStore(),
            conversation_store=InMemoryConversationStore(),
            repo_store=repos,
            supervisor_factory=lambda: build_supervisor(
                agents=default_agents(), router=RuleIntentRouter()
            ),
        )
    ) as client:
        # alice 能绑定自己的仓库
        bound = client.post(
            "/api/conversations",
            json={"repo_path": r"D:\work\proj"},
            headers={"X-User-Id": "alice"},
        ).json()
        assert bound["repo_path"] == r"D:\work\proj"

        # bob 不能把 alice 的仓库绑到自己的会话
        denied = client.post(
            "/api/conversations",
            json={"repo_path": r"D:\work\proj"},
            headers={"X-User-Id": "bob"},
        )
        assert denied.status_code == 400

        # 仓库会话只接受同仓库消息
        mismatch = client.post(
            f"/api/conversations/{bound['id']}/messages",
            json={"message": "这个项目结构怎样", "repo_path": None},
            headers={"X-User-Id": "alice"},
        )
        assert mismatch.status_code == 409
        ok = client.post(
            f"/api/conversations/{bound['id']}/messages",
            json={"message": "这个项目结构怎样", "repo_path": r"D:\work\proj"},
            headers={"X-User-Id": "alice"},
        )
        assert ok.status_code == 201

        # 通用会话不接受绑定仓库的消息
        general = client.post(
            "/api/conversations",
            json={},
            headers={"X-User-Id": "alice"},
        ).json()
        mixed = client.post(
            f"/api/conversations/{general['id']}/messages",
            json={"message": "看下仓库", "repo_path": r"D:\work\proj"},
            headers={"X-User-Id": "alice"},
        )
        assert mixed.status_code == 409


def test_build_retrieval_query_resolves_pronoun_with_previous_turn() -> None:
    rewritten = build_retrieval_query(
        "那它的错误处理是怎么设计的呢",
        "解释一下 retry 函数做了什么",
    )
    assert rewritten == (
        "解释一下 retry 函数做了什么 —— 追问：那它的错误处理是怎么设计的呢"
    )

    # 无指代或无可引用上轮时保持原 query
    assert build_retrieval_query("实现一个 LRU 脚本", "解释一下 retry") == (
        "实现一个 LRU 脚本"
    )
    assert build_retrieval_query("它呢") == "它呢"
