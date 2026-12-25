"""对话查询理解：指代消歧 + 自包含改写（企业形态）。

策略：
- 主方案：独立便宜小模型（QUERY_* 配置，disable_thinking=True，短输出低延迟）；
- 仅当消息含指代词/省略且存在上一轮时才调用（自适应门控，不为每问付改写成本）；
- 规则（build_retrieval_query）只作模型不可用/输出无效时的兜底。
"""

from __future__ import annotations

from backend.config import LLMSettings, get_settings
from backend.harness.conversation import REFERENTIAL_MARKERS, build_retrieval_query
from backend.llm.base import ChatMessage, LLMProvider
from backend.llm.factory import create_llm_provider

_UNDERSTAND_SYSTEM = """你是对话查询理解助手。用户在代码仓库问答中继续追问上一轮
主题，可能用代词（它 / 这个 / 那个 / 这些）或省略主语。请结合最近对话，把当前
问题改写成不依赖代词、自包含的检索 query：保留原意、补全所指对象与关键术语，
中英混合、简洁。只输出改写后的一句话，不要解释、不要列点、不要带编号。"""


def _resolve_query_llm_settings() -> LLMSettings | None:
    """QUERY_* 独立小模型优先；测试(mock)或未配置时返回 None 走规则兜底。"""
    settings = get_settings()
    if settings.llm.provider == "mock":
        return None
    query = settings.query
    if not (query.api_key or query.base_url or query.model_id or query.provider):
        return None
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


class QueryUnderstanding:
    """对话查询理解：LLM 主改写，规则兜底。"""

    def __init__(self, llm: LLMProvider | None) -> None:
        self._llm = llm

    def _call_llm(self, message: str, history: list[str] | None) -> str | None:
        turns = (history or [])[-3:]
        context = "\n".join(turns) if turns else "（无近期对话）"
        messages: list[ChatMessage] = [
            {"role": "system", "content": _UNDERSTAND_SYSTEM},
            {
                "role": "user",
                "content": f"最近对话：\n{context}\n当前问题：{message}",
            },
        ]
        try:
            text = self._llm.generate(messages).strip().splitlines()[0]
        except Exception:  # noqa: BLE001 - 模型不可用不阻断主链路
            return None
        return text if text else None

    def rewrite(
        self,
        message: str,
        *,
        previous_message: str | None = None,
        history: list[str] | None = None,
    ) -> str:
        fallback = build_retrieval_query(message, previous_message)
        # 关键词门控：无上一轮或无指代词 → 不进小模型，零成本直返
        if (
            self._llm is None
            or not previous_message
            or not any(marker in message for marker in REFERENTIAL_MARKERS)
        ):
            return fallback
        rewritten = self._call_llm(message, history)
        return rewritten if rewritten else fallback

    def rewrite_any(
        self,
        message: str,
        *,
        history: list[str] | None = None,
    ) -> str:
        """无条件改写（用于低置信二次检索）；模型不可用时原样返回。"""
        if self._llm is None:
            return message
        return self._call_llm(message, history) or message


def create_query_understanding(
    llm: LLMProvider | None = None,
) -> QueryUnderstanding:
    """构造查询理解器；默认按配置解析（mock/未配置时自动降级规则）。"""
    if llm is None:
        settings = _resolve_query_llm_settings()
        llm = create_llm_provider(settings) if settings is not None else None
    return QueryUnderstanding(llm)


__all__ = ["QueryUnderstanding", "create_query_understanding"]
