"""LLM 工厂：按配置创建 Provider。

mock：无网测试；openai-compatible 系（DeepSeek / Qwen / Kimi / Ollama / vLLM 等）：
统一走 OpenAICompatibleLLM，从 .env 读取 LLM_* 配置。
"""

from __future__ import annotations

from backend.config import LLMSettings, get_settings
from backend.llm.base import LLMProvider
from backend.llm.mock import MockLLMProvider
from backend.llm.openai_compatible import OpenAICompatibleLLM

OPENAI_COMPATIBLE_PROVIDERS = {
    "openai",
    "openai-compatible",
    "custom",
    "deepseek",
    "qwen",
    "modelscope",
    "kimi",
    "zhipu",
    "ollama",
    "vllm",
    "local",
}


def create_llm_provider(settings: LLMSettings | None = None) -> LLMProvider:
    settings = settings or get_settings().llm
    provider = settings.provider.lower()

    if provider == "mock":
        return MockLLMProvider()

    if provider in OPENAI_COMPATIBLE_PROVIDERS:
        return OpenAICompatibleLLM(settings)

    raise ValueError(f"不支持的 LLM provider: {settings.provider}")


__all__ = ["OPENAI_COMPATIBLE_PROVIDERS", "create_llm_provider"]
