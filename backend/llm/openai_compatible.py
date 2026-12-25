"""OpenAI-compatible LLM provider。

统一适配 DeepSeek / Qwen / Kimi / 智谱 / Ollama / vLLM 等任意 OpenAI-compatible 服务：
只要 .env 里配好 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL_ID 即可。
"""

from __future__ import annotations

import time
from collections.abc import Iterator

from backend.config import LLMSettings
from backend.llm.base import ChatMessage, GenerateResult, ToolCall


def _prompt_text(messages: list[ChatMessage]) -> str:
    """usage 缺失时的 token 兜底估算：合并全部消息（含 system 与历史）。

    只取最后一条会严重低估——角色分层后 system 与历史都独立成消息。
    """

    return "\n".join(str(item.get("content") or "") for item in messages)


class OpenAICompatibleLLM:
    def __init__(self, settings: LLMSettings) -> None:
        missing = [
            name
            for name, value in {
                "LLM_API_KEY": settings.api_key,
                "LLM_BASE_URL": settings.base_url,
                "LLM_MODEL_ID": settings.model_id,
            }.items()
            if not value
        ]
        if missing:
            raise ValueError(f"LLM 配置不完整，缺少: {', '.join(missing)}（请在 .env 中配置）")

        self.model = settings.model_id
        self.temperature = settings.temperature
        self.max_tokens = settings.max_tokens
        self.disable_thinking = getattr(settings, "disable_thinking", False)

        from openai import OpenAI

        self._client = OpenAI(
            api_key=settings.api_key,
            base_url=settings.base_url,
            timeout=settings.timeout,
        )

    def _emit(
        self,
        kind: str,
        started: float,
        *,
        usage=None,
        prompt_text: str = "",
        completion_text: str = "",
    ) -> None:
        from backend.llm import telemetry

        prompt_tokens = getattr(usage, "prompt_tokens", None)
        completion_tokens = getattr(usage, "completion_tokens", None)
        if prompt_tokens is None:
            prompt_tokens = len(prompt_text) // 4
        if completion_tokens is None:
            completion_tokens = len(completion_text) // 4
        telemetry.record(
            telemetry.LLMCallRecord(
                model=self.model,
                kind=kind,
                prompt_tokens=int(prompt_tokens or 0),
                completion_tokens=int(completion_tokens or 0),
                duration_ms=(time.monotonic() - started) * 1000,
            )
        )

    def generate(self, messages: list[ChatMessage]) -> str:
        started = time.monotonic()
        extra_body = (
            {"enable_thinking": False} if self.disable_thinking else None
        )
        response = self._client.chat.completions.create(
            model=self.model,
            messages=messages,  # type: ignore[arg-type]
            temperature=self.temperature,
            max_tokens=self.max_tokens,
            extra_body=extra_body,
        )
        content = response.choices[0].message.content or ""
        self._emit(
            "generate",
            started,
            usage=getattr(response, "usage", None),
            prompt_text=_prompt_text(messages),
            completion_text=content,
        )
        return content

    def generate_with_tools(
        self,
        messages: list[ChatMessage],
        tools: list[dict],
    ) -> GenerateResult:
        started = time.monotonic()
        extra_body = (
            {"enable_thinking": False} if self.disable_thinking else None
        )
        response = self._client.chat.completions.create(
            model=self.model,
            messages=messages,  # type: ignore[arg-type]
            temperature=self.temperature,
            max_tokens=self.max_tokens,
            tools=tools,
            extra_body=extra_body,
        )
        choice = response.choices[0].message
        tool_calls: list[ToolCall] = []
        for call in choice.tool_calls or []:
            tool_calls.append(
                {
                    "id": call.id or "",
                    "name": call.function.name or "",
                    "arguments": call.function.arguments or "{}",
                }
            )
        content = choice.content or ""
        self._emit(
            "generate_with_tools",
            started,
            usage=getattr(response, "usage", None),
            prompt_text=_prompt_text(messages),
            completion_text=content,
        )
        return {"content": content, "tool_calls": tool_calls}

    def stream(self, messages: list[ChatMessage]) -> Iterator[str]:
        started = time.monotonic()
        extra_body = (
            {"enable_thinking": False} if self.disable_thinking else None
        )
        options = {"stream_options": {"include_usage": True}}
        try:
            stream = self._client.chat.completions.create(
                model=self.model,
                messages=messages,  # type: ignore[arg-type]
                temperature=self.temperature,
                max_tokens=self.max_tokens,
                stream=True,
                extra_body=extra_body,
                **options,
            )
        except TypeError:
            stream = self._client.chat.completions.create(
                model=self.model,
                messages=messages,  # type: ignore[arg-type]
                temperature=self.temperature,
                max_tokens=self.max_tokens,
                stream=True,
                extra_body=extra_body,
            )
        chunks: list[str] = []
        usage = None
        for chunk in stream:
            if not chunk.choices:
                if getattr(chunk, "usage", None) is not None:
                    usage = chunk.usage
                continue
            delta = chunk.choices[0].delta.content
            if delta:
                chunks.append(delta)
                yield delta
        self._emit(
            "stream",
            started,
            usage=usage,
            prompt_text=_prompt_text(messages),
            completion_text="".join(chunks),
        )


__all__ = ["OpenAICompatibleLLM"]
