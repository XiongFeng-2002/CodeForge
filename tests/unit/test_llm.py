"""LLM 抽象约定测试：Mock 行为与工厂。"""

from __future__ import annotations

import pytest

from backend.config import LLMSettings
from backend.llm import MockLLMProvider, OpenAICompatibleLLM, create_llm_provider


def test_mock_generate_echoes_last_message() -> None:
    provider = MockLLMProvider()
    text = provider.generate([{"role": "user", "content": "你好"}])
    assert "你好" in text
    assert "1 条消息" in text


def test_mock_generate_uses_injected_response() -> None:
    provider = MockLLMProvider(response="固定答案")
    assert provider.generate([{"role": "user", "content": "任意"}]) == "固定答案"


def test_mock_stream_yields_chunks() -> None:
    provider = MockLLMProvider(response="0123456789abcdefghij")
    chunks = list(provider.stream([{"role": "user", "content": "x"}]))
    assert "".join(chunks) == "0123456789abcdefghij"
    assert len(chunks) >= 2


def test_mock_generate_with_tools_returns_content_without_tool_calls() -> None:
    provider = MockLLMProvider(response="固定答案")
    result = provider.generate_with_tools(
        [{"role": "user", "content": "任意"}],
        tools=[{"type": "function", "function": {"name": "f", "parameters": {}}}],
    )
    assert result["content"] == "固定答案"
    assert result["tool_calls"] == []


def test_factory_default_is_mock() -> None:
    provider = create_llm_provider(LLMSettings(provider="mock"))
    assert isinstance(provider, MockLLMProvider)


def test_factory_rejects_unknown_provider() -> None:
    with pytest.raises(ValueError, match="不支持的 LLM provider"):
        create_llm_provider(LLMSettings(provider="unknown-vendor"))


def test_factory_requires_credentials_for_real_provider() -> None:
    with pytest.raises(ValueError, match="LLM 配置不完整"):
        # 显式传空凭据，避免读到 .env 里的真实配置
        create_llm_provider(
            LLMSettings(provider="openai-compatible", api_key="", base_url="", model_id="")
        )


def test_factory_routes_openai_compatible_with_credentials() -> None:
    provider = create_llm_provider(
        LLMSettings(provider="deepseek", api_key="k", base_url="http://x", model_id="m")
    )
    assert isinstance(provider, OpenAICompatibleLLM)
