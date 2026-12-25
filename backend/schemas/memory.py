"""记忆 API 请求模型。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class MemoryEntryCreate(BaseModel):
    topic: str = Field(..., min_length=1, max_length=64, description="画像主题，如 language_style")
    content: str = Field(..., min_length=1, max_length=2000, description="偏好/记忆内容")
    scope_repo_id: str | None = Field(default=None, description="可选：绑定到某个仓库")


__all__ = ["MemoryEntryCreate"]
