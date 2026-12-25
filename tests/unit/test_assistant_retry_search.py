"""低置信自适应重搜：首轮证据不足 → 改写 query 二次检索并择优。"""

from __future__ import annotations

from pathlib import Path

import backend.agents.assistant.graph as assistant_graph_module
from backend.agents.assistant.graph import (
    LOW_CONFIDENCE_RERANK_SCORE,
    _low_confidence,
    _top_score,
    assistant_graph,
)
from backend.agents.supervisor import SupervisorState
from backend.knowledge.repo import Repo, RepoStatus
from backend.knowledge.repo_store import InMemoryRepoStore


def _hit(rel_path: str, score: float) -> dict:
    return {
        "chunk_id": f"{rel_path}:1",
        "rel_path": rel_path,
        "start_line": 1,
        "end_line": 2,
        "text": "def run(): pass",
        "score": score,
        "rerank_score": score,
    }


def _state(repo_path: str) -> SupervisorState:
    return {
        "task": {
            "id": "t-1",
            "user_id": "alice",
            "conversation_id": None,
            "request": {
                "message": "解释 retry 的错误处理是怎么做的",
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


class _RetryKnowledge:
    def __init__(self) -> None:
        self.queries: list[str] = []
        self.rerank_queries: list[str | None] = []

    def search(
        self,
        repo,
        query,
        top_k=5,
        use_rerank=True,
        rerank_query=None,
    ):
        self.queries.append(query)
        self.rerank_queries.append(rerank_query)
        if len(self.queries) == 1:
            return [_hit("low.py", 0.05)]
        return [_hit("retry.py", 0.98)]


class _RetryUnderstanding:
    def rewrite(self, message, previous_message=None, history=None):
        return message

    def rewrite_any(self, message, history=None):
        return f"{message} —— 代码实现细节"


class _RrfFallbackKnowledge:
    """首轮低分、改写重搜无改善、第三次 RRF 保底命中。"""

    def __init__(self) -> None:
        self.queries: list[str] = []
        self.rerank_queries: list[str | None] = []

    def search(
        self,
        repo,
        query,
        top_k=5,
        use_rerank=True,
        rerank_query=None,
    ):
        self.queries.append(query)
        self.rerank_queries.append(rerank_query if use_rerank else None)
        if len(self.queries) == 1:
            return [_hit("low.py", 0.05)]
        if len(self.queries) == 2:
            return [_hit("retry.py", 0.04)]
        hit = _hit("rrf.py", 0.9)
        hit.pop("rerank_score")  # RRF 序不携带 rerank 分
        return [hit]


def test_low_confidence_helpers() -> None:
    assert _low_confidence([]) is True
    assert _low_confidence([_hit("a.py", 0.1)]) is True
    assert _low_confidence([_hit("a.py", 0.9)]) is False
    assert _top_score([_hit("a.py", 0.1), _hit("b.py", 0.9)]) == 0.9
    assert LOW_CONFIDENCE_RERANK_SCORE == 0.2


def test_assistant_retries_search_when_low_confidence(tmp_path, monkeypatch) -> None:
    root = Path(tmp_path / "repo")
    root.mkdir()
    (root / "retry.py").write_text("def retry(): pass", encoding="utf-8")
    repo_store = InMemoryRepoStore()
    repo_store.create(
        Repo(
            user_id="alice",
            repo_path=str(root),
            name="repo",
            status=RepoStatus.READY,
        )
    )
    repo = repo_store.list("alice")[0]
    knowledge = _RetryKnowledge()
    monkeypatch.setattr(
        assistant_graph_module,
        "create_query_understanding",
        lambda: _RetryUnderstanding(),
    )

    graph = assistant_graph(repo_store=repo_store, knowledge=knowledge)
    result = graph.invoke(_state(repo.repo_path))

    assert result["status"] == "SUCCESS"
    assert len(knowledge.queries) == 2
    assert result["result"]["evidence"][0]["rel_path"] == "retry.py"
    # 口径：Q2（改写 query）只进第二轮召回；两轮 rerank 都锚定 Q1（消歧 query）
    assert knowledge.queries[1] != knowledge.queries[0]
    assert knowledge.rerank_queries[0] == knowledge.queries[0]
    assert knowledge.rerank_queries[1] == knowledge.queries[0]
    retry_events = [
        event for event in result["events"] if event["type"] == "assistant_retry_search"
    ]
    assert len(retry_events) == 1
    assert retry_events[0]["payload"]["first_top"] == 0.05
    assert retry_events[0]["payload"]["second_top"] == 0.98


def test_assistant_falls_back_to_rrf_when_retry_still_low(
    tmp_path, monkeypatch
) -> None:
    root = Path(tmp_path / "repo")
    root.mkdir()
    (root / "rrf.py").write_text("def scan(): pass", encoding="utf-8")
    repo_store = InMemoryRepoStore()
    repo_store.create(
        Repo(
            user_id="alice",
            repo_path=str(root),
            name="repo",
            status=RepoStatus.READY,
        )
    )
    repo = repo_store.list("alice")[0]
    knowledge = _RrfFallbackKnowledge()
    monkeypatch.setattr(
        assistant_graph_module,
        "create_query_understanding",
        lambda: _RetryUnderstanding(),
    )

    graph = assistant_graph(repo_store=repo_store, knowledge=knowledge)
    result = graph.invoke(_state(repo.repo_path))

    assert result["status"] == "SUCCESS"
    assert result["result"]["evidence"][0]["rel_path"] == "rrf.py"
    assert len(knowledge.queries) == 3
    # 口径：RRF 保底用 Q1，不携带改写 query
    assert knowledge.queries[2] == knowledge.queries[0]
    assert knowledge.rerank_queries[2] is None
    fallback_events = [
        event
        for event in result["events"]
        if event["type"] == "assistant_rrf_fallback"
    ]
    assert len(fallback_events) == 1
    assert fallback_events[0]["payload"]["rerank_top"] == 0.05
    loop_events = [
        event for event in result["events"] if event["type"] == "assistant_tool_loop"
    ]
    assert loop_events == []
