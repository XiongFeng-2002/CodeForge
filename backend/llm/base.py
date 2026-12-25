"""LLM 供应商统一接口约定。

所有子 Agent / Supervisor 只依赖该 Protocol，不直接依赖具体厂商 SDK。
后续从现有 demo 适配 OpenAI-compatible 实现时，实现本接口即可接入。
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Protocol, TypedDict


class ChatMessage(TypedDict):
    role: str
    content: str


class ToolCall(TypedDict):
    id: str
    name: str
    arguments: str  # JSON 字符串参数


class GenerateResult(TypedDict):
    content: str
    tool_calls: list[ToolCall]


class LLMProvider(Protocol):
    """生成文本的接口约定。stream 用于 SSE 流式输出。"""

    def generate(self, messages: list[ChatMessage]) -> str:
        """根据消息列表生成完整回答。"""
        ...

    def stream(self, messages: list[ChatMessage]) -> Iterator[str]:
        """流式返回回答片段。不支持流式的实现可退化为单次 yield。"""
        ...

    def generate_with_tools(
        self,
        messages: list[ChatMessage],
        tools: list[dict],
    ) -> GenerateResult:
        """工具调用：模型可选择返回 tool_calls（function calling）。"""
        ...


__all__ = ["ChatMessage", "GenerateResult", "LLMProvider", "ToolCall"]
