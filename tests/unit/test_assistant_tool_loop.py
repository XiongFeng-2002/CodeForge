"""assistant 只读 tool loop：检索低置信 → search_code/read_file 自主精读。"""

from __future__ import annotations

import backend.agents.assistant.graph as assistant_graph_module
from backend.agents.assistant.graph import assistant_graph
from backend.agents.supervisor import SupervisorState
from backend.knowledge.repo import Repo, RepoStatus
from backend.knowledge.repo_store import InMemoryRepoStore


class _EmptyKnowledge:
    """首轮检索无命中 -> 触发只读工具循环。"""

    def __init__(self) -> None:
        self.search_calls = 0

    def search(
        self,
        repo,
        query,
        top_k=5,
        use_rerank=True,
        rerank_query=None,
    ):
        self.search_calls += 1
        return []


class _ToolLoopLLM:
    """第一轮调 search_code，第二轮调 read_file，第三轮收尾。"""

    def __init__(self) -> None:
        self.rounds = 0

    def generate_with_tools(self, messages, tools):
        self.rounds += 1
        names = [tool["function"]["name"] for tool in tools]
        assert names == ["search_code", "read_file"]
        if self.rounds == 1:
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": "call-search",
                        "name": "search_code",
                        "arguments": '{"query": "retry"}',
                    }
                ],
            }
        if self.rounds == 2:
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": "call-read",
                        "name": "read_file",
                        "arguments": '{"relative_path": "main.py"}',
                    }
                ],
            }
        return {"content": "证据已足够", "tool_calls": []}

    def generate(self, messages):
        return "[tool-answer] 已按工具观察回答"

    def stream(self, messages):
        yield self.generate(messages)


def _state(repo_path: str) -> SupervisorState:
    return {
        "task": {
            "id": "t-1",
            "user_id": "alice",
            "request": {
                "message": "解释 retry 函数的实现",
                "repo_path": repo_path,
            },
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


def _make_repo(tmp_path) -> InMemoryRepoStore:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "main.py").write_text(
        "def retry(call, times=3):\n"
        "    for _ in range(times):\n"
        "        try:\n"
        "            return call()\n"
        "        except Exception:\n"
        "            continue\n"
        "    raise RuntimeError('retry failed')\n",
        encoding="utf-8",
    )
    repo_store = InMemoryRepoStore()
    repo_store.create(
        Repo(
            user_id="alice",
            repo_path=str(root.resolve()),
            name="repo",
            status=RepoStatus.READY,
        )
    )
    return repo_store


def test_assistant_tool_loop_locates_code_when_retrieval_empty(
    tmp_path, monkeypatch
) -> None:
    repo_store = _make_repo(tmp_path)
    repo = repo_store.list("alice")[0]
    knowledge = _EmptyKnowledge()
    llm = _ToolLoopLLM()
    monkeypatch.setattr(assistant_graph_module, "create_llm_provider", lambda: llm)

    graph = assistant_graph(repo_store=repo_store, knowledge=knowledge)
    result = graph.invoke(_state(repo.repo_path))

    assert result["status"] == "SUCCESS"
    res = result["result"]
    assert res["grounded"] is True
    assert res["evidence"][0]["rel_path"] == "main.py"
    assert {hit["tool"] for hit in res["evidence"]} == {
        "read_file",
        "search_code",
    }
    assert "[tool-answer]" in res["answer"]

    loop_events = [
        event for event in result["events"] if event["type"] == "assistant_tool_loop"
    ]
    assert len(loop_events) == 1
    assert loop_events[0]["payload"]["rounds"] == 3
    assert loop_events[0]["payload"]["tools"] == ["read_file", "search_code"]

    tool_events = [
        event for event in result["events"] if event["type"] == "assistant_tool"
    ]
    assert [event["payload"]["tool"] for event in tool_events] == [
        "search_code",
        "read_file",
    ]
    assert all(event["payload"]["ok"] is True for event in tool_events)
    # 首轮空 + RRF 保底也空 → 才进入工具循环
    assert knowledge.search_calls == 2


def test_assistant_tool_loop_probe_failure_degrades(tmp_path, monkeypatch) -> None:
    repo_store = _make_repo(tmp_path)
    repo = repo_store.list("alice")[0]
    knowledge = _EmptyKnowledge()

    class _FailingProbeLLM:
        def generate_with_tools(self, messages, tools):
            raise RuntimeError("tool api unavailable")

        def generate(self, messages):
            return "[fallback] 通用回答"

        def stream(self, messages):
            yield self.generate(messages)

    monkeypatch.setattr(
        assistant_graph_module,
        "create_llm_provider",
        lambda: _FailingProbeLLM(),
    )
    graph = assistant_graph(repo_store=repo_store, knowledge=knowledge)
    result = graph.invoke(_state(repo.repo_path))

    assert result["status"] == "SUCCESS"
    tool_events = [
        event for event in result["events"] if event["type"] == "assistant_tool"
    ]
    assert tool_events
    assert tool_events[0]["payload"]["ok"] is False
    assert tool_events[0]["payload"]["phase"] == "probe"
    assert "tool api unavailable" in tool_events[0]["payload"]["error"]
    assert result["result"]["grounded"] is False
