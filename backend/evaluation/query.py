"""查询理解实验层：Query Rewriting（企业化评测 7.1）。

本轮实验只做 rewrite（档 2/3 的差异在 rerank 用哪个 query）：
- IdentityQueryRewriter：原样返回，作为基线档与 mock/CI 默认；
- LLMQueryRewriter：用真实 LLM 把口语 query 改写成"带代码术语/标识符的
  检索 query"，解决 rerank 低分置信区（口语 query 与代码块语言鸿沟）；
  LLM 输出为空或异常时回退原 query（fail-open，不改坏召回）。

注：本轮复用主对话 LLM（LLMSettings）做改写以最小改动验证方向；
后续可给查询理解单独配便宜小模型（QUERY_* 独立配置）。
"""

from __future__ import annotations

from backend.config import LLMSettings, QuerySettings, get_settings
from backend.llm.base import ChatMessage, LLMProvider
from backend.llm.factory import create_llm_provider

_REWRITE_SYSTEM = (
    "你是代码仓库检索助手。用户会用口语化中文提问代码仓库里的实现位置、"
    "配置或行为机制。请把问题改写成更适合代码检索的查询：保留原意，"
    "补充可能出现在代码中的术语、标识符、模块/配置键名，中英混合、简洁。"
    "只输出改写后的一句话，不要解释、不要列点。"
)

class QueryRewriter:
    """查询改写抽象：输入用户原 query，输出检索 query。"""

    def rewrite(self, query: str) -> str:
        raise NotImplementedError


class IdentityQueryRewriter(QueryRewriter):
    """原样返回：基线档 / mock 回归默认，不引入任何外部依赖。"""

    def rewrite(self, query: str) -> str:
        return query


class LLMQueryRewriter(QueryRewriter):
    """真实 LLM 改写：输出为空/异常时回退原 query。"""

    def __init__(self, llm: LLMProvider) -> None:
        self._llm = llm

    def rewrite(self, query: str) -> str:
        messages: list[ChatMessage] = [
            {"role": "system", "content": _REWRITE_SYSTEM},
            {"role": "user", "content": f"原问题：{query}"},
        ]
        try:
            rewritten = self._llm.generate(messages).strip()
        except Exception:  # noqa: BLE001 - 改写失败不回退链路
            return query
        return rewritten if rewritten else query


def build_query_rewriter(
    query_mode: str,
    llm_settings: LLMSettings | None = None,
) -> QueryRewriter:
    """按实验档位构造改写器：baseline -> identity；rewrite-* -> 真实 LLM。"""
    if query_mode == "baseline":
        return IdentityQueryRewriter()
    if query_mode in {
        "rewrite-full",
        "rewrite-recall",
        "adaptive",
        "adaptive-rrf",
    }:
        settings = llm_settings or _resolve_query_llm()
        if settings.provider.lower() == "mock" or not settings.model_id:
            raise ValueError(
                "rewrite 实验需要真实 LLM：请在 .env 配置 LLM_PROVIDER/LLM_MODEL_ID"
                " 等，或先用 baseline 档"
            )
        return LLMQueryRewriter(create_llm_provider(settings))
    raise ValueError(f"未知 query_mode: {query_mode}")


def _resolve_query_llm() -> LLMSettings:
    """查询理解模型：QUERY_* 独立配置优先，未配置则回退主对话 LLM。"""
    settings = get_settings()
    query: QuerySettings = settings.query
    if query.api_key or query.base_url or query.model_id or query.provider:
        return LLMSettings(
            provider=query.provider or "openai-compatible",
            api_key=query.api_key,
            base_url=query.base_url,
            model_id=query.model_id,
            timeout=query.timeout,
            temperature=query.temperature,
            max_tokens=query.max_tokens,
            disable_thinking=query.disable_thinking,
        )
    return settings.llm


__all__ = [
    "IdentityQueryRewriter",
    "LLMQueryRewriter",
    "QueryRewriter",
    "build_query_rewriter",
]
