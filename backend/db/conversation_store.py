"""ConversationStore 接口与内存实现（多租户按 user_id 隔离）。"""

from __future__ import annotations

import threading
from typing import Protocol

from backend.harness.conversation import Conversation


class ConversationStore(Protocol):
    def create(self, conversation: Conversation) -> Conversation: ...

    def get(self, conversation_id: str) -> Conversation | None: ...

    def list(self, user_id: str) -> list[Conversation]: ...

    def update(self, conversation: Conversation) -> None: ...


class InMemoryConversationStore:
    def __init__(self) -> None:
        self._conversations: dict[str, Conversation] = {}
        self._lock = threading.Lock()

    def create(self, conversation: Conversation) -> Conversation:
        with self._lock:
            self._conversations[conversation.id] = conversation
        return conversation

    def get(self, conversation_id: str) -> Conversation | None:
        with self._lock:
            return self._conversations.get(conversation_id)

    def list(self, user_id: str) -> list[Conversation]:
        with self._lock:
            return [
                conversation
                for conversation in self._conversations.values()
                if conversation.user_id == user_id
            ]

    def update(self, conversation: Conversation) -> None:
        with self._lock:
            self._conversations[conversation.id] = conversation


__all__ = ["ConversationStore", "InMemoryConversationStore"]
