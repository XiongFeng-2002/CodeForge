"""会话 API 请求/响应模型。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class ConversationCreate(BaseModel):
    title: str | None = None
    repo_path: str | None = None


class ConversationRename(BaseModel):
    title: str = Field(min_length=1, max_length=80)


class ConversationBinding(BaseModel):
    repo_path: str | None = None


__all__ = ["ConversationBinding", "ConversationCreate", "ConversationRename"]
