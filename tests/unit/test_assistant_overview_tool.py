"""Assistant 概览工具：repository_summary 触发、降级与路由正确性。"""

from __future__ import annotations

from pathlib import Path

import backend.agents.assistant.graph as assistant_graph_module
from backend.agents.assistant.graph import REPOSITORY_SUMMARY_SCHEMA, assistant_graph
from backend.agents.intent import RuleIntentRouter
from backend.agents.supervisor import SupervisorState
from backend.knowledge.repo import Repo, RepoStatus
from backend.knowledge.repo_store import InMemoryRepoStore


class _OverviewLLM:
    """探测轮返回 repository_summary 调用；终答轮回显最后一条消息。"""

    def __init__(self) -> None:
        self.probe_calls = 0

    def generate_with_tools(self, messages, tools):
        self.probe_calls += 1
        assert tools == [REPOSITORY_SUMMARY_SCHEMA]
        return {
            "content": "",
            "tool_calls": [
                {"id": "call-1", "name": "repository_summary", "arguments": "{}"}
            ],
        }

    def generate(self, messages):
        last = messages[-1]["content"]
        return f"[overview] {last}"

    def stream(self, messages):
        yield self.generate(messages)


class _DeclineLLM:
    """探测轮不调用工具：应降级普通检索路径。"""

    def generate_with_tools(self, messages, tools):
        return {"content": "直接回答", "tool_calls": []}

    def generate(self, messages):
        last = messages[-1]["content"]
        return f"[normal] {last[:80]}"

    def stream(self, messages):
        yield self.generate(messages)


class _ProbeFailingLLM:
    """工具探测抛错：应记录 probe 失败事件并降级普通检索。"""

    def generate_with_tools(self, messages, tools):
        raise RuntimeError("tool api unavailable")

    def generate(self, messages):
        last = messages[-1]["content"]
        return f"[normal] {last[:80]}"

    def stream(self, messages):
        yield self.generate(messages)


class _NoSearchKnowledge:
    """概览路径不应触发向量检索：若触发立即失败。"""

    def search(self, *args, **kwargs):
        raise AssertionError("概览工具路径不应调用 knowledge.search")


class _HitKnowledge:
    def search(
        self,
        repo,
        query,
        top_k=5,
        use_rerank=True,
        rerank_query=None,
    ):
        return [
            {
                "chunk_id": "c1",
                "rel_path": "main.py",
                "start_line": 1,
                "end_line": 3,
                "text": "def run():\n    return 'ok'\n",
                "score": 0.9,
            }
        ]


def _state(message: str, repo_path: str | None = None) -> SupervisorState:
    return {
        "task": {
            "id": "t-1",
            "user_id": "alice",
            "request": {"message": message, "repo_path": repo_path},
        },
        "events": [],
        "handoff_count": 0,
        "max_handoffs": 6,
        "current_agent": "assistant",
        "status": None,
        "result": None,
        "error": None,
        "handoff": None,
        "worker_state": {},
    }


def _ready_repo_store(tmp_path: Path) -> InMemoryRepoStore:
    root = tmp_path / "sample"
    (root / "docs").mkdir(parents=True, exist_ok=True)
    (root / "main.py").write_text(
        '"""入口模块。"""\n\ndef run():\n    return "ok"\n', encoding="utf-8"
    )
    (root / "docs" / "guide.md").write_text("# 使用说明\n", encoding="utf-8")

    repo_store = InMemoryRepoStore()
    repo_store.create(
        Repo(
            user_id="alice",
            repo_path=str(root.resolve()),
            name="sample",
            status=RepoStatus.READY,
        )
    )
    return repo_store


