"""确定性 Mock LLM：无网环境下驱动 Supervisor / 子 Agent / 评测。

行为可注入固定响应，保证测试可重复。
"""

from __future__ import annotations

from collections.abc import Iterator

from backend.llm.base import ChatMessage, GenerateResult


class MockLLMProvider:
    def __init__(self, response: str | None = None) -> None:
        self._response = response

    def generate(self, messages: list[ChatMessage]) -> str:
        if self._response is not None:
            return self._response
        last = messages[-1]["content"] if messages else ""
        return f"[mock] 已收到 {len(messages)} 条消息。末尾内容：{last[:200]}"

    def stream(self, messages: list[ChatMessage]) -> Iterator[str]:
        text = self.generate(messages)
        for index in range(0, len(text), 16):
            yield text[index : index + 16]

    def generate_with_tools(
        self,
        messages: list[ChatMessage],
        tools: list[dict],
    ) -> GenerateResult:
        # mock 默认不发起工具调用（真实链路才触发）；测试可注入子类覆盖
        return {"content": self.generate(messages), "tool_calls": []}


__all__ = ["MockLLMProvider"]
