"""LLM 抽象层。"""

from backend.llm.base import ChatMessage, LLMProvider
from backend.llm.factory import create_llm_provider
from backend.llm.mock import MockLLMProvider
from backend.llm.openai_compatible import OpenAICompatibleLLM

__all__ = [
    "ChatMessage",
    "LLMProvider",
    "MockLLMProvider",
    "OpenAICompatibleLLM",
    "create_llm_provider",
]