def test_overview_question_calls_repo_summary_tool(tmp_path, monkeypatch) -> None:
    repo_store = _ready_repo_store(tmp_path)
    repo = repo_store.list("alice")[0]
    llm = _OverviewLLM()
    monkeypatch.setattr(assistant_graph_module, "create_llm_provider", lambda: llm)

    graph = assistant_graph(repo_store=repo_store, knowledge=_NoSearchKnowledge())
    result = graph.invoke(_state("这个仓库有哪些模块？", repo.repo_path))

    assert result["status"] == "SUCCESS"
    res = result["result"]
    assert res["overview"] == {"used": True, "source": "repository_summary"}
    assert res["grounded"] is True
    assert res["repo"] == {"id": repo.id, "name": "sample"}
    assert "main.py" in res["answer"]
    assert "docs/guide.md" in res["answer"]

    tool_events = [e for e in result["events"] if e["type"] == "assistant_tool"]
    assert len(tool_events) == 1
    payload = tool_events[0]["payload"]
    assert payload["tool"] == "repository_summary"
    assert payload["phase"] == "execute"
    assert payload["ok"] is True
    assert payload["probe_ms"] >= 0
    assert payload["execute_ms"] < 2000
    assert "main.py" in payload["preview"]
    assert payload["file_count"] == 2
    assert llm.probe_calls == 1


def test_overview_question_without_repo_binding_falls_back(tmp_path, monkeypatch) -> None:
    """未绑定仓库：不触发工具，走普通回答（不崩溃）。"""
    repo_store = InMemoryRepoStore()
    llm = _DeclineLLM()
    monkeypatch.setattr(assistant_graph_module, "create_llm_provider", lambda: llm)

    graph = assistant_graph(repo_store=repo_store, knowledge=_HitKnowledge())
    result = graph.invoke(_state("这个仓库有哪些模块？"))

    assert result["status"] == "SUCCESS"
    res = result["result"]
    assert "overview" not in res
    assert res["grounded"] is False
    assert res["answer"]


def test_model_declining_tool_degrades_to_retrieval(tmp_path, monkeypatch) -> None:
    repo_store = _ready_repo_store(tmp_path)
    repo = repo_store.list("alice")[0]
    llm = _DeclineLLM()
    monkeypatch.setattr(assistant_graph_module, "create_llm_provider", lambda: llm)

    graph = assistant_graph(repo_store=repo_store, knowledge=_HitKnowledge())
    result = graph.invoke(_state("这个仓库有哪些模块？", repo.repo_path))

    assert result["status"] == "SUCCESS"
    res = result["result"]
    assert "overview" not in res
    assert res["grounded"] is True
    assert res["evidence"][0]["rel_path"] == "main.py"
    retrieved = [e for e in result["events"] if e["type"] == "assistant_retrieved"]
    assert retrieved and retrieved[0]["payload"]["evidence_count"] == 1


def test_probe_failure_records_event_and_degrades(tmp_path, monkeypatch) -> None:
    repo_store = _ready_repo_store(tmp_path)
    repo = repo_store.list("alice")[0]
    llm = _ProbeFailingLLM()
    monkeypatch.setattr(assistant_graph_module, "create_llm_provider", lambda: llm)

    graph = assistant_graph(repo_store=repo_store, knowledge=_HitKnowledge())
    result = graph.invoke(_state("这个仓库有哪些模块？", repo.repo_path))

    assert result["status"] == "SUCCESS"
    tool_events = [e for e in result["events"] if e["type"] == "assistant_tool"]
    assert len(tool_events) == 1
    payload = tool_events[0]["payload"]
    assert payload["ok"] is False
    assert payload["phase"] == "probe"
    assert "tool api unavailable" in payload["error"]
    # 降级到普通检索，仍给出带证据的回答
    assert result["result"]["grounded"] is True
    assert result["result"]["evidence"][0]["rel_path"] == "main.py"


def test_router_routes_overview_phrases_to_assistant() -> None:
    router = RuleIntentRouter()
    overview_questions = (
        "这个仓库有哪些模块？",
        "仓库有什么功能",
        "帮我看看模块划分",
        "梳理一下目录结构",
    )
    for question in overview_questions:
        assert router.route(question, {"repo_path": "/tmp/repo"}) == "assistant"

    # 真正的 build 请求不应被概览短语劫持
    assert router.route("帮我实现一个订单模块", {"repo_path": "/tmp/repo"}) == "build"
