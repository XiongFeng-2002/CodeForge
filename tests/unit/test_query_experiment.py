"""Query Rewriting 实验层测试：改写器行为与 search 的 rerank_query 分离。"""

from __future__ import annotations

import pytest

from backend.config import LLMSettings, QuerySettings
from backend.evaluation import query as query_module
from backend.evaluation.query import (
    IdentityQueryRewriter,
    LLMQueryRewriter,
    build_query_rewriter,
)
from backend.knowledge.embedding import MockEmbeddingProvider
from backend.knowledge.repo import Repo
from backend.knowledge.repo_store import InMemoryRepoStore
from backend.knowledge.retrieval.rerank import MockReranker
from backend.knowledge.service import KnowledgeService


class FakeLLM:
    def __init__(self, response: str | None = None, error: bool = False) -> None:
        self.response = response
        self.error = error
        self.seen_messages: list[list[dict]] = []

    def generate(self, messages: list[dict]) -> str:
        self.seen_messages.append(messages)
        if self.error:
            raise RuntimeError("llm down")
        return self.response or ""


def test_identity_rewriter_returns_query() -> None:
    rewriter = IdentityQueryRewriter()
    assert rewriter.rewrite("模糊口语问题") == "模糊口语问题"


def test_llm_rewriter_uses_llm_output() -> None:
    llm = FakeLLM(response="IGNORED_NAMES 排除 node_modules 与缓存目录")
    rewriter = LLMQueryRewriter(llm)  # type: ignore[arg-type]
    rewritten = rewriter.rewrite("依赖缓存会不会被收进知识库")
    assert rewritten == "IGNORED_NAMES 排除 node_modules 与缓存目录"
    assert llm.seen_messages[0][0]["role"] == "system"
    assert "依赖缓存会不会被收进知识库" in llm.seen_messages[0][-1]["content"]


def test_llm_rewriter_falls_back_on_empty_or_error() -> None:
    empty = LLMQueryRewriter(FakeLLM())  # type: ignore[arg-type]
    assert empty.rewrite("原问题") == "原问题"
    error = LLMQueryRewriter(FakeLLM(error=True))  # type: ignore[arg-type]
    assert error.rewrite("原问题") == "原问题"


def test_build_rewriter_baseline_is_identity() -> None:
    assert isinstance(build_query_rewriter("baseline"), IdentityQueryRewriter)


def test_build_rewriter_requires_real_llm_for_rewrite_modes() -> None:
    mock_settings = LLMSettings(provider="mock")
    for mode in ("rewrite-full", "rewrite-recall", "adaptive-rrf"):
        with pytest.raises(ValueError, match="真实 LLM"):
            build_query_rewriter(mode, llm_settings=mock_settings)


def test_resolve_query_llm_prefers_query_settings(monkeypatch) -> None:
    class FakeSettings:
        query = QuerySettings(
            _env_file=None,
            provider="openai-compatible",
            api_key="k",
            base_url="http://query-model",
            model_id="Qwen/Qwen3-8B",
        )
        llm = LLMSettings(provider="mock")

    monkeypatch.setattr(query_module, "get_settings", lambda: FakeSettings())
    resolved = query_module._resolve_query_llm()
    assert resolved.model_id == "Qwen/Qwen3-8B"
    assert resolved.base_url == "http://query-model"
    assert resolved.disable_thinking is True  # QUERY 默认关 thinking


def test_resolve_query_llm_falls_back_to_main_llm(monkeypatch) -> None:
    class FakeSettings:
        query = QuerySettings(_env_file=None)  # 显式禁用 .env，模拟未配置 QUERY_*
        llm = LLMSettings(
            provider="openai-compatible",
            model_id="main-model",
            _env_file=None,  # 不读 .env（避免 LLM_DISABLE_THINKING 干扰断言）
        )

    monkeypatch.setattr(query_module, "get_settings", lambda: FakeSettings())
    resolved = query_module._resolve_query_llm()
    assert resolved.model_id == "main-model"
    assert resolved.disable_thinking is False  # 回退主 LLM 不改变其行为


def test_build_rewriter_rejects_unknown_mode() -> None:
    with pytest.raises(ValueError, match="未知 query_mode"):
        build_query_rewriter("unknown")


class SpyReranker(MockReranker):
    def __init__(self) -> None:
        super().__init__()
        self.seen_queries: list[str] = []

    def rerank(self, query, documents, top_n=None):  # type: ignore[no-untyped-def]
        self.seen_queries.append(query)
        return super().rerank(query, documents, top_n)


def test_search_supports_separate_rerank_query(tmp_path) -> None:
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "a.py").write_text(
        "def find_target():\n    # target_token_x9\n    return 1\n",
        encoding="utf-8",
    )
    store = InMemoryRepoStore()
    repo = Repo(user_id="eval", name="r", repo_path=str(repo_root))
    store.create(repo)
    spy = SpyReranker()
    knowledge = KnowledgeService(
        repo_store=store,
        embedding=MockEmbeddingProvider(dim=16),
        reranker=spy,
        knowledge_root=str(tmp_path / "kn"),
        auto_index_on_register=False,
    )
    knowledge.index(repo)

    knowledge.search(repo, "召回用 query", use_rerank=True, rerank_query="精排用 query")
    assert spy.seen_queries == ["精排用 query"]

    spy.seen_queries.clear()
    knowledge.search(repo, "召回用 query", use_rerank=False)
    assert spy.seen_queries == []
    knowledge.close()


__all__: list[str] = []
